import tempfile
import multiprocessing
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from time import sleep

from fastapi import HTTPException
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import AnalysisAdmission, AnalysisTask, EvidenceFrame, Mission, User
from app.analysis_admission import admission_transaction, check_capacity


def process_enqueue(url, value, barrier, result_queue):
    engine = create_engine(url, connect_args={"timeout": 3})
    try:
        with sessionmaker(bind=engine)() as db:
            barrier.wait(timeout=10)
            try:
                with admission_transaction(db):
                    check_capacity(db, "u")
                    sleep(.03)
                    db.add(AnalysisTask(id=value, actor_id="u", mission_id="m", frame_id="f",
                        idempotency_scope=value, input_digest="x", state="queued", config={}))
                result_queue.put(202)
            except HTTPException as exc:
                result_queue.put(exc.status_code)
    finally:
        engine.dispose()


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.url = "sqlite:///" + self.temporary.name + "/admission.db"
        self.engine = create_engine(self.url, connect_args={"timeout": 2})
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(bind=self.engine)
        with self.factory() as db:
            db.add(User(id="u", name="test", email="test@example.invalid", password_hash="unused"))
            db.add(Mission(id="m", name="test", site="test", aircraft="none", payload="thermal", status="test"))
            db.add(EvidenceFrame(id="f", mission_id="m", modality="THERMAL", image=b"test", sha256="x", width=1, height=1, metadata_json={}))
            for index in range(7):
                db.add(self.task(str(index)))
            db.commit()

    def task(self, value):
        return AnalysisTask(id=value, actor_id="u", mission_id="m", frame_id="f",
                            idempotency_scope=value, input_digest="x", state="queued", config={})

    def tearDown(self):
        self.engine.dispose()
        self.temporary.cleanup()

    def test_independent_connections_cannot_overbook_last_actor_slot(self):
        barrier = Barrier(2)
        def enqueue(value):
            # Separate engines model independent service processes; no Python lock is shared.
            engine = create_engine(self.url, connect_args={"timeout": 2})
            try:
                with sessionmaker(bind=engine)() as db:
                    barrier.wait()
                    try:
                        with admission_transaction(db):
                            check_capacity(db, "u")
                            sleep(.03)
                            db.add(self.task(value))
                        return 202
                    except HTTPException as exc:
                        return exc.status_code
            finally:
                engine.dispose()
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(enqueue, ["a", "b"]))
        self.assertEqual(sorted(responses), [202, 429])
        with self.factory() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(AnalysisTask)), 8)

    def test_exception_rolls_back_reservation_and_new_task(self):
        with self.factory() as db:
            with self.assertRaises(RuntimeError):
                with admission_transaction(db):
                    db.add(self.task("broken"))
                    db.flush()
                    raise RuntimeError("failure")
            self.assertIsNone(db.get(AnalysisTask, "broken"))
            with admission_transaction(db):
                check_capacity(db, "u")
                db.add(self.task("valid"))
            self.assertEqual(db.scalar(select(func.count()).select_from(AnalysisAdmission)), 1)

    def test_two_real_processes_share_the_same_capacity(self):
        context = multiprocessing.get_context("spawn")
        barrier, results = context.Barrier(2), context.Queue()
        children = [context.Process(target=process_enqueue, args=(self.url, value, barrier, results))
                    for value in ("process-a", "process-b")]
        try:
            for child in children:
                child.start()
            responses = [results.get(timeout=20) for _ in children]
            for child in children:
                child.join(timeout=10)
                self.assertEqual(child.exitcode, 0)
            self.assertEqual(sorted(responses), [202, 429])
        finally:
            for child in children:
                if child.is_alive():
                    child.terminate()
                    child.join()
            results.close()

    def test_global_limit_counts_every_actor_but_excludes_terminal_tasks(self):
        with self.factory() as db:
            for index in range(4):
                db.add(User(id=f"u{index}", name="test", email=f"actor{index}@example.invalid", password_hash="unused"))
            for index in range(25):
                task = self.task("extra-" + str(index))
                task.actor_id = "u" + str(index % 4)
                db.add(task)
            db.commit()
            with self.assertRaises(HTTPException) as caught:
                with admission_transaction(db):
                    check_capacity(db, "u")
            self.assertEqual(caught.exception.status_code, 429)
            db.get(AnalysisTask, "extra-0").state = "cancelled"
            db.commit()
            with admission_transaction(db):
                check_capacity(db, "u")
                db.add(self.task("last-slot"))


if __name__ == "__main__":
    unittest.main()
