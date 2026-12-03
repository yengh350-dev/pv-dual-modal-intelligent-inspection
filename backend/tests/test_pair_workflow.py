import io
import json
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

from app.models import AnalysisTask, EvidenceFrame
from app.pair_analysis import PairOptions, pair_summary, registered_thermal_preview, spatial_regions
from app.evidence_fusion import associate_evidence
import test_analysis_pipeline as pipeline

prediction = pipeline.prediction
image_bytes = pipeline.image_bytes


def options():
    return {"mode": "control_points", "points": [
        {"rgb": [x, y], "thermal": [x, y], "role": "fit" if i < 6 else "check"}
        for i, (x, y) in enumerate(((.1, .1), (.9, .1), (.9, .9), (.1, .9), (.5, .2), (.5, .8), (.3, .4), (.7, .6)))]}


class PairWorkflowTests(unittest.TestCase):
    setUp = pipeline.PipelineTests.setUp
    tearDown = pipeline.PipelineTests.tearDown
    submit = pipeline.PipelineTests.submit
    task_result = pipeline.PipelineTests.task_result

    def execute(self, fields=None):
        submitted = self.submit(pair=True, **(fields or {}))
        self.assertEqual(submitted.status_code, 202, submitted.text)
        task_id = submitted.json()["data"]["id"]
        with patch("app.analysis_worker.predict_image", return_value=prediction()), patch("app.analysis_worker.predict_visible_defect", return_value=prediction("RGB")):
            self.worker.run_one()
        return self.task_result(task_id)

    def test_default_pair_computes_geometry_instead_of_requiring_json(self):
        result = self.execute()
        self.assertEqual(result["config"]["pairOptions"]["mode"], "auto")
        self.assertIn(result["result"]["registration"]["state"], ["rejected", "needs_review"])
        self.assertEqual(result["result"]["fusion"]["matches"], [])  # Blank frames do not align.
        self.assertEqual(len(result["result"]["predictions"]), 2)
        self.assertFalse(result["result"]["pairSummary"]["automaticDispatchEligible"])
        self.assertEqual(self.client.get(f'/api/v1/analysis/tasks/{result["id"]}/fusion-image').status_code, 409)

    def test_control_points_get_spatial_analysis_without_fabricating_time(self):
        result = self.execute({"pair_options": json.dumps(options())})
        registration, fusion = result["result"]["registration"], result["result"]["fusion"]
        self.assertEqual(registration["state"], "accepted", registration)
        self.assertEqual(fusion["state"], "associated")
        self.assertIsNone(fusion["captureSkewMs"])
        self.assertEqual(fusion["temporalStatus"], "unverified")
        self.assertIn("CAPTURE_CLOCK_UNVERIFIED", fusion["warnings"])
        self.assertEqual(fusion["regions"][0]["kind"], "co_observed")
        self.assertNotIn("confidence", fusion["matches"][0])
        self.assertFalse(result["result"]["pairSummary"]["temperatureAvailable"])
        exported = self.client.get(f'/api/v1/analysis/tasks/{result["id"]}/export').json()
        self.assertEqual(len(exported["result"]["registration"]["inputHashes"]), 2)
        self.assertEqual(exported["config"]["pairOptions"], options())

    def test_both_images_and_registered_overlay_are_real_authenticated_endpoints(self):
        result = self.execute({"pair_options": json.dumps(options())})
        for channel, color in (("RGB", (0, 0, 255)), ("THERMAL", (128, 128, 128))):
            response = self.client.get(f'/api/v1/analysis/tasks/{result["id"]}/frames/{channel}')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["cache-control"], "private, no-store")
            with Image.open(io.BytesIO(response.content)) as frame:
                self.assertEqual(frame.getpixel((20, 20)), color)
                self.assertEqual(frame.size, (64, 48))
        response = self.client.get(f'/api/v1/analysis/tasks/{result["id"]}/fusion-image')
        self.assertEqual(response.status_code, 200)
        with Image.open(io.BytesIO(response.content)) as overlay:
            self.assertEqual(overlay.mode, "RGBA")
            self.assertEqual(overlay.getpixel((20, 20)), (128, 128, 128, 255))
        from app.main import app
        from app.security import current_user
        saved = app.dependency_overrides.pop(current_user)
        try:
            self.assertEqual(self.client.get(f'/api/v1/analysis/tasks/{result["id"]}/frames/RGB').status_code, 401)
            self.assertEqual(self.client.get(f'/api/v1/analysis/tasks/{result["id"]}/fusion-image').status_code, 401)
        finally:
            app.dependency_overrides[current_user] = saved

    def test_time_conflict_blocks_overlay_export_and_keeps_native_evidence(self):
        meta = {"timestamp_kind":"device_capture","clock_id":"camera","captured_at":"2026-10-01T12:00:00Z"}
        task = self.execute({"pair_options":json.dumps(options()), "metadata":json.dumps(meta),
                             "paired_metadata":json.dumps({**meta,"captured_at":"2026-10-01T12:00:01Z"})})
        path = "/api/v1/analysis/tasks/" + task["id"]
        result = self.client.get(path + "/export").json()["result"]
        self.assertEqual(result["registration"]["state"], "accepted")
        self.assertFalse(result["pairSummary"]["spatialReady"])
        self.assertEqual(result["fusion"]["state"], "held")
        self.assertEqual(self.client.get(path + "/fusion-image").status_code, 409)
        for region in result["fusion"]["regions"]:
            self.assertTrue(bool(region["rgbPolygon"]) != bool(region["thermalPolygon"]))
        self.assertEqual(len(result["reviewObservations"]), 2)

    def test_archived_match_with_conflicting_time_flag_keeps_originals_only(self):
        task = self.execute({"pair_options":json.dumps(options())})
        row = self.db.get(AnalysisTask, task["id"])
        row.result = {**row.result, "fusion": {**row.result["fusion"], "state":"associated", "temporalStatus":"outside_tolerance"}}
        self.db.commit()
        base = "/api/v1/analysis/tasks/"+task["id"]
        self.assertEqual(self.client.get(base+"/fusion-image").status_code,409)
        self.assertEqual(self.client.get(base+"/frames/RGB").status_code,200)

    def test_flat_frame_keeps_usable_channel_and_original(self):
        raw = io.BytesIO()
        Image.new("RGB", (64, 48), "black").save(raw, "PNG")
        files = {"image": ("flat.png", raw.getvalue(), "image/png"),
                 "paired_image": ("visible.png", image_bytes("blue"), "image/png")}
        data = {"mission_id": "MSN-PIPE", "modality": "THERMAL", "idempotency_key": "flat-frame"}
        preview = self.client.post("/api/v1/analysis/preview", files={"image": files["image"]}, data=data)
        self.assertEqual(preview.status_code, 422)
        task = self.client.post("/api/v1/analysis/tasks", data=data, files=files).json()["data"]
        with patch("app.analysis_worker.predict_image") as thermal, patch("app.analysis_worker.predict_visible_defect", return_value=prediction("RGB")):
            self.worker.run_one()
        thermal.assert_not_called()
        result = self.task_result(task["id"])["result"]
        self.assertEqual(result["outcome"], "partial")
        self.assertEqual(result["failures"]["THERMAL"], "FRAME_HAS_NO_SPATIAL_DETAIL")
        self.assertEqual([r["modality"] for r in result["reviewObservations"]], ["RGB"])
        path = "/api/v1/analysis/tasks/" + task["id"] + "/frames/THERMAL"
        self.assertEqual(self.client.get(path + "?original=true").content, raw.getvalue())

    def test_unstable_candidate_only_marks_native_image(self):
        rgb, thermal = prediction("RGB"), prediction()
        thermal["detections"][0]["boxNormalized"]["x"] = .33
        reg = {"homography": [1,0,0,0,1,0,0,0,1], "rmse_px": 1, "reference":"camera"}
        fusion = associate_evidence(rgb, thermal, {}, {}, reg, spatial_only=True)
        regions = spatial_regions(rgb, thermal, fusion, {**reg, "state":"accepted"})
        self.assertEqual(len(regions), 2)
        for region in regions:
            self.assertIn("ASSOCIATION_SHIFT_SENSITIVE", region["reviewReasons"])
            self.assertTrue(bool(region["rgbPolygon"]) != bool(region["thermalPolygon"]))

    def test_point_changes_conflict_with_reused_request_id(self):
        body = options()
        self.assertEqual(self.submit(pair=True, pair_options=json.dumps(body)).status_code, 202)
        body["points"][0]["rgb"][0] = .12
        self.assertEqual(self.submit(pair=True, pair_options=json.dumps(body)).status_code, 409)

    def test_manual_validation_rejects_missing_duplicate_or_nonfinite_points(self):
        for body in ({"mode": "unknown"}, {"mode": "control_points", "points": []}, {"mode": "auto", "points": options()["points"]}):
            self.assertEqual(self.submit(pair=True, pair_options=json.dumps(body)).status_code, 422)
        body = options()
        body["points"][-1] = {**body["points"][0], "role": "check"}
        self.assertEqual(self.submit(pair=True, pair_options=json.dumps(body)).status_code, 422)
        body = options()
        body["points"][0]["rgb"][0] = float("nan")
        self.assertEqual(self.submit(pair=True, pair_options=json.dumps(body)).status_code, 422)

    def test_two_registration_sources_are_not_silently_mixed(self):
        mapping = {"homography": [1,0,0,0,1,0,0,0,1], "reference": "calibrated", "rmse_px": 1}
        self.assertEqual(self.submit(pair=True, pair_options=json.dumps(options()), registration=json.dumps(mapping)).status_code, 422)
        self.assertEqual(self.submit(pair=False, pair_options=json.dumps(options())).status_code, 422)

    def test_original_changed_after_analysis_cannot_be_used_for_overlay(self):
        result = self.execute({"pair_options": json.dumps(options())})
        task = self.db.get(AnalysisTask, result["id"])
        frame = self.db.get(EvidenceFrame, task.frame_id)
        frame.image = image_bytes("red")
        self.db.commit()
        self.assertEqual(self.client.get(f'/api/v1/analysis/tasks/{result["id"]}/fusion-image').status_code, 409)

    def test_rgb_candidates_are_reviewable_when_thermal_has_none(self):
        task_id = self.submit(pair=True).json()["data"]["id"]
        empty = {**prediction(), "count": 0, "detections": []}
        with patch("app.analysis_worker.predict_image", return_value=empty), patch("app.analysis_worker.predict_visible_defect", return_value=prediction("RGB")):
            self.worker.run_one()
        result = self.task_result(task_id)
        self.assertEqual(result["observation"]["modality"], "RGB")
        self.assertEqual({o["modality"]: o["count"] for o in result["result"]["reviewObservations"]}, {"THERMAL": 0, "RGB": 1})
        exported = self.client.get(f'/api/v1/analysis/tasks/{task_id}/export').json()
        self.assertEqual({r["modality"] for r in exported["reviews"]}, {"RGB", "THERMAL"})
        self.assertTrue(all(r["workOrderId"] is None for r in exported["reviews"]))

    def test_correction_receives_exact_jpeg_and_default_preview_stays_png(self):
        jpeg = io.BytesIO()
        Image.new("RGB",(64,48),"yellow").save(jpeg, "JPEG")
        original = jpeg.getvalue()
        response = self.client.post("/api/v1/analysis/tasks", data={
            "mission_id":"MSN-PIPE","modality":"RGB","idempotency_key":"original-byte-test"},
            files={"image":("original.jpg",original,"image/jpeg"),"paired_image":("ir.png",image_bytes(),"image/png")})
        self.assertEqual(response.status_code,202,response.text)
        url = "/api/v1/analysis/tasks/"+response.json()["data"]["id"]+"/frames/RGB"
        from app.analysis_api import decode_slots
        with decode_slots, decode_slots:
            self.assertEqual(self.client.get(url).status_code, 429)
            archived = self.client.get(url,params={"original":True})
        self.assertEqual(archived.content, original)
        self.assertEqual(archived.headers["content-type"], "image/jpeg")
        self.assertEqual(self.client.get(url).headers["content-type"], "image/png")

    def test_followup_links_to_exact_review_and_is_exported_both_ways(self):
        source = self.execute()
        thermal = next(item for item in source["reviews"] if item["modality"] == "THERMAL")
        oid = thermal["observationId"]
        ref = {"observationId":oid, "detectionIndex":0, "revision":1}
        review_url = f"/api/v1/live/observations/{oid}/candidates/0/review"
        decision = {"decision":"recapture", "revision":0, "note":"需要补拍该排组件的铭牌"}
        self.assertEqual(self.client.put(review_url, json=decision).status_code, 200)
        def submit_again(key="followup-01", reference=ref, mission="MSN-PIPE"):
            return self.client.post("/api/v1/analysis/tasks", data={"mission_id":mission, "modality":"RGB",
                "idempotency_key":key, "follow_up":json.dumps(reference)},
                files={"image":("new.png", pipeline.image_bytes("red"), "image/png")})
        self.assertEqual(self.submit(key="old-files", pair=True, follow_up=json.dumps(ref)).status_code, 422)
        self.assertEqual(submit_again(reference={**ref, "revision":2}).status_code, 409)
        self.db.add(pipeline.Mission(id="OTHER", name="测试", site="另站", aircraft="未连接", payload="RGBT", status="进行中"))
        self.db.commit()
        self.assertEqual(submit_again(mission="OTHER").status_code, 422)
        new = submit_again()
        self.assertEqual(new.status_code, 202, new.text)
        task_id = new.json()["data"]["id"]
        self.assertTrue(submit_again().json()["existing"])
        self.assertEqual(self.submit(key="followup-01").status_code, 409)
        with patch("app.analysis_worker.predict_visible_defect", return_value=prediction("RGB")):
            self.worker.run_one()
        old_export = self.client.get(f"/api/v1/analysis/tasks/{source['id']}/export").json()
        current = next(item for item in old_export["reviews"] if item["observationId"] == oid)
        self.assertEqual(current["followups"], [{"taskId":task_id, "detectionIndex":0, "revision":1, "state":"succeeded"}])
        self.assertEqual(current["reviewSummary"]["recapture"], 1)
        self.assertEqual(current["reviewHistory"][0]["note"], decision["note"])
        self.assertEqual(self.client.get(f"/api/v1/analysis/tasks/{task_id}/export").json()["config"]["followupOf"], ref)
        self.assertEqual(self.client.get("/api/v1/live/observations/"+oid).json()["data"]["followups"], current["followups"])
        self.assertEqual(self.client.put(review_url, json={**decision, "decision":"pending","revision":1}).status_code, 200)
        self.assertEqual(submit_again(key="followup-02").status_code, 409)
        self.assertTrue(submit_again().json()["existing"])

    def test_partial_external_calibration_rejected(self):
        for registration in ({"reference":"missing matrix"}, {"homography":[1,0,0,0,1,0,0,0,1]}):
            self.assertEqual(self.submit(pair=True, registration=json.dumps(registration)).status_code,422)

    def test_registration_policy_is_pinned_while_job_is_queued(self):
        task_id = self.submit(pair=True).json()["data"]["id"]
        task = self.db.get(AnalysisTask, task_id)
        task.config = {**task.config, "registrationPolicyVersion": "changed-policy"}
        self.db.commit()
        with patch("app.analysis_worker.predict_image", return_value=prediction()), patch("app.analysis_worker.predict_visible_defect", return_value=prediction("RGB")), patch("app.analysis_worker.register_pair") as register:
            self.worker.run_one()
        result = self.task_result(task_id)["result"]
        register.assert_not_called()
        self.assertEqual(result["fusion"]["reasons"], ["REGISTRATION_POLICY_CHANGED"])
        self.assertEqual(len(result["predictions"]), 2)

    def test_matching_model_cannot_change_after_submission(self):
        with patch("app.analysis_api.learned_identity", return_value={"weightsSha256": "old"}):
            task_id = self.submit(pair=True).json()["data"]["id"]
        with patch("app.analysis_worker.learned_identity", return_value={"weightsSha256": "new"}), patch("app.analysis_worker.predict_image", return_value=prediction()), patch("app.analysis_worker.predict_visible_defect", return_value=prediction("RGB")), patch("app.analysis_worker.register_pair") as register:
            self.worker.run_one()
        result = self.task_result(task_id)["result"]
        register.assert_not_called()
        self.assertEqual(result["fusion"]["reasons"], ["REGISTRATION_MODEL_CHANGED"])
        self.assertEqual(len(result["predictions"]), 2)

    def test_newly_installed_matcher_is_not_silently_added_to_queued_job(self):
        with patch("app.analysis_api.learned_identity", return_value=None):
            task_id = self.submit(pair=True).json()["data"]["id"]
        with patch("app.analysis_worker.predict_image", return_value=prediction()), patch("app.analysis_worker.predict_visible_defect", return_value=prediction("RGB")), patch("app.analysis_worker.register_pair", return_value={"state": "rejected", "reasons": ["NO_MATCH"], "rmsePx": None}) as register:
            self.worker.run_one()
        self.assertFalse(register.call_args.kwargs["learned_enabled"])
        self.assertEqual(self.task_result(task_id)["state"], "succeeded")


class PairGeometryTests(unittest.TestCase):
    def test_oblique_bounds_enclose_translations_and_tighten_the_coarse_envelope(self):
        import cv2
        rgb, thermal = prediction("RGB"), prediction()
        matrix = np.array([[1,.3,-.08],[0,1,0],[0,0,1.]], dtype=float)
        mapping = {"homography":matrix.ravel().tolist(), "reference":"fixture", "rmse_px":1.5}
        result = associate_evidence(rgb, thermal, {}, {}, mapping, spatial_only=True)
        legacy = associate_evidence(rgb, thermal, {}, {}, mapping, spatial_only=True,
                                    association_version="spatial-association-3.1")
        self.assertEqual(legacy["refinedObliquePairs"], 0)
        self.assertEqual(legacy["version"], "spatial-association-3.1")
        self.assertEqual(result["refinedObliquePairs"], 1)
        bound = result["matchStability"][0]
        corners = np.float32([[.2,.2],[.4,.2],[.4,.4],[.2,.4]])
        poly = cv2.perspectiveTransform(corners[None], matrix)[0]
        area = cv2.contourArea(poly) + cv2.contourArea(corners)
        def iou(box):
            overlap = min(cv2.intersectConvexConvex(poly, box.astype(np.float32))[0], cv2.contourArea(corners))
            return overlap / (area - overlap)
        shift = np.array([1.5/64, 1.5/48])
        delta = np.array([[-1,-1],[1,-1],[1,1],[-1,1]])*shift
        self.assertGreater(bound["lowerIoU"], iou(corners-delta)+.01)
        values = [iou(corners + [x,y]) for x in np.linspace(-shift[0],shift[0],13)
                  for y in np.linspace(-shift[1],shift[1],13)]
        self.assertLessEqual(bound["lowerIoU"], min(values)+2e-6)
        self.assertGreaterEqual(bound["upperIoU"], max(values)-2e-6)

    def test_spatial_only_does_not_relax_invalid_matrix_or_clock_schema(self):
        mapping = {"homography": [0] * 9, "reference": "computed", "rmse_px": 0}
        fusion = associate_evidence(prediction(), prediction(), {}, {}, mapping, spatial_only=True)
        self.assertEqual(fusion["state"], "held")
        self.assertIn("MAPPING_DEGENERATE", fusion["reasons"])

    def test_one_channel_footprint_is_not_a_detection_in_other_channel(self):
        rgb, thermal = prediction("RGB"), {**prediction(), "count": 0, "detections": []}
        registration = {"state": "accepted", "homography": [1,0,.1,0,1,0,0,0,1]}
        region = spatial_regions(rgb, thermal, {"matches": []}, registration)[0]
        self.assertEqual(region["kind"], "rgb_only")
        self.assertIsNone(region["thermalIndex"])
        np.testing.assert_allclose(region["thermalPolygon"][0], [.3, .2], atol=1e-6)
        rejected = spatial_regions(rgb, thermal, {"matches": []}, {"state": "rejected"})[0]
        self.assertIsNone(rejected["thermalPolygon"])

    def test_fusion_preview_is_normalized_and_transparent_outside_common_view(self):
        source = np.zeros((40, 80, 3), dtype=np.uint8)
        source[:] = [10, 20, 30]
        output = io.BytesIO()
        Image.fromarray(source).save(output, "PNG")
        # RGB x in0..1 maps to thermal x-0.25; RGB left quarter has no data.
        png = registered_thermal_preview(image_bytes(), output.getvalue(), [1,0,-.25,0,1,0,0,0,1])
        with Image.open(io.BytesIO(png)) as image:
            self.assertEqual(image.size, (64, 48))
            self.assertEqual(image.getpixel((2, 24))[3], 0)
            self.assertEqual(image.getpixel((32, 24)), (10,20,30,255))

    def test_local_registration_never_projects_candidates_outside_support(self):
        support = {"rgb": [[.5,.5],[.9,.5],[.9,.9],[.5,.9]], "thermal": [[.5,.5],[.9,.5],[.9,.9],[.5,.9]]}
        mapping = {"homography": [1,0,0,0,1,0,0,0,1], "rmse_px": .1, "reference": "computed"}
        rgb, thermal = prediction("RGB"), prediction()
        fusion = associate_evidence(rgb, thermal, {}, {}, mapping, spatial_only=True, support_polygons=support)
        self.assertEqual(fusion["matches"], [])
        self.assertIn("OUTSIDE_REGISTRATION_SUPPORT", fusion["reasons"])
        registration = {"state": "accepted", "homography": mapping["homography"], "supportPolygons": support}
        regions = spatial_regions(rgb, thermal, fusion, registration)
        self.assertIsNone(regions[0]["thermalPolygon"])
        self.assertIsNone(regions[1]["rgbPolygon"])
        image = registered_thermal_preview(image_bytes(), image_bytes("red"), mapping["homography"], support_polygons=support)
        with Image.open(io.BytesIO(image)) as overlay:
            self.assertEqual(overlay.getpixel((10,10))[3], 0)
            self.assertEqual(overlay.getpixel((40,30))[3], 255)

    def test_known_capture_conflict_keeps_images_but_holds_co_observation(self):
        rgb_meta = {"clock_id":"paired","timestamp_kind":"device_capture","captured_at":"2026-10-01T12:00:00Z"}
        thermal_meta = {**rgb_meta, "captured_at":"2026-10-01T12:00:01Z"}
        mapping = {"homography":[1,0,0,0,1,0,0,0,1], "rmse_px":1, "reference":"computed"}
        fusion = associate_evidence(prediction("RGB"), prediction(), rgb_meta, thermal_meta, mapping, spatial_only=True)
        self.assertEqual(fusion["matches"], [])
        self.assertEqual(fusion["state"], "held")
        self.assertEqual(fusion["captureSkewMs"], 1000)
        self.assertIn("CAPTURE_SKEW_EXCEEDED", fusion["reasons"])

    def test_projected_box_requires_target_channel_support(self):
        mapping = {"homography":[1,0,0,0,1,0,0,0,1],"rmse_px":0,"reference":"computed"}
        thermal = prediction()
        thermal["detections"][0]["boxNormalized"] = {"x":.3,"y":.2,"width":.1,"height":.2}
        support = {"thermal":[[.3,.1],[.6,.1],[.6,.6],[.3,.6]]}
        result = associate_evidence(prediction("RGB"),thermal,{}, {},mapping,spatial_only=True,support_polygons=support)
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["outsideSupportRgb"], [0])

    def test_failure_is_not_reported_as_no_defects(self):
        summary = pair_summary({}, {}, None)
        self.assertIn("未完整完成", summary["conclusion"])
        empty = {"RGB": {"count": 0}, "THERMAL": {"count": 0}}
        self.assertIn("不等于组件无缺陷", pair_summary(empty, {}, None)["conclusion"])
