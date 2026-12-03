import hashlib
import io
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image, ImageCms
from sqlalchemy import select

from app.models import AnalysisTask, LiveObservation
from app.evidence_fusion import compare_file_clocks
from app.vision_geometry import file_capture_time, pixel_identity
import test_analysis_pipeline as pipeline
import test_pair_workflow as pairs


def tagged_png(color="gray", *, offset=None, fraction=None, profile=False, original="2026:11:01 09:42:35"):
    with Image.open(io.BytesIO(pipeline.image_bytes(color))) as image:
        exif = Image.Exif()
        exif[0x8769] = {0x9003: original, **({0x9011:offset} if offset else {}),
                        **({0x9291:fraction} if fraction else {})}
        stream = io.BytesIO()
        icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes() if profile else None
        image.save(stream, "PNG", exif=exif, icc_profile=icc)
        return stream.getvalue()


class PixelTests(unittest.TestCase):
    def test_timezone_and_original_fraction_remain_separate(self):
        self.assertEqual(file_capture_time(tagged_png()), {"localTime":"2026-11-01T09:42:35","utcOffset":None})
        self.assertEqual(file_capture_time(tagged_png(offset="+08:00",fraction="024")),
                         {"localTime":"2026-11-01T09:42:35.024","utcOffset":"+08:00"})
        self.assertIsNone(file_capture_time(tagged_png(original="2026:02:30 12:00:00")))
        self.assertIsNone(file_capture_time(tagged_png(offset="+99:98"))["utcOffset"])
        self.assertIsNone(file_capture_time(pipeline.image_bytes()))

    def test_clock_comparison_accounts_for_whole_seconds_and_offsets(self):
        times = {"RGB":{"localTime":"2026-10-05T08:00:01","utcOffset":"+08:00"},
                 "THERMAL":{"localTime":"2026-10-05T00:00:00","utcOffset":"+00:00"}}
        check = compare_file_clocks(times,0)
        self.assertEqual((check["status"],check["fileRgbMinusThermalMs"],check["comparisonToleranceMs"]),("consistent",1000,2120))
        times["RGB"]["localTime"] += ".000"
        times["THERMAL"]["localTime"] += ".000"
        self.assertEqual(compare_file_clocks(times,0)["status"],"conflict")
        self.assertEqual(compare_file_clocks(times,1000)["status"],"consistent")
        self.assertEqual(compare_file_clocks(times,None)["status"],"file_only")
        times["RGB"]["utcOffset"]=None
        self.assertIsNone(compare_file_clocks(times,0))

    def test_pixel_identity_uses_oriented_geometry_and_ignores_container_tags(self):
        plain = pipeline.image_bytes()
        self.assertNotEqual(plain, tagged_png(profile=True))
        self.assertEqual(pixel_identity(plain), pixel_identity(tagged_png(profile=True)))
        with Image.open(io.BytesIO(plain)) as source:
            output = io.BytesIO()
            exif = Image.Exif()
            exif[274] = 6
            source.transpose(Image.Transpose.ROTATE_90).save(output, "PNG", exif=exif)
            self.assertEqual(pixel_identity(plain), pixel_identity(output.getvalue()))


class PackageTests(unittest.TestCase):
    setUp = pipeline.PipelineTests.setUp
    tearDown = pipeline.PipelineTests.tearDown
    submit = pipeline.PipelineTests.submit
    task_result = pipeline.PipelineTests.task_result
    execute = pairs.PairWorkflowTests.execute

    def post_images(self, first, second=None, **changes):
        files = {"image":("ir.png",first,"image/png")}
        if second:
            files["paired_image"] = ("vis.png",second,"image/png")
        return self.client.post("/api/v1/analysis/tasks",data={"mission_id":"MSN-PIPE","modality":"THERMAL",
            "idempotency_key":"review-file",**changes},files=files)

    def test_pair_and_recapture_ignore_metadata_only_changes_even_on_previous_installations(self):
        raw, altered = pipeline.image_bytes(), tagged_png(profile=True)
        self.assertEqual(self.post_images(raw, altered).status_code,422)
        source=self.execute()
        oid=source["observationId"]
        decision=self.client.put(f"/api/v1/live/observations/{oid}/candidates/0/review",
                                 json={"decision":"recapture","revision":0,"note":"请补拍组件近景进行复查"})
        self.assertEqual(decision.status_code,200)
        ref=json.dumps({"observationId":oid,"detectionIndex":0,"revision":1})
        self.assertEqual(self.post_images(altered,follow_up=ref).status_code,422)
        row=self.db.get(AnalysisTask,source["id"])
        row.config={k:v for k,v in row.config.items() if k!="pixelSha256RGB8v1"}
        self.db.commit()
        self.assertEqual(self.post_images(altered,follow_up=ref).status_code,422)

    def test_new_and_old_records_resolve_capture_time_by_channel(self):
        source=self.execute({"paired_metadata":json.dumps({"timestamp_kind":"device_capture","clock_id":"device-a",
                                                           "captured_at":"2026-11-01T09:42:35+08:00"})})
        for legacy in [False,True]:
            if legacy:
                for obs in self.db.scalars(select(LiveObservation)).all():
                    obs.prediction={k:v for k,v in obs.prediction.items() if k!="timestampKind"}
                    if obs.modality == "RGB":
                        obs.captured_at = datetime(2026,11,1,9,42,35)
                self.db.commit()
            listing=self.client.get("/api/v1/live/observations").json()["data"]
            for row in listing:
                expected = ("device_capture","2026-11-01T01:42:35+00:00") if row["modality"]=="RGB" else ("unknown",None)
                self.assertEqual((row["timestampKind"],row["capturedAt"]),expected)
                detail=self.client.get("/api/v1/live/observations/"+row["id"]).json()["data"]
                self.assertEqual((detail["timestampKind"],detail["capturedAt"]),expected)
                self.assertIsNotNone(detail["createdAt"])
            self.assertIsNone(self.task_result(source["id"])["observation"]["capturedAt"])

    def test_common_declared_clock_conflicts_with_file_times_and_blocks_linkage(self):
        meta = json.dumps({"clock_id":"capture-session","timestamp_kind":"device_capture","captured_at":"2026-11-01T01:42:35Z"})
        a = tagged_png("gray", offset="+08:00",fraction="014")
        b = tagged_png("blue", offset="+08:00",fraction="014", original="2026:11:01 09:42:39")
        submitted = self.post_images(a,b,metadata=meta,paired_metadata=meta,pair_options=json.dumps(pairs.options()))
        self.assertEqual(submitted.status_code,202)
        task_id = submitted.json()["data"]["id"]
        with patch("app.analysis_worker.predict_image",return_value=pipeline.prediction()), patch(
                "app.analysis_worker.predict_visible_defect",return_value=pipeline.prediction("RGB")):
            self.worker.run_one()
        result=self.task_result(task_id)["result"]
        fusion=result["fusion"]
        self.assertEqual(result["registration"]["state"],"accepted")
        self.assertEqual((fusion["state"],fusion["temporalStatus"],fusion["matches"]),("held","source_conflict",[]))
        self.assertEqual(fusion["fileClockCheck"]["fileRgbMinusThermalMs"],4000)
        self.assertEqual(len(result["predictions"]),2)
        self.assertEqual(self.client.get(f"/api/v1/analysis/tasks/{task_id}/fusion-image").status_code,409)
        package=self.client.get(f"/api/v1/analysis/tasks/{task_id}/field-package")
        with ZipFile(io.BytesIO(package.content)) as z:
            self.assertIn("文件内时差与声明时差冲突",z.read("report.html").decode())

    def test_verified_package_originals_reviews_positions_hashes_and_escape(self):
        source=self.execute({"metadata":json.dumps({"source_name":"旧站 <样图> & 01"})})
        oid=source["observationId"]
        dispatch=self.client.post(f"/api/v1/live/observations/{oid}/dispatch",json={"detection_index":0,
            "location":"三排二号组件","owner":"现场执行","reviewer":"验收人员","priority":"中",
            "review_note":"现场记录 <图一> & 编号已核对", "due_at":(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()})
        self.assertEqual(dispatch.status_code,200,dispatch.text)
        response=self.client.get("/api/v1/analysis/tasks/"+source["id"]+"/field-package")
        self.assertEqual(response.status_code,200,response.content[:160])
        self.assertEqual(response.headers["content-type"],"application/zip")
        with ZipFile(io.BytesIO(response.content)) as z:
            manifest=json.loads(z.read("manifest.json"))
            self.assertEqual(set(z.namelist())-{"manifest.json"}, {f["path"] for f in manifest["files"]})
            for f in manifest["files"]:
                self.assertEqual(hashlib.sha256(z.read(f["path"])).hexdigest(), f["sha256"])
            self.assertEqual(z.read("originals/RGB.png"),pipeline.image_bytes("blue"))
            self.assertEqual(z.read("originals/THERMAL.png"),pipeline.image_bytes())
            archived=json.loads(z.read("analysis.json"))
            self.assertEqual(archived["workOrders"][0]["fieldLocation"],"三排二号组件")
            self.assertEqual(archived["workOrders"][0]["id"],dispatch.json()["data"]["id"])
            html=z.read("report.html").decode()
            self.assertIn("&lt;图一&gt; &amp; 编号已核对",html)
            self.assertIn("采集时间未知",html)
            self.assertIn("已派单",html)
            self.assertEqual(html.count('<rect '),2)

    def test_station_grant_covers_evidence_receipt_queue_and_linked_order(self):
        from app.models import EnergyMember, EnergyStation, User
        from app.security import current_user
        from app.main import app
        task=self.execute()
        root="/api/v1/analysis/tasks/"+task["id"]
        observation="/api/v1/live/observations/"+task["observationId"]
        dispatch=self.client.post(observation+"/dispatch", json={"detection_index":0,"location":"三排二号",
            "owner":"现场执行","reviewer":"验收人员","priority":"中","review_note":"复核组件编号",
            "due_at":(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()})
        order="/api/v1/work-orders/"+dispatch.json()["data"]["id"]
        reader=User(id="field-reader", name="外站复核", email="reader@test.example", password_hash="test", role="viewer")
        station=EnergyStation(id="scope-qa", name="测试")
        self.db.add_all([reader,station]);self.db.commit()
        app.dependency_overrides[current_user]=lambda:reader
        urls=[root, root+"/frames/RGB?original=true",root+"/export",root+"/field-package",observation,order]
        for uri in urls:
            self.assertEqual(self.client.get(uri).status_code,404,uri)
        self.assertEqual(self.client.get("/api/v1/analysis/queue").json()["data"]["states"],{})
        missions="/api/v1/missions?inspection_only=true"
        self.assertFalse(self.client.get(missions).json()["data"])
        member=EnergyMember(station_id=station.id,user_id=reader.id)
        self.db.add(member);self.db.commit()
        for uri in urls:
            self.assertEqual(self.client.get(uri).status_code,200,uri)
        self.assertTrue(self.client.get(missions).json()["data"])
        self.db.delete(member);self.db.commit()
        self.assertEqual(self.client.get(order).status_code,404)
        self.assertEqual(self.client.get(root+"/export").status_code,404)

    def test_export_uses_one_read_snapshot_while_a_field_order_changes(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from sqlalchemy import create_engine, update
        from sqlalchemy.orm import Session
        from app import analysis_api
        from app.models import WorkOrder
        task = self.execute()
        dispatched = self.client.post("/api/v1/live/observations/"+task["observationId"]+"/dispatch", json={
            "detection_index":0, "location":"三排二号", "owner":"现场执行", "reviewer":"验收人员", "priority":"中",
            "review_note":"组件位置已经人工核实", "due_at":(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()})
        order_id=dispatched.json()["data"]["id"]
        self.db.commit()
        with TemporaryDirectory() as path:
            engine=create_engine("sqlite:///"+str(Path(path)/"review.db"))
            src, dst=self.engine.raw_connection(), engine.raw_connection()
            try:
                src.driver_connection.backup(dst.driver_connection)
                dst.driver_connection.execute("PRAGMA journal_mode=WAL")
            finally:
                src.close()
                dst.close()
            original=analysis_api.task_reviews
            def changed_during_export(db, row):
                reviews=original(db,row)
                with engine.begin() as writer:
                    writer.execute(update(WorkOrder).where(WorkOrder.id==order_id).values(status="处理中"))
                return reviews
            try:
                with Session(engine) as reader, patch.object(analysis_api,"task_reviews",changed_during_export):
                    _, packet=analysis_api.export_data(reader,task["id"],self.user)
                    self.assertEqual(packet["workOrders"][0]["status"],"已派发")
                with Session(engine) as later:
                    self.assertEqual(later.get(WorkOrder,order_id).status,"处理中")
            finally:
                engine.dispose()

    def test_tampered_frame_relation_denied_for_original_and_package(self):
        source=self.execute()
        row=self.db.get(AnalysisTask,source["id"])
        row.result={**row.result,"lineage":[{**f,"frameId":"unrelated-frame"} for f in row.result["lineage"]]}
        self.db.commit()
        path="/api/v1/analysis/tasks/"+row.id
        self.assertEqual(self.client.get(path+"/frames/RGB?original=true").status_code,409)
        self.assertEqual(self.client.get(path+"/field-package").status_code,409)

    def test_package_handles_one_failed_channel_without_a_clean_bill_of_health(self):
        task=self.submit(pair=True).json()["data"]["id"]
        with patch("app.analysis_worker.predict_image",side_effect=ValueError("bad")), patch(
                "app.analysis_worker.predict_visible_defect",return_value=pipeline.prediction("RGB")):
            self.worker.run_one()
        response=self.client.get("/api/v1/analysis/tasks/"+task+"/field-package")
        self.assertEqual(response.status_code,200)
        with ZipFile(io.BytesIO(response.content)) as z:
            self.assertIn("originals/THERMAL.png",z.namelist())
            self.assertIn("此通道检测未完成",z.read("report.html").decode())
            self.assertEqual(json.loads(z.read("analysis.json"))["result"]["outcome"],"partial")
