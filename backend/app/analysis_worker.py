import hashlib
import io
import logging
import math
from datetime import timedelta, timezone
from threading import Event, Thread
from time import perf_counter
from uuid import uuid4

from sqlalchemy import or_, select, update

from .database import SessionLocal
from .models import AnalysisTask, AuditLog, EvidenceFrame, EvidencePair, LiveObservation, utcnow
from .model_runtime import predict_image, model_identity, ModelRuntimeUnavailable
from .multimodel_runtime import predict_visible_defect, visible_model_identity, MultiModelRuntimeUnavailable
from .vision_geometry import file_capture_time, oriented_rgb
from .evidence_fusion import ASSOCIATION_VERSION, FILE_CLOCK_POLICY, associate_evidence, measured_shift_scale, capture_datetime, FrameMetadata
from .inference_capacity import inference_slot
from .registration_runtime import register_pair, VERSION as REGISTRATION_VERSION
from .registration_runtime import learned_identity
from .pair_analysis import PairOptions, spatial_regions, pair_summary

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
LEASE_SECONDS = 120


class EmptyFrameError(ValueError):
    pass


def canonical_image(content: bytes, *, require_detail=False) -> tuple[bytes, int, int]:
    with oriented_rgb(content) as image:
        if require_detail and all(lo == hi for lo, hi in image.getextrema()):
            raise EmptyFrameError("FRAME_HAS_NO_SPATIAL_DETAIL")
        output = io.BytesIO()
        image.save(output, format="PNG")
        return output.getvalue(), image.width, image.height


class AnalysisExecutionError(ValueError):
    pass


def model_snapshots(modalities):
    return {modality: model_identity() if modality == "THERMAL" else visible_model_identity()
            for modality in modalities}


def predict_frame(frame, config):
    started = perf_counter()
    if hashlib.sha256(frame.image).hexdigest() != frame.sha256:
        raise AnalysisExecutionError("INPUT_HASH_MISMATCH")
    try:
        content, width, height = canonical_image(frame.image, require_detail=True)
    except EmptyFrameError as exc:
        raise AnalysisExecutionError("FRAME_HAS_NO_SPATIAL_DETAIL") from exc
    decoded = perf_counter()
    if (width, height) != (frame.width, frame.height):
        raise AnalysisExecutionError("INPUT_DIMENSION_MISMATCH")
    FrameMetadata.model_validate(frame.metadata_json)
    expected = config.get("modelSnapshots", {}).get(frame.modality)
    identity = model_snapshots([frame.modality])[frame.modality]
    if config.get("schemaVersion") == "analysis-config-2.0" and expected != identity:
        raise AnalysisExecutionError("MODEL_SNAPSHOT_MISMATCH")
    verified = perf_counter()
    predictor = predict_image if frame.modality == "THERMAL" else predict_visible_defect
    prediction = predictor(content, ".png", config["confidence"], config["iou"], profile="precision")
    if (prediction.get("image") != {"width": width, "height": height} or
            prediction.get("count") != len(prediction.get("detections", [])) or
            any(prediction.get(key) != identity[key] for key in ("modelId", "weightsSha256", "modelCardSha256"))):
        raise AnalysisExecutionError("MODEL_RESULT_INVALID")
    prediction["runtimeTiming"] = {"integrityAndDecodeMs": round((decoded - started) * 1000, 2),
        "artifactValidationMs": round((verified - decoded) * 1000, 2),
        "modelCallMs": round((perf_counter() - verified) * 1000, 2),
        "includesNetworkTransfer": False}
    return content, prediction


class AnalysisWorker:
    """Single CPU worker. Database leases fence late results across processes."""
    def __init__(self, session_factory=SessionLocal):
        self.sessions = session_factory
        self.stop = Event()
        self.thread = None

    def start(self):
        self.thread = Thread(target=self.run, name="analysis-worker", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=5)

    def run(self):
        while not self.stop.is_set():
            try:
                if not self.run_one():
                    self.stop.wait(.5)
            except Exception:
                logger.exception("Analysis scheduler failed")
                self.stop.wait(2)

    def recover(self, db):
        now = utcnow()
        expired = or_(AnalysisTask.lease_until < now, AnalysisTask.lease_until.is_(None))
        if db.scalar(select(AnalysisTask.id).where(AnalysisTask.state.in_(["running", "cancel_requested"]), expired).limit(1)) is None:
            return
        db.execute(update(AnalysisTask).where(AnalysisTask.state == "cancel_requested", expired).values(
            state="cancelled", completed_at=now, lease_token=None, lease_until=None))
        db.execute(update(AnalysisTask).where(AnalysisTask.state == "running", expired,
                    AnalysisTask.attempts < MAX_ATTEMPTS).values(state="queued", lease_token=None, lease_until=None))
        db.execute(update(AnalysisTask).where(AnalysisTask.state == "running", expired,
                    AnalysisTask.attempts >= MAX_ATTEMPTS).values(state="failed", error="WORKER_RESTART_LIMIT",
                        completed_at=now, lease_token=None, lease_until=None))
        db.commit()

    def heartbeat(self, task_id, token, done):
        while not done.wait(20):
            try:
                if not self.renew_lease(task_id, token):
                    return
            except Exception:
                logger.exception("Analysis lease renewal failed: %s", task_id)

    def renew_lease(self, task_id, token):
        now = utcnow()
        with self.sessions() as db:
            changed = db.execute(update(AnalysisTask).where(AnalysisTask.id == task_id,
                AnalysisTask.lease_token == token, AnalysisTask.lease_until > now,
                AnalysisTask.state.in_(["running", "cancel_requested"])).values(
                lease_until=now + timedelta(seconds=LEASE_SECONDS)))
            db.commit()
            return changed.rowcount == 1

    def run_one(self):
        if not inference_slot.acquire(blocking=False):
            return False
        done = Event()
        pulse = None
        task_id = token = None
        try:
            with self.sessions() as db:
                self.recover(db)
                task = db.scalar(select(AnalysisTask).where(AnalysisTask.state == "queued")
                                 .order_by(AnalysisTask.created_at, AnalysisTask.id).limit(1))
                if task is None:
                    return False
                token = str(uuid4())
                now = utcnow()
                claimed = db.execute(update(AnalysisTask).where(AnalysisTask.id == task.id,
                    AnalysisTask.state == "queued").values(state="running", lease_token=token,
                    lease_until=now + timedelta(seconds=LEASE_SECONDS), started_at=now,
                    attempts=AnalysisTask.attempts + 1, error=None))
                db.commit()
                if claimed.rowcount != 1:
                    return False
                db.refresh(task)
                task_id = task.id
                pulse = Thread(target=self.heartbeat, args=(task.id, token, done), daemon=True)
                pulse.start()
                started = perf_counter()
                predictions, images, failures = {}, {}, {}
                config = task.config
                if (config.get("profile") != "precision" or
                        any(not isinstance(config.get(key), (int, float)) or
                            not math.isfinite(config[key]) or not 0 < config[key] < 1
                            for key in ("confidence", "iou"))):
                    raise AnalysisExecutionError("INVALID_TASK_CONFIG")
                primary = db.get(EvidenceFrame, task.frame_id)
                pair = db.get(EvidencePair, task.pair_id) if task.pair_id else None
                if primary is None or (task.pair_id and pair is None):
                    raise AnalysisExecutionError("EVIDENCE_MISSING")
                frames = [primary]
                if pair:
                    frames = [db.get(EvidenceFrame, pair.thermal_frame_id), db.get(EvidenceFrame, pair.rgb_frame_id)]
                if (any(f is None or f.mission_id != task.mission_id for f in frames) or
                        primary.modality not in {"THERMAL", "RGB"} or
                        (pair and primary.id not in {pair.rgb_frame_id, pair.thermal_frame_id}) or
                        (pair and [f.modality for f in frames] != ["THERMAL", "RGB"])):
                    raise AnalysisExecutionError("EVIDENCE_RELATION_INVALID")
                for frame in frames:
                    db.expire(task)
                    if task.state != "running" or task.lease_token != token:
                        break
                    try:
                        images[frame.modality], predictions[frame.modality] = predict_frame(frame, config)
                    except AnalysisExecutionError as exc:
                        failures[frame.modality] = str(exc)
                    except (ModelRuntimeUnavailable, MultiModelRuntimeUnavailable):
                        logger.exception("Modality model unavailable: %s", frame.modality)
                        failures[frame.modality] = "MODEL_UNAVAILABLE"
                    except ValueError:
                        failures[frame.modality] = "INPUT_OR_MODEL_INVALID"
                    except Exception:
                        logger.exception("Modality inference failed: %s", frame.modality)
                        failures[frame.modality] = "MODEL_EXECUTION_FAILED"
                file_times = {f.modality:file_capture_time(f.image) for f in frames}
                association_started = perf_counter()
                fusion = {"state": "single_modality", "reasons": ["PAIR_NOT_PROVIDED"], "matches": []}
                registration_result = None
                if pair and len(predictions) == 2:
                    try:
                        association_version = config.get("associationPolicyVersion", ASSOCIATION_VERSION)
                        if association_version not in ("spatial-association-3.1", ASSOCIATION_VERSION):
                            raise AnalysisExecutionError("ASSOCIATION_POLICY_CHANGED")
                        clock_policy = config.get("fileClockPolicy")
                        if clock_policy not in (None, FILE_CLOCK_POLICY):
                            raise AnalysisExecutionError("ASSOCIATION_POLICY_CHANGED")
                        mapping = pair.registration
                        options = config.get("pairOptions")
                        if options is not None:
                            options = PairOptions.model_validate(options).model_dump(mode="json")
                            policy_version = config.get("registrationPolicyVersion")
                            if policy_version is not None and policy_version != REGISTRATION_VERSION:
                                raise AnalysisExecutionError("REGISTRATION_POLICY_CHANGED")
                            learned_snapshot = config.get("learnedModelSnapshot")
                            if learned_snapshot is not None and learned_snapshot != learned_identity():
                                raise AnalysisExecutionError("REGISTRATION_MODEL_CHANGED")
                            # A queued job cannot silently gain a newly installed
                            # matching model. The result pins the exact provider.
                            registration_result = register_pair(images["RGB"], images["THERMAL"], options,
                                learned_enabled=learned_snapshot is not None)
                            registration_result["inputHashes"] = {f.modality: f.sha256 for f in frames}
                        if registration_result is None or registration_result["state"] == "accepted":
                            if registration_result:
                                mapping = {"homography": registration_result["homography"],
                                    "rmse_px": registration_result["rmsePx"], "reference": registration_result["version"]}
                            fusion = associate_evidence(predictions["RGB"], predictions["THERMAL"],
                                frames[1].metadata_json, frames[0].metadata_json, mapping,
                                association_version=association_version, spatial_only=registration_result is not None, file_times=file_times if clock_policy else None,
                                shift_scale_px=measured_shift_scale(registration_result) if registration_result else None,
                                support_polygons=registration_result.get("supportPolygons") if registration_result else None)
                        else:
                            fusion = {"state": "held", "reasons": registration_result["reasons"], "matches": [],
                                "registrationRmsePx": registration_result.get("rmsePx"), "captureSkewMs": None,
                                "unmatchedRgb": list(range(predictions["RGB"]["count"])),
                                "unmatchedThermal": list(range(predictions["THERMAL"]["count"])),
                                "reviewRequired": True, "boundary": "空间配准未通过，两通道结果独立保留。"}
                        fusion["regions"] = spatial_regions(predictions["RGB"], predictions["THERMAL"], fusion, registration_result)
                    except AnalysisExecutionError as exc:
                        fusion = {"state": "held", "reasons": [str(exc)], "matches": []}
                    except Exception:
                        logger.exception("Evidence association failed: %s", task.id)
                        fusion = {"state": "held", "reasons": ["ASSOCIATION_UNAVAILABLE"], "matches": []}
                elif pair:
                    fusion = {"state": "degraded", "reasons": ["MODALITY_UNAVAILABLE"], "matches": []}
                result = {"schemaVersion": "analysis-result-2.1", "profile": "precision", "reviewRequired": True,
                    "predictions": predictions, "fusion": fusion, "failures": failures,
                    "registration": registration_result,
                    "pairSummary": pair_summary(predictions, fusion, registration_result) if pair else None,
                    "modelSnapshots": config.get("modelSnapshots", {}),
                    "provenancePinned": config.get("schemaVersion") == "analysis-config-2.0",
                    "outcome": "partial" if predictions and failures else "candidates" if any(p["count"] for p in predictions.values()) else "no_candidates" if predictions else "failed",
                    "lineage": [{"frameId": f.id, "modality": f.modality, "sha256": f.sha256,
                                 "width": f.width, "height": f.height, "coordinateFrame": "exif_transposed_rgb",
                                 "canonicalSha256": hashlib.sha256(images[f.modality]).hexdigest() if f.modality in images else None,
                                 "fileCaptureTime": file_times[f.modality], "metadata": f.metadata_json} for f in frames],
                    "timing": {"queueWaitMs": round((now - task.created_at.replace(tzinfo=timezone.utc)).total_seconds() * 1000, 2) if task.attempts == 1 else None,
                               "submissionToAttemptStartMs": round((now - task.created_at.replace(tzinfo=timezone.utc)).total_seconds() * 1000, 2),
                               "processingMs": round((perf_counter() - started) * 1000, 2),
                               "associationMs": round((perf_counter() - association_started) * 1000, 2),
                               "measurementBoundary": "Worker processing excludes publication commit and network transfer."},
                    "boundary": "正式检测使用已验证的模型原生分辨率；空间关联不是故障确认，须人工复核，不自动派单。"}
                self.finish(db, task.id, token, result, frames, images)
                return True
        except Exception as exc:
            if task_id is None:
                raise
            logger.exception("Analysis execution failed: %s", task_id)
            failure = str(exc) if isinstance(exc, AnalysisExecutionError) else "EXECUTION_FAILED"
            result = {"schemaVersion": "analysis-result-2.0", "profile": "precision", "reviewRequired": True,
                "predictions": {}, "failures": {"task": failure}, "lineage": [], "outcome": "failed",
                "fusion": {"state": "held", "reasons": [failure], "matches": []},
                "timing": {"queueWaitMs": None, "processingMs": 0},
                "boundary": "执行未完成，不发布候选、不生成工单；请核查失败原因。"}
            with self.sessions() as db:
                self.finish(db, task_id, token, result, [], {})
            return True
        finally:
            done.set()
            if pulse:
                pulse.join(timeout=2)
            inference_slot.release()

    def finish(self, db, task_id, token, result, frames, images):
        # Compare-and-set first: cancellation or an expired lease cannot publish a late result.
        task = db.get(AnalysisTask, task_id)
        db.refresh(task)
        if task.lease_token != token:
            return
        if task.state == "cancel_requested":
            db.execute(update(AnalysisTask).where(AnalysisTask.id == task_id, AnalysisTask.lease_token == token,
                AnalysisTask.state == "cancel_requested").values(state="cancelled", completed_at=utcnow(),
                lease_token=None, lease_until=None))
            db.commit()
            return
        prediction = result["predictions"]
        state = "succeeded" if prediction else "failed"
        changed = db.execute(update(AnalysisTask).where(AnalysisTask.id == task_id,
            AnalysisTask.lease_token == token, AnalysisTask.lease_until > utcnow(), AnalysisTask.state == "running").values(
            state=state, result=result, error=None if prediction else "ALL_MODALITIES_UNAVAILABLE",
            completed_at=utcnow(), lease_token=None, lease_until=None).execution_options(synchronize_session=False))
        if changed.rowcount != 1:
            db.rollback()
            return
        if prediction:
            observations = []
            for modality in prediction:
                frame = next(f for f in frames if f.modality == modality)
                metadata = frame.metadata_json
                captured = metadata.get("captured_at")
                observation = LiveObservation(id="OBS-" + uuid4().hex[:20], actor_id=task.actor_id,
                    mission_id=task.mission_id, source_kind=metadata["source_kind"], source_name=metadata["source_name"],
                    modality=modality, media_time=metadata["media_time"],
                    captured_at=capture_datetime(captured).astimezone(timezone.utc) if captured else task.created_at,
                    image=images[modality], image_hash=hashlib.sha256(images[modality]).hexdigest(),
                    prediction={**prediction[modality], "analysisTaskId": task_id, "timestampKind": metadata.get("timestamp_kind","unknown"), "fusion": result["fusion"]})
                db.add(observation)
                observations.append(observation)
            db.flush()
            # Each modality remains independently reviewable; an empty thermal
            # result must not hide real RGB candidates from the work-order flow.
            primary = max(observations, key=lambda o: (bool(prediction[o.modality]["count"]), o.modality == "THERMAL"))
            result = {**result, "reviewObservations": [{"id": o.id, "modality": o.modality,
                "count": prediction[o.modality]["count"]} for o in observations]}
            db.execute(update(AnalysisTask).where(AnalysisTask.id == task_id).values(observation_id=primary.id, result=result))
        db.add(AuditLog(actor_id=task.actor_id, action="analysis." + state, resource_type="analysis_task",
                        resource_id=task_id, detail="版本化结果；需人工复核"))
        db.commit()
