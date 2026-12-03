import io
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, event, select, func
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from app.database import Base, get_db
from app.main import app
from app.models import Mission, User, WorkOrder, LiveObservation, AuditLog
from app.security import current_user


class LiveInspectionTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        event.listen(self.engine, "connect", lambda connection, _: connection.execute("PRAGMA foreign_keys=ON"))
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.user = User(id="live-user", name="测试人员", email="live@example.com", password_hash="test", role="admin")
        self.db.add(self.user)
        self.db.add(Mission(id="MSN-LIVE", name="测试任务", site="测试场站", aircraft="测试设备", payload="RGBT", status="进行中"))
        self.db.commit()
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[current_user] = lambda: self.user
        self.client = TestClient(app)
        output = io.BytesIO()
        Image.new("RGB", (64, 48), "gray").save(output, format="PNG")
        self.image = output.getvalue()
        self.prediction = {"modelId":"test-model", "modality":"THERMAL_ONLY", "count":1,
            "image":{"width":64,"height":48}, "elapsedMs":10, "reviewRequired":True,
            "detections":[{"className":"hotspot","confidence":.8,"classId":0,
            "box":{"x1":10,"y1":10,"x2":20,"y2":20},
            "boxNormalized":{"x":.15625,"y":.208333,"width":.15625,"height":.208333}}]}
        self.thermal = patch("app.live_inspection.predict_image", return_value=self.prediction).start()
        self.visible = patch("app.live_inspection.predict_visible_defect", return_value=self.prediction).start()

    def tearDown(self):
        patch.stopall()
        self.client.close()
        app.dependency_overrides.clear()
        self.db.close()
        self.engine.dispose()

    def snapshot(self, image=None, **values):
        data = {"mission_id":"MSN-LIVE","source_kind":"recording","source_name":"非现场测试录像",
                "modality":"THERMAL","media_time":"12.5","captured_at":datetime.now(timezone.utc).isoformat(), **values}
        return self.client.post("/api/v1/live/observations", data=data, files={"image":("frame.png",self.image if image is None else image,"image/png")})

    def dispatch(self, observation, **fields):
        return self.client.post("/api/v1/live/observations/" + observation["id"] + "/dispatch", json={
            "detection_index":0,"location":"测试场站 A-01 组件 1","review_note":"仅用于测试，不代表现场故障",
            "owner":"执行人员","reviewer":"验收人员","priority":"中",
            "due_at":(datetime.now(timezone.utc)+timedelta(days=1)).isoformat(), **fields})

    def test_review_keeps_original_survey_on_order(self):
        from app.models import WorkOrderWorkflow
        from test_site_geometry import document, rect
        survey = document()
        survey["survey"]["site"] = "测试场站"
        url = "/api/v1/missions/MSN-LIVE/spatial"
        response = self.client.post(url+"/surveys",json={"baseRevision":0,"document":survey})
        self.assertEqual(response.status_code,201,response.text)
        evidence = self.snapshot().json()["data"]
        self.assertEqual(self.dispatch(evidence,panel={"surveyRevision":1,"panelId":"无此编号"}).status_code,422)
        result = self.dispatch(evidence,panel={"surveyRevision":1,"panelId":"A"})
        self.assertEqual(result.status_code,200,result.text)
        order_id = result.json()["data"]["id"]
        change = {"baseRevision":1,"featureId":"A","feature":rect("A","panel",8,4,2,2,10,row="R",position=1),
                  "note":"现场重新测量","record":{"source":"现场量测","surveyedOn":"2025-02-02","horizontalErrorM":.1}}
        self.assertEqual(self.client.post(url+"/changes",json=change).status_code,201)
        snapshot = self.db.get(WorkOrderWorkflow,order_id).details["surveyPanel"]
        self.assertEqual(snapshot["surveyRevision"],1)
        self.assertAlmostEqual(snapshot["coordinate"][0],121+5/96000)

    def review(self, observation, decision, revision=0, index=0, note="现场核对组件边缘的反光"):
        return self.client.put(f"/api/v1/live/observations/{observation['id']}/candidates/{index}/review",
                               json={"decision": decision, "revision": revision, "note": note})

    def test_review_history_replay_reopen_and_dispatch(self):
        self.prediction["detections"] *= 2
        self.prediction["count"] = 2
        obs = self.snapshot().json()["data"]
        result = self.review(obs, "dismissed").json()["data"]
        self.assertEqual(result["reviewSummary"]["pending"], 1)
        self.assertEqual(self.review(obs, "dismissed").json()["data"], result)
        self.assertEqual(self.review(obs, "recapture").status_code, 409)
        self.assertEqual(self.dispatch(obs, review_revision=0).status_code, 409)
        self.assertEqual(self.dispatch(obs).status_code, 409)
        self.assertEqual(self.review(obs, "recapture", 1).status_code, 409)
        self.assertEqual(self.review(obs, "pending", 1).status_code, 200)
        self.assertEqual(self.dispatch(obs, review_revision=2).status_code, 200)
        self.assertEqual(self.review(obs, "recapture", index=1).status_code, 200)
        detail = self.client.get("/api/v1/live/observations/"+obs["id"]).json()["data"]
        self.assertEqual(detail["reviewSummary"], dict(pending=0, dismissed=0, recapture=1, dispatched=1, legacyFrameOrder=False))
        self.assertEqual([(r["decision"], r["revision"]) for r in detail["reviewHistory"]],
                         [("dismissed", 1), ("pending", 2), ("dispatched", 3), ("recapture", 1)])
        self.assertTrue(all(r["actorName"]==self.user.name and r["at"].endswith("+00:00") for r in detail["reviewHistory"]))
        self.assertEqual(self.review(obs, "pending", 3).status_code, 409)
        self.assertEqual(self.client.get("/api/v1/live/observations").json()["data"][0]["reviewSummary"], detail["reviewSummary"])

    def test_review_invalid_index_reason_role_and_legacy(self):
        obs = self.snapshot().json()["data"]
        self.assertEqual(self.review(obs, "dismissed", index=-1).status_code, 422)
        self.assertEqual(self.review(obs, "dismissed", index=1).status_code, 422)
        self.assertEqual(self.review(obs, "dismissed", note="    ").status_code, 422)
        self.user.role = "viewer"
        self.assertEqual(self.review(obs, "dismissed").status_code, 403)
        self.user.role = "admin"
        order = WorkOrder(id="legacy-order", title="旧工单", owner="历史", priority="中", status="已派发")
        self.db.add(order)
        self.db.flush()
        self.db.get(LiveObservation, obs["id"]).work_order_id = order.id
        self.db.commit()
        self.assertEqual(self.review(obs, "dismissed").status_code, 409)
        s = self.client.get("/api/v1/live/observations").json()["data"][0]["reviewSummary"]
        self.assertTrue(s["legacyFrameOrder"])
        self.assertIsNone(s["pending"])

    def test_dispatch_racing_with_rejection_preserves_one_decision(self):
        from concurrent.futures import ThreadPoolExecutor
        from tempfile import TemporaryDirectory
        from threading import Barrier, local
        from pathlib import Path
        from app.models import CandidateReview, CandidateOrder

        obs = self.snapshot().json()["data"]
        self.db.commit()
        with TemporaryDirectory() as directory:
            engine = create_engine("sqlite:///"+str(Path(directory)/"shared.sqlite"))
            source, target = self.engine.raw_connection(), engine.raw_connection()
            try:
                source.driver_connection.backup(target.driver_connection)
            finally:
                source.close()
                target.close()
            def get_session():
                with Session(engine) as session:
                    yield session
            app.dependency_overrides[get_db] = get_session
            actor = User(id="live-user", name="测试人员", role="admin")
            app.dependency_overrides[current_user] = lambda: actor
            race, thread = Barrier(2), local()
            def align_reads(conn, cursor, sql, params, ctx, many):
                if ("FROM observation_candidate_reviews" in sql and "LIMIT" in sql
                        and "ORDER BY" in sql and not getattr(thread, "aligned", False)):
                    thread.aligned = True
                    race.wait(5)
            event.listen(engine, "after_cursor_execute", align_reads)
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    dispatch = pool.submit(self.dispatch, obs, review_revision=0)
                    dismiss = pool.submit(self.review, obs, "dismissed")
                    statuses = [dispatch.result().status_code, dismiss.result().status_code]
                self.assertEqual(statuses.count(200), 1, statuses)
                self.assertTrue(all(status in (200, 409, 503) for status in statuses))
                with Session(engine) as db:
                    entries = db.scalars(select(CandidateReview)).all()
                    self.assertEqual(len(entries), 1)
                    expected = 1 if entries[0].decision=="dispatched" else 0
                    self.assertEqual(db.scalar(select(func.count()).select_from(CandidateOrder)), expected)
                    self.assertEqual(db.scalar(select(func.count()).select_from(WorkOrder)), expected)
            finally:
                event.remove(engine, "after_cursor_execute", align_reads)
                engine.dispose()

    def test_recapture_filter_finds_old_frames_and_ignores_superseded_requests(self):
        obs = self.snapshot().json()["data"]
        self.snapshot()
        self.review(obs, "recapture")
        query = {"mission_id":"MSN-LIVE", "recapture_only":"true", "limit":1}
        get = lambda: self.client.get("/api/v1/live/observations", params=query).json()["data"]
        self.assertEqual([o["id"] for o in get()], [obs["id"]])
        self.review(obs, "pending", revision=1)
        self.assertEqual(get(), [])
        self.review(obs, "recapture", revision=2)
        self.assertEqual(get()[0]["reviewSummary"]["recapture"], 1)

    def test_cursor_preserves_tied_timestamps_and_scopes(self):
        ids = [self.snapshot().json()["data"]["id"] for _ in range(3)]
        for oid in ids:
            self.db.get(LiveObservation, oid).created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.db.commit()
        url = "/api/v1/live/observations"
        page = self.client.get(url, params={"limit": 2, "mission_id":"MSN-LIVE"}).json()
        self.assertEqual([o["id"] for o in page["data"]], sorted(ids, reverse=True)[:2])
        self.assertNotIn("imageData", page["data"][0])
        self.assertNotIn("prediction", page["data"][0])
        next_page = self.client.get(url, params={"before":page["nextCursor"], "limit":2}).json()
        self.assertEqual([o["id"] for o in next_page["data"]], [min(ids)])
        self.assertIsNone(next_page["nextCursor"])
        self.assertEqual(self.client.get(url, params={"before":ids[0], "mission_id":"OTHER"}).status_code, 422)

    def test_snapshot_is_immutable_and_has_exact_server_prediction(self):
        response = self.snapshot()
        self.assertEqual(response.status_code,201,response.text)
        row = response.json()["data"]
        self.assertEqual(row["prediction"],self.prediction)
        self.assertTrue(row["imageData"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(len(row["imageHash"]),64)
        self.assertIsNone(row["workOrderId"])
        saved = self.client.get("/api/v1/live/observations/"+row["id"]).json()["data"]
        self.assertEqual(saved["imageHash"],row["imageHash"])
        listing = self.client.get("/api/v1/live/observations").json()["data"]
        self.assertNotIn("imageData",listing[0])

    def test_rgb_uses_visible_model_only(self):
        self.assertEqual(self.snapshot(modality="RGB").status_code,201)
        self.visible.assert_called_once()
        self.thermal.assert_not_called()

    def test_bad_image_and_size_rejected_before_inference(self):
        self.assertEqual(self.snapshot(image=b"not an image").status_code,422)
        self.assertEqual(self.snapshot(image=b"x"*(2*1024*1024+1)).status_code,413)
        self.thermal.assert_not_called()

    def test_source_mission_and_timestamp_validation(self):
        self.assertEqual(self.snapshot(mission_id="UNKNOWN").status_code,404)
        self.assertEqual(self.snapshot(source_kind="unknown").status_code,422)
        self.assertEqual(self.snapshot(captured_at="2026-01-01T00:00:00").status_code,422)
        self.assertEqual(self.snapshot(captured_at=(datetime.now(timezone.utc)-timedelta(minutes=10)).isoformat()).status_code,422)

    def test_manual_review_gates_and_existing_order_are_idempotent(self):
        snapshot = self.snapshot().json()["data"]
        self.assertEqual(self.dispatch(snapshot,location="").status_code,422)
        self.assertEqual(self.dispatch(snapshot,review_note="").status_code,422)
        self.assertEqual(self.dispatch(snapshot,owner="同一人员",reviewer="同一人员").status_code,422)
        self.assertEqual(self.dispatch(snapshot,detection_index=10).status_code,422)
        self.assertEqual(self.dispatch(snapshot,due_at="2000-01-01T00:00:00Z").status_code,422)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(WorkOrder)),0)
        result = self.dispatch(snapshot)
        self.assertEqual(result.status_code,200,result.text)
        order_id = result.json()["data"]["id"]
        repeated = self.dispatch(snapshot).json()["data"]
        self.assertEqual(repeated,{"id":order_id,"existing":True})
        order = self.client.get("/api/v1/work-orders/"+order_id).json()["data"]
        self.assertEqual(order["liveObservationId"],snapshot["id"])
        self.assertIn("人工定位",order["requirements"])
        self.assertEqual(order["status"],"已派发")
        self.assertEqual(self.db.scalar(select(func.count()).select_from(WorkOrder)),1)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action=="live.dispatch")),1)

    def test_two_candidates_keep_independent_orders_and_site_activity(self):
        self.prediction["detections"].append({**self.prediction["detections"][0], "className":"diode"})
        self.prediction["count"] = 2
        observation = self.snapshot().json()["data"]
        first = self.dispatch(observation, detection_index=1).json()["data"]["id"]
        second = self.dispatch(observation, detection_index=0).json()["data"]["id"]
        self.assertNotEqual(first, second)
        self.assertEqual(self.dispatch(observation, detection_index=1).json()["data"], {"existing":True, "id":first})
        detail = self.client.get("/api/v1/live/observations/"+observation["id"]).json()["data"]
        self.assertEqual(detail["workOrderId"], first)
        self.assertEqual(detail["candidateOrders"], [{"detectionIndex":0,"workOrderId":second},
                                                     {"detectionIndex":1,"workOrderId":first}])
        orders = self.client.get("/api/v1/work-orders", params={"site":"测试场站"}).json()["data"]
        self.assertEqual({(o["id"],o["detectionIndex"]) for o in orders}, {(first,1),(second,0)})
        queue = self.client.get("/api/v1/workspace", params={"queue":"orders","site":"测试场站"}).json()["data"]
        self.assertEqual(queue["counts"]["orders"], 2)
        self.assertEqual({x["resourceId"] for x in queue["activity"] if x["action"]=="live.dispatch"}, {first,second})
        self.assertEqual(self.client.get("/api/v1/work-orders",params={"site":"另一场站"}).json()["data"], [])

    def test_legacy_whole_frame_order_is_preserved(self):
        observation = self.snapshot().json()["data"]
        order = WorkOrder(id="WO-OLD",title="历史",owner="测试",priority="中",status="已派发")
        self.db.add(order)
        self.db.flush()
        self.db.get(LiveObservation, observation["id"]).work_order_id = order.id
        self.db.commit()
        self.assertEqual(self.dispatch(observation).json()["data"], {"existing":True,"id":"WO-OLD"})
        self.assertEqual(self.client.get("/api/v1/work-orders",params={"site":"测试场站"}).json()["data"][0]["id"], "WO-OLD")

    def test_empty_detections_cannot_dispatch(self):
        self.thermal.return_value = {**self.prediction,"count":0,"detections":[]}
        snapshot=self.snapshot().json()["data"]
        self.assertEqual(self.dispatch(snapshot).status_code,422)

    def test_viewer_cannot_save_or_dispatch(self):
        snapshot=self.snapshot().json()["data"]
        self.user.role="viewer"
        self.assertEqual(self.snapshot().status_code,403)
        self.assertEqual(self.dispatch(snapshot).status_code,403)

    def test_model_failure_does_not_leave_partial_records(self):
        from app.model_runtime import ModelRuntimeUnavailable
        self.thermal.side_effect=ModelRuntimeUnavailable("测试模型不可用")
        self.assertEqual(self.snapshot().status_code,503)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(LiveObservation)),0)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(AuditLog)),0)

    def test_power_api_runs_real_model_through_schema_contract(self):
        response = self.client.post("/api/v1/models/power/predict", json={
            "ambientTemperature":25, "irradiance":800, "moduleTemperature":46,
            "inclinationAngle":30, "humidity":55, "hour":12})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertGreaterEqual(response.json()["data"]["predictedPower"], 0)

    def test_thermal_upload_api_uses_verified_v2_and_original_dimensions(self):
        response = self.client.post("/api/v1/models/current/predict",
            files={"image": ("frame.png", self.image, "image/png")})
        self.assertEqual(response.status_code, 200, response.text)
        prediction = response.json()["data"]
        self.assertEqual(prediction["modelId"], "sentinel_thermal_yolo11n_precision_v2")
        self.assertEqual(prediction["image"], {"width": 64, "height": 48})
        self.assertTrue(prediction["reviewRequired"])

    def test_corrupt_visual_upload_returns_422_not_500(self):
        for endpoint in ("current", "visible-defect", "panel-segmentation"):
            response = self.client.post("/api/v1/models/" + endpoint + "/predict",
                files={"image": ("bad.jpg", b"\xff\xd8\xfftruncated", "image/jpeg")})
            self.assertEqual(response.status_code, 422, response.text)

    def test_exif_orientation_is_applied_before_frame_inference(self):
        from app.live_inspection import normalize_frame
        output = io.BytesIO()
        image = Image.new("RGB", (40, 20))
        exif = image.getexif()
        exif[274] = 6
        image.save(output, format="JPEG", exif=exif)
        with Image.open(io.BytesIO(normalize_frame(output.getvalue()))) as normalized:
            self.assertEqual(normalized.size, (20, 40))
            self.assertNotIn(274, normalized.getexif())
