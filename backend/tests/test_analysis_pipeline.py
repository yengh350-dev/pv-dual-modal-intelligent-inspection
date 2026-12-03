import io
import json
import unittest
from datetime import timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models import AnalysisTask, EvidenceFrame, EvidencePair, LiveObservation, Mission, User, utcnow
from app.security import current_user
from app.analysis_worker import AnalysisWorker, inference_slot, MAX_ATTEMPTS, model_snapshots
from app.evidence_fusion import associate_evidence, Registration


def image_bytes(color="gray"):
    output = io.BytesIO()
    frame = Image.new("RGB", (64, 48), color)
    frame.putpixel((0, 0), (12, 34, 56))
    frame.save(output, "PNG")
    return output.getvalue()


def prediction(modality="THERMAL"):
    return {**model_snapshots([modality])[modality], "image": {"width": 64, "height": 48}, "elapsedMs": 10,
        "reviewRequired": True, "count": 1, "detections": [{"className": "hotspot", "confidence": .8,
        "box": {"x1": 10, "y1": 10, "x2": 20, "y2": 20},
        "boxNormalized": {"x": .2, "y": .2, "width": .2, "height": .2}}]}


class FusionTests(unittest.TestCase):
    def setUp(self):
        self.meta = {"timestamp_kind": "device_capture", "clock_id": "camera-clock",
                     "captured_at": "2026-10-05T00:00:00+00:00"}
        self.mapping = {"homography": [1, 0, 0, 0, 1, 0, 0, 0, 1], "reference": "calibration-v1", "rmse_px": 1}

    def fuse(self, **changes):
        return associate_evidence(prediction(), prediction(), self.meta, changes.get("meta", self.meta), changes.get("mapping", self.mapping))

    def test_valid_pair_matches_but_does_not_average_confidence(self):
        result = self.fuse()
        self.assertEqual(result["state"], "associated")
        self.assertEqual(result["matches"], [{"rgbIndex": 0, "thermalIndex": 0, "spatialIoU": 1.0}])
        self.assertNotIn("confidence", result["matches"][0])

    def test_unknown_clock_skew_and_registration_are_held(self):
        self.assertEqual(self.fuse(meta={})["state"], "held")
        self.assertIn("CAPTURE_SKEW_EXCEEDED", self.fuse(meta={**self.meta, "captured_at": "2026-10-05T00:00:01+00:00"})["reasons"])
        self.assertEqual(self.fuse(mapping={**self.mapping, "rmse_px": 4})["state"], "held")

    def test_below_cutoff_but_within_residual_band_requires_review(self):
        thermal = prediction()
        thermal["detections"][0]["boxNormalized"]["x"] = .34
        result = associate_evidence(prediction(), thermal, self.meta, self.meta, self.mapping)
        self.assertFalse(result["matches"])
        for channel in ("RGB", "THERMAL"):
            self.assertIn("ASSOCIATION_NEAR_THRESHOLD", result["candidateReview"][channel]["0"])

    def test_exact_shift_extrema_match_independent_rectangle_intersections(self):
        import itertools
        import numpy as np
        from app.evidence_fusion import rectangle_shift_iou
        rng = np.random.default_rng(347)
        for _ in range(60):
            left, top, w, h, tx, ty, tw, th = rng.uniform(.05, .45, 8)
            dx, dy = rng.uniform(.001, .1, 2)
            a = np.array([left, top, left+w, top+h])
            b = np.array([tx, ty, tx+tw, ty+th])
            nominal, lower, upper = rectangle_shift_iou(a, b[None], np.array([dx, dy]))
            values = []
            for x, y in itertools.product(
                    [-dx, dx, 0, np.clip(tx+tw/2-left-w/2, -dx, dx)],
                    [-dy, dy, 0, np.clip(ty+th/2-top-h/2, -dy, dy)]):
                moved = a + [x, y, x, y]
                overlap = np.maximum(0, np.minimum(moved[2:], b[2:])-np.maximum(moved[:2], b[:2])).prod()
                score = overlap/(w*h+tw*th-overlap)
                values.append(score)
                if x == 0 and y == 0:
                    self.assertAlmostEqual(nominal[0], score)
            self.assertAlmostEqual(lower[0], min(values))
            self.assertAlmostEqual(upper[0], max(values))

    def test_degenerate_and_projective_pole_matrices_are_held(self):
        self.assertIn("MAPPING_DEGENERATE", self.fuse(mapping={**self.mapping, "homography": [0] * 9})["reasons"])
        self.assertIn("MAPPING_POLE", self.fuse(mapping={**self.mapping, "homography": [1, 0, 0, 0, 1, 0, -2, 0, 1]})["reasons"])

    def test_competing_identical_detections_abstain_instead_of_arbitrary_match(self):
        rgb = prediction()
        rgb["detections"] *= 2
        result = associate_evidence(rgb, prediction(), self.meta, self.meta, self.mapping)
        self.assertEqual(result["matches"], [])
        self.assertEqual(len(result["unmatchedRgb"]), 2)
        self.assertIn("ASSOCIATION_AMBIGUOUS", result["reasons"])

    def test_distinct_pairs_are_one_to_one(self):
        rgb, thermal = prediction(), prediction()
        extra = {**rgb["detections"][0], "boxNormalized": {"x": .7, "y": .7, "width": .2, "height": .2}}
        rgb["detections"].append(extra)
        thermal["detections"].append(extra)
        result = associate_evidence(rgb, thermal, self.meta, self.meta, self.mapping)
        self.assertEqual([(m["rgbIndex"], m["thermalIndex"]) for m in result["matches"]], [(0, 0), (1, 1)])

    def test_rival_just_below_cutoff_counts_in_both_directions(self):
        from copy import deepcopy
        left, right = prediction(), prediction()
        left["detections"][0]["boxNormalized"]["x"] = .5
        right["detections"][0]["boxNormalized"]["x"] = .37
        rival = deepcopy(right["detections"][0])
        rival["boxNormalized"]["x"] = .635
        right["detections"].append(rival)
        for a, b in ((left, right), (right, left)):
            result = associate_evidence(a, b, self.meta, self.meta, {**self.mapping, "rmse_px": 0})
            self.assertEqual(result["matches"], [])
            self.assertIn("ASSOCIATION_AMBIGUOUS", result["reasons"])

    def test_near_threshold_overlap_must_survive_registration_error(self):
        thermal = prediction()
        thermal["detections"][0]["boxNormalized"]["x"] = .33
        nominal = associate_evidence(prediction(), thermal, self.meta, self.meta, {**self.mapping, "rmse_px": 0})
        self.assertEqual(len(nominal["matches"]), 1)
        result = associate_evidence(prediction(), thermal, self.meta, self.meta, self.mapping)
        self.assertEqual(result["matches"], [])
        self.assertIn("ASSOCIATION_SHIFT_SENSITIVE", result["candidateReview"]["THERMAL"]["0"])

    def test_measured_local_error_can_hold_an_apparently_exact_fit(self):
        from app.evidence_fusion import measured_shift_scale
        radius = measured_shift_scale({"rmsePx": .1, "metrics":{"fit":{"symmetricP95ThermalPx":.2},
            "spatialHoldout":{"folds":[{"medianThermalPx":None},{"medianThermalPx":4.8}]}}})
        self.assertEqual(radius, 4.8)
        result = associate_evidence(prediction(), prediction(), self.meta, self.meta, self.mapping, shift_scale_px=radius)
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["sensitivityRadiusPx"], radius)

    def test_sensitivity_interval_contains_translated_overlaps(self):
        rgb, thermal = prediction(), prediction()
        thermal["detections"][0]["boxNormalized"].update(x=.225,y=.23)
        result = associate_evidence(rgb, thermal, self.meta, self.meta, self.mapping)
        stability = result["matchStability"][0]
        for dx in (-1, -.25, 0, .75, 1):
            for dy in (-1, -.5, 0, .3, 1):
                rgb["detections"][0]["boxNormalized"].update(x=.2+dx/64, y=.2+dy/48)
                shifted = associate_evidence(rgb, thermal, self.meta, self.meta, {**self.mapping, "rmse_px": 0})
                score = shifted["matches"][0]["spatialIoU"]
                self.assertLessEqual(stability["lowerIoU"]-1e-6, score)
                self.assertLessEqual(score, stability["upperIoU"]+1e-6)

    def test_dense_ties_bound_diagnostic_payload_and_keep_every_candidate(self):
        rgb, thermal = prediction(), prediction()
        rgb["detections"] *= 20
        thermal["detections"] *= 20
        result = associate_evidence(rgb, thermal, self.meta, self.meta, self.mapping)
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["ambiguousPairCount"], 400)
        self.assertEqual(len(result["ambiguousCandidates"]), 300)
        self.assertEqual(len(result["candidateReview"]["RGB"]), 20)

    def test_valid_edge_overlap_is_clipped_not_discarded(self):
        rgb, thermal = prediction(), prediction()
        rgb["detections"][0]["boxNormalized"] = {"x": .7, "y": .2, "width": .2, "height": .2}
        thermal["detections"][0]["boxNormalized"] = {"x": .85, "y": .2, "width": .15, "height": .2}
        mapping = {**self.mapping, "homography": [1, 0, .15, 0, 1, 0, 0, 0, 1]}
        result = associate_evidence(rgb, thermal, self.meta, self.meta, mapping)
        self.assertEqual(result["clippedMappingRgb"], [0])
        self.assertAlmostEqual(result["matches"][0]["spatialIoU"], 1)

    def test_mapping_with_less_than_half_visible_area_is_rejected(self):
        mapping = {**self.mapping, "homography": [1, 0, .75, 0, 1, 0, 0, 0, 1]}
        result = self.fuse(mapping=mapping)
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["rejectedMappingRgb"], [0])

    def test_invalid_geometry_and_unresolved_small_targets_do_not_match(self):
        rgb, thermal = prediction(), prediction()
        for item in (rgb, thermal):
            item["detections"][0]["boxNormalized"] = {"x": .2, "y": .2, "width": .01, "height": .01}
        result = associate_evidence(rgb, thermal, self.meta, self.meta, self.mapping)
        self.assertIn("TARGET_BELOW_REGISTRATION_RESOLUTION", result["reasons"])
        self.assertEqual(result["matches"], [])
        thermal["detections"][0]["boxNormalized"]["width"] = float("nan")
        result = associate_evidence(rgb, thermal, self.meta, self.meta, self.mapping)
        self.assertEqual(result["rejectedGeometryThermal"], [0])
        self.assertEqual(result["matches"], [])

    def test_clipping_and_float_rounding_cannot_create_zero_area_targets(self):
        for x in (1., .75):
            with self.subTest(x=x):
                rgb, thermal = prediction(), prediction()
                thermal["detections"][0]["boxNormalized"] = {"x": x, "y": .2, "width": 1e-10, "height": .1}
                result = associate_evidence(rgb, thermal, self.meta, self.meta, self.mapping)
                self.assertEqual(result["rejectedGeometryThermal"], [0])
                self.assertEqual(result["matches"], [])

    def test_malformed_registration_and_missing_capture_time_are_held(self):
        self.assertEqual(self.fuse(mapping={**self.mapping, "homography": [1, 2]})["state"], "held")
        self.assertEqual(self.fuse(meta={**self.meta, "captured_at": None})["state"], "held")

    def test_empty_predictions_have_no_forced_match(self):
        empty = {**prediction(), "count": 0, "detections": []}
        result = associate_evidence(empty, empty, self.meta, self.meta, self.mapping)
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["unmatchedRgb"], [])

    def test_nonfinite_metadata_rejected(self):
        with self.assertRaises(ValueError):
            Registration(homography=[float("nan")] * 9)

    def test_homogeneous_matrix_scale_does_not_change_association(self):
        scaled = {**self.mapping, "homography": [v * 1e-20 for v in self.mapping["homography"]]}
        self.assertEqual(self.fuse(mapping=scaled)["matches"], self.fuse()["matches"])

    def test_browser_utc_suffix_is_supported_by_fusion(self):
        self.assertEqual(self.fuse(meta={**self.meta, "captured_at": "2026-10-05T00:00:00Z"})["state"], "associated")


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.factory = sessionmaker(bind=self.engine)
        self.db = self.factory()
        self.user = User(id="pipeline-user", name="测试", email="pipeline@example.com", password_hash="test", role="admin")
        self.db.add(self.user)
        self.db.add(Mission(id="MSN-PIPE", name="测试", site="测试", aircraft="未连接", payload="RGBT", status="进行中"))
        self.db.commit()
        app.dependency_overrides[get_db] = lambda: self.db
        app.dependency_overrides[current_user] = lambda: self.user
        self.client = TestClient(app)
        self.worker = AnalysisWorker(self.factory)

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()
        self.db.close()
        self.engine.dispose()

    def submit(self, key="request-0001", pair=False, **fields):
        files = {"image": ("frame.png", image_bytes(), "image/png")}
        if pair:
            files["paired_image"] = ("rgb.png", image_bytes("blue"), "image/png")
        return self.client.post("/api/v1/analysis/tasks", data={"mission_id": "MSN-PIPE", "modality": "THERMAL",
            "idempotency_key": key, **fields}, files=files)

    def test_artifact_io_releases_db_transaction_and_replay_skips_io(self):
        def read_model(channels):
            self.assertFalse(self.db.in_transaction())
            return model_snapshots(channels)
        with patch("app.analysis_api.model_snapshots", side_effect=read_model) as snapshot:
            first = self.submit()
            replay = self.submit()
        self.assertEqual(first.status_code, 202)
        self.assertTrue(replay.json()["existing"])
        snapshot.assert_called_once()

    def test_idle_recovery_issues_no_database_writes(self):
        from sqlalchemy import event
        statements = []
        def record(connection, cursor, sql, params, context, many):
            statements.append(sql.lstrip().split()[0].upper())
        event.listen(self.engine, "before_cursor_execute", record)
        try:
            self.worker.recover(self.db)
        finally:
            event.remove(self.engine, "before_cursor_execute", record)
        self.assertEqual(statements, ["SELECT"])

    def test_idempotency_and_conflict_do_not_duplicate_frames(self):
        self.assertEqual(self.submit().status_code, 202)
        self.assertTrue(self.submit().json()["existing"])
        self.assertEqual(self.submit(confidence=".5").status_code, 409)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(EvidenceFrame)), 1)

    def test_decode_capacity_rejects_bursts_and_releases_after_errors(self):
        from app.analysis_api import decode_slots
        self.assertTrue(decode_slots.acquire(False))
        self.assertTrue(decode_slots.acquire(False))
        try:
            response = self.submit()
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.headers["retry-after"], "1")
        finally:
            decode_slots.release()
            decode_slots.release()
        response = self.client.post("/api/v1/analysis/tasks", data={"mission_id": "MSN-PIPE", "modality": "THERMAL",
            "idempotency_key": "decode-error"}, files={"image": ("bad.png", b"not-image", "image/png")})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.submit().status_code, 202)

    def test_queue_health_reports_expired_leases_without_inventing_transfer_latency(self):
        task = self.db.get(AnalysisTask, self.submit().json()["data"]["id"])
        task.created_at = utcnow() - timedelta(seconds=180)
        self.db.commit()
        queue = self.client.get("/api/v1/analysis/queue").json()["data"]
        self.assertTrue(queue["overdue"])
        self.assertGreaterEqual(queue["oldestQueuedSeconds"], 180)
        self.assertEqual(queue["admissionScope"], "database_transaction")
        self.assertEqual(queue["inferenceScope"], "single_process")
        task.state, task.lease_until = "running", None
        self.db.commit()
        self.assertEqual(self.client.get("/api/v1/analysis/queue").json()["data"]["expiredLeases"], 1)

    def test_pair_cannot_reference_a_different_primary_even_in_same_mission(self):
        task = self.db.get(AnalysisTask, self.submit(pair=True).json()["data"]["id"])
        other = EvidenceFrame(id="unrelated-primary", mission_id="MSN-PIPE", modality="THERMAL", image=image_bytes(),
            sha256="invalid", width=64, height=48, metadata_json={})
        self.db.add(other)
        task.frame_id = other.id
        self.db.commit()
        with patch("app.analysis_worker.predict_image") as model:
            self.worker.run_one()
            model.assert_not_called()
        self.db.expire_all()
        self.assertEqual(self.db.get(AnalysisTask, task.id).result["failures"]["task"], "EVIDENCE_RELATION_INVALID")

    def test_success_is_versioned_exact_image_and_review_link(self):
        task = self.submit().json()["data"]
        with patch("app.analysis_worker.predict_image", return_value=prediction()) as model:
            self.assertTrue(self.worker.run_one())
            self.assertEqual(model.call_args.kwargs["profile"], "precision")
        result = self.client.get("/api/v1/analysis/tasks/" + task["id"]).json()["data"]
        self.assertEqual(result["state"], "succeeded")
        self.assertTrue(result["observation"]["imageData"].startswith("data:image/png"))
        self.assertEqual(result["result"]["lineage"][0]["width"], 64)
        self.assertEqual(self.client.get("/api/v1/analysis/tasks/" + task["id"] + "/export").status_code, 200)

    def test_browser_sample_with_utc_suffix_can_publish(self):
        task = self.submit(metadata=json.dumps({"timestamp_kind": "browser_sample", "captured_at": "2026-10-05T00:00:00Z"})).json()["data"]
        with patch("app.analysis_worker.predict_image", return_value=prediction()):
            self.worker.run_one()
        result = self.client.get("/api/v1/analysis/tasks/" + task["id"]).json()["data"]
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(result["observation"]["capturedAt"], "2026-10-05T00:00:00+00:00")

    def test_pair_with_unknown_metadata_keeps_predictions_but_holds_fusion(self):
        task = self.submit(pair=True).json()["data"]
        with patch("app.analysis_worker.predict_image", return_value=prediction()), patch("app.analysis_worker.predict_visible_defect", return_value=prediction("RGB")):
            self.worker.run_one()
        result = self.client.get("/api/v1/analysis/tasks/" + task["id"]).json()["data"]["result"]
        self.assertEqual(len(result["predictions"]), 2)
        self.assertEqual(result["fusion"]["state"], "held")

    def test_missing_modality_degrades_without_losing_other_result(self):
        task = self.submit(pair=True).json()["data"]
        with patch("app.analysis_worker.predict_image", side_effect=ValueError("unavailable")), patch("app.analysis_worker.predict_visible_defect", return_value=prediction("RGB")):
            self.worker.run_one()
        result = self.client.get("/api/v1/analysis/tasks/" + task["id"]).json()["data"]
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(result["result"]["fusion"]["state"], "degraded")
        self.assertEqual(result["observation"]["modality"], "RGB")
        self.assertEqual(result["result"]["outcome"], "partial")

    def task_result(self, task_id):
        return self.client.get("/api/v1/analysis/tasks/" + task_id).json()["data"]

    def test_task_pins_deployed_artifacts_and_forwards_iou(self):
        task = self.db.get(AnalysisTask, self.submit().json()["data"]["id"])
        self.assertEqual(task.config["modelSnapshots"], model_snapshots(["THERMAL"]))
        task.config = {**task.config, "iou": .6}
        self.db.commit()
        with patch("app.analysis_worker.predict_image", return_value=prediction()) as model:
            self.worker.run_one()
        self.assertEqual(model.call_args.args[3], .6)
        result = self.task_result(task.id)["result"]
        self.assertTrue(result["provenancePinned"])
        self.assertEqual(len(result["lineage"][0]["canonicalSha256"]), 64)

    def test_changed_deployment_does_not_silently_use_new_model(self):
        task = self.submit().json()["data"]
        changed = {"THERMAL": {**model_snapshots(["THERMAL"])["THERMAL"], "weightsSha256": "changed"}}
        with patch("app.analysis_worker.model_snapshots", return_value=changed), patch("app.analysis_worker.predict_image") as model:
            self.worker.run_one()
        model.assert_not_called()
        result = self.task_result(task["id"])
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["result"]["failures"]["THERMAL"], "MODEL_SNAPSHOT_MISMATCH")

    def test_corrupt_stored_evidence_is_rejected_before_model(self):
        task = self.db.get(AnalysisTask, self.submit().json()["data"]["id"])
        frame = self.db.get(EvidenceFrame, task.frame_id)
        frame.image = image_bytes("red")
        self.db.commit()
        with patch("app.analysis_worker.predict_image") as model:
            self.worker.run_one()
        model.assert_not_called()
        self.assertEqual(self.task_result(task.id)["result"]["failures"]["THERMAL"], "INPUT_HASH_MISMATCH")

    def test_invalid_config_fails_promptly_instead_of_stuck_running(self):
        task = self.db.get(AnalysisTask, self.submit().json()["data"]["id"])
        task.config = {**task.config, "confidence": None}
        self.db.commit()
        self.worker.run_one()
        result = self.task_result(task.id)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(result["result"]["failures"]["task"], "INVALID_TASK_CONFIG")
        self.assertIsNone(self.db.get(AnalysisTask, task.id).lease_token)

    def test_invalid_model_dimensions_do_not_publish_observation(self):
        task = self.submit().json()["data"]
        wrong = {**prediction(), "image": {"width": 1, "height": 1}}
        with patch("app.analysis_worker.predict_image", return_value=wrong):
            self.worker.run_one()
        self.assertEqual(self.task_result(task["id"])["result"]["failures"]["THERMAL"], "MODEL_RESULT_INVALID")
        self.assertEqual(self.db.scalar(select(func.count()).select_from(LiveObservation)), 0)

    def test_fusion_failure_preserves_both_predictions(self):
        task = self.submit(pair=True, registration=json.dumps({
            "homography": [1,0,0,0,1,0,0,0,1], "reference": "test-calibration", "rmse_px": 1})).json()["data"]
        with patch("app.analysis_worker.predict_image", return_value=prediction()), patch("app.analysis_worker.predict_visible_defect", return_value=prediction("RGB")), patch("app.analysis_worker.associate_evidence", side_effect=RuntimeError("failure")):
            self.worker.run_one()
        result = self.task_result(task["id"])
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(len(result["result"]["predictions"]), 2)
        self.assertEqual(result["result"]["fusion"]["reasons"], ["ASSOCIATION_UNAVAILABLE"])

    def test_preview_yields_to_queued_formal_detection(self):
        self.submit()
        with patch("app.analysis_api.predict_image") as model:
            response = self.client.post("/api/v1/analysis/preview", data={"modality": "THERMAL"},
                files={"image": ("frame.png", image_bytes(), "image/png")})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["retry-after"], "2")
        model.assert_not_called()

    def test_other_detection_routes_cannot_bypass_formal_priority(self):
        self.submit()
        for route in ("current", "visible-defect", "panel-segmentation", "cell-anomaly"):
            response = self.client.post("/api/v1/models/" + route + "/predict",
                files={"image": ("frame.png", image_bytes(), "image/png")})
            self.assertEqual(response.status_code, 429, route)
            self.assertEqual(response.headers["retry-after"], "2")

    def test_snapshot_yields_to_formal_queue_and_busy_slot_is_released(self):
        self.submit()
        response = self.client.post("/api/v1/live/observations", data={"mission_id": "MSN-PIPE",
            "source_kind": "recording", "source_name": "QA recording", "modality": "THERMAL",
            "media_time": 1, "captured_at": utcnow().isoformat()},
            files={"image": ("frame.png", image_bytes(), "image/png")})
        self.assertEqual(response.status_code, 429)
        self.assertTrue(inference_slot.acquire(blocking=False))
        inference_slot.release()

    def test_pixel_identical_pair_with_different_metadata_is_rejected(self):
        output = io.BytesIO()
        info = PngImagePlugin.PngInfo()
        info.add_text("description", "different file encoding")
        Image.open(io.BytesIO(image_bytes())).save(output, "PNG", pnginfo=info)
        response = self.client.post("/api/v1/analysis/tasks", data={"mission_id": "MSN-PIPE",
            "modality": "THERMAL", "idempotency_key": "same-pixels"}, files={
            "image": ("a.png", image_bytes(), "image/png"), "paired_image": ("b.png", output.getvalue(), "image/png")})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.db.scalar(select(func.count()).select_from(EvidenceFrame)), 0)

    def test_expired_lease_cannot_be_resurrected_by_heartbeat(self):
        task = self.db.get(AnalysisTask, self.submit().json()["data"]["id"])
        task.state, task.lease_token, task.lease_until = "running", "token", utcnow() - timedelta(seconds=1)
        self.db.commit()
        self.assertFalse(self.worker.renew_lease(task.id, "token"))
        task.lease_until = utcnow() + timedelta(seconds=60)
        self.db.commit()
        self.assertTrue(self.worker.renew_lease(task.id, "token"))
        self.assertFalse(self.worker.renew_lease(task.id, "wrong"))

    def test_missing_lease_is_recovered(self):
        task = self.db.get(AnalysisTask, self.submit().json()["data"]["id"])
        task.state, task.lease_until, task.attempts = "running", None, 1
        self.db.commit()
        self.worker.recover(self.db)
        self.db.refresh(task)
        self.assertEqual(task.state, "queued")

    def test_cancel_queued_and_running_results_do_not_publish(self):
        task = self.submit().json()["data"]
        self.assertEqual(self.client.post("/api/v1/analysis/tasks/" + task["id"] + "/cancel").json()["data"]["state"], "cancelled")
        task = self.submit(key="request-0002").json()["data"]
        def cancel(*args, **kwargs):
            self.client.post("/api/v1/analysis/tasks/" + task["id"] + "/cancel")
            return prediction()
        with patch("app.analysis_worker.predict_image", side_effect=cancel):
            self.worker.run_one()
        self.assertEqual(self.client.get("/api/v1/analysis/tasks/" + task["id"]).json()["data"]["state"], "cancelled")
        self.assertEqual(self.db.scalar(select(func.count()).select_from(LiveObservation)), 0)

    def test_expired_lease_recovery_and_attempt_cap(self):
        task = self.db.get(AnalysisTask, self.submit().json()["data"]["id"])
        task.state, task.lease_until, task.attempts = "running", utcnow() - timedelta(seconds=1), 1
        self.db.commit()
        self.worker.recover(self.db)
        self.db.refresh(task)
        self.assertEqual(task.state, "queued")
        task.state, task.attempts = "running", MAX_ATTEMPTS
        task.lease_until = utcnow() - timedelta(seconds=1)
        self.db.commit()
        self.worker.recover(self.db)
        self.db.refresh(task)
        self.assertEqual(task.state, "failed")
        self.assertEqual(self.client.post("/api/v1/analysis/tasks/" + task.id + "/retry").status_code, 409)

    def test_preview_busy_returns_retry_after(self):
        inference_slot.acquire()
        try:
            response = self.client.post("/api/v1/analysis/preview", data={"modality": "THERMAL"},
                files={"image": ("frame.png", image_bytes(), "image/png")})
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.headers["retry-after"], "1")
        finally:
            inference_slot.release()

    def test_expired_or_replaced_lease_cannot_publish_result(self):
        task = self.db.get(AnalysisTask, self.submit().json()["data"]["id"])
        task.state, task.lease_token, task.lease_until = "running", "token", utcnow() - timedelta(seconds=1)
        self.db.commit()
        self.worker.finish(self.db, task.id, "token", {"predictions": {}}, [], {})
        self.db.refresh(task)
        self.assertEqual(task.state, "running")
        self.assertIsNone(task.result)
        self.worker.finish(self.db, task.id, "old-token", {"predictions": {}}, [], {})
        self.db.refresh(task)
        self.assertIsNone(task.result)

    def test_queue_bound_and_invalid_input_do_not_persist(self):
        self.assertEqual(self.submit(metadata='{"timestamp_kind":"browser_sample"}').status_code, 422)
        for i in range(8):
            self.assertEqual(self.submit(key=f"queue-{i:04}").status_code, 202)
        self.assertEqual(self.submit(key="queue-last").status_code, 429)

    def test_viewer_cannot_submit_and_operator_cannot_cancel_peer(self):
        task = self.submit().json()["data"]
        self.user.role = "viewer"
        self.assertEqual(self.submit(key="viewer-key").status_code, 403)
        peer = User(id="peer", name="peer", email="peer@example.com", password_hash="test", role="operator")
        app.dependency_overrides[current_user] = lambda: peer
        task_url = "/api/v1/analysis/tasks/" + task["id"]
        self.assertEqual(self.client.get(task_url).status_code,404)
        self.assertEqual(self.client.get("/api/v1/analysis/tasks").json()["data"],[])
        self.assertEqual(self.client.post(task_url+"/cancel").status_code,404)
        from app.models import EnergyStation, EnergyMember
        self.db.add(peer)
        self.db.add(EnergyStation(id="st-test", name="测试"))
        self.db.flush()
        self.db.add(EnergyMember(station_id="st-test",user_id=peer.id))
        self.db.commit()
        self.assertEqual(self.client.get(task_url).status_code,200)
        self.assertEqual(self.client.post("/api/v1/analysis/tasks/" + task["id"] + "/cancel").status_code, 403)
