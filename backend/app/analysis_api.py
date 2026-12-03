import hashlib
import json
from datetime import timezone
from threading import BoundedSemaphore
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer
from starlette.concurrency import run_in_threadpool
from PIL import UnidentifiedImageError, Image

from .candidate_review import followup_tasks, review_entries, review_snapshot
from .database import get_db
from .security import current_user, require_roles
from .mission_access import visible_mission
from .models import AnalysisTask, AuditLog, CandidateFollowup, CandidateReview, EvidenceFrame, EvidencePair, LiveObservation, Mission, User, WorkOrder, WorkOrderWorkflow, new_id, utcnow
from .evidence_fusion import ASSOCIATION_VERSION, FILE_CLOCK_POLICY, FrameMetadata, Registration, time_conflict
from .field_package import build_package
from .vision_geometry import pixel_identity
from .analysis_worker import EmptyFrameError, canonical_image, inference_slot, MAX_ATTEMPTS, model_snapshots
from .model_runtime import predict_image, ModelRuntimeUnavailable
from .multimodel_runtime import predict_visible_defect, MultiModelRuntimeUnavailable
from .live_inspection import observation_with_image, order_links, utc_iso
from .analysis_admission import admission_transaction, check_capacity, GLOBAL_LIMIT, ACTOR_LIMIT
from .pair_analysis import PairOptions, registered_thermal_preview
from .registration_runtime import VERSION as REGISTRATION_VERSION
from .registration_runtime import learned_identity

router = APIRouter(prefix="/api/v1/analysis", tags=["证据分析任务"])
decode_slots = BoundedSemaphore(2)
ACTIVE = ["queued", "running", "cancel_requested"]
MAX_BYTES = 8 * 1024 * 1024


class FollowupRef(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    observationId: str = Field(min_length=1, max_length=36)
    detectionIndex: int = Field(ge=0)
    revision: int = Field(ge=1)


def validate_followup(db, ref, mission_id):
    obs = db.scalar(select(LiveObservation).options(defer(LiveObservation.image))
                    .where(LiveObservation.id == ref.observationId, LiveObservation.mission_id == mission_id))
    if not obs:
        raise HTTPException(422, "补拍来源须属于当前巡检任务")
    decision = db.scalar(select(CandidateReview).where(CandidateReview.observation_id == obs.id,
                         CandidateReview.detection_index == ref.detectionIndex)
                         .order_by(CandidateReview.revision.desc()).limit(1))
    if not decision or decision.revision != ref.revision or decision.decision != "recapture":
        raise HTTPException(409, "原候选的补拍要求已经变更，请返回核对")
    return obs


def check_followup_images(db, ref, mission_id, raw_hashes, pixel_hashes):
    obs = validate_followup(db, ref, mission_id)
    origin = obs.prediction.get("analysisTaskId")
    prior = db.get(AnalysisTask, origin) if origin else None
    if prior and prior.mission_id != mission_id:
        raise HTTPException(409, "原任务与候选所属巡检不一致")
    lineage = (prior.result or {}).get("lineage", []) if prior else []
    known_raw = {obs.image_hash, *(frame["sha256"] for frame in lineage)}
    if not raw_hashes <= known_raw:
        known_pixels = (prior.config or {}).get("pixelSha256RGB8v1", {}) if prior else {}
        if not known_pixels:
            # Previous installations have original bytes but no pixel identity.
            if not decode_slots.acquire(blocking=False):
                raise HTTPException(429, "原图核对繁忙，请稍后再试", headers={"Retry-After":"2"})
            try:
                old_images = [task_frame(db, prior, f["modality"], original=True) for f in lineage] or [obs.image]
                db.rollback()
                known_pixels = {i: pixel_identity(raw)[0] for i, raw in enumerate(old_images)}
            finally:
                decode_slots.release()
        if not pixel_hashes <= set(known_pixels.values()):
            return
    raise HTTPException(422, "所选文件与原证据相同，请选择现场补拍的新照片")


def task_data(row, detail=False):
    data = {"id": row.id, "missionId": row.mission_id, "state": row.state, "attempts": row.attempts,
            "createdAt": utc_iso(row.created_at), "startedAt": utc_iso(row.started_at) if row.started_at else None,
            "completedAt": utc_iso(row.completed_at) if row.completed_at else None,
            "observationId": row.observation_id, "error": row.error, "paired": bool(row.pair_id)}
    if detail:
        data.update(config=row.config, result=row.result, inputDigest=row.input_digest)
    return data


async def read_image(image: UploadFile, *, preview=False):
    if not decode_slots.acquire(blocking=False):
        raise HTTPException(429, "原图解码服务忙，请稍后重试", headers={"Retry-After": "1"})
    try:
        content = await image.read(MAX_BYTES + 1)
        if not content or len(content) > MAX_BYTES:
            raise HTTPException(413, "每张原图须为非空且不超过 8 MB")
        try:
            if preview:
                value, width, height = await run_in_threadpool(canonical_image, content, require_detail=True)
            else:
                value, width, height = await run_in_threadpool(pixel_identity, content)
        except EmptyFrameError as exc:
            raise HTTPException(422, "整张图像为单一颜色，请检查视频信号或重新采集清晰画面") from exc
        except (ValueError, UnidentifiedImageError, Image.DecompressionBombError, SyntaxError, OSError) as exc:
            raise HTTPException(422, "无法解码原图，请使用不超过 1600 万像素的 JPEG / PNG") from exc
        return content, value, width, height
    finally:
        decode_slots.release()


@router.post("/preview")
async def preview(image: UploadFile = File(...), modality: Literal["THERMAL", "RGB"] = Form(...),
                  confidence: float = Form(.4, ge=.05, le=.95), db: Session = Depends(get_db),
                  _: User = Depends(require_roles("admin", "operator"))):
    if db.scalar(select(AnalysisTask.id).where(AnalysisTask.state.in_(ACTIVE)).limit(1)):
        raise HTTPException(429, "正式检测优先，已跳过本次预览采样", headers={"Retry-After": "2"})
    if not inference_slot.acquire(blocking=False):
        raise HTTPException(429, "检测服务忙，已跳过本次预览采样", headers={"Retry-After": "1"})
    try:
        _, content, _, _ = await read_image(image, preview=True)
        predictor = predict_image if modality == "THERMAL" else predict_visible_defect
        try:
            result = await run_in_threadpool(predictor, content, ".png", confidence, .7, profile="preview")
        except (ValueError, ModelRuntimeUnavailable, MultiModelRuntimeUnavailable) as exc:
            raise HTTPException(503, "预览模型暂不可用，请检查权重与推理依赖") from exc
        return {"data": {**result, "provisional": True, "persisted": False}}
    finally:
        inference_slot.release()


@router.post("/tasks", status_code=202)
async def create_task(request: Request, image: UploadFile = File(...), paired_image: Optional[UploadFile] = File(None),
                      mission_id: str = Form(..., max_length=32), modality: Literal["RGB", "THERMAL"] = Form(...),
                      confidence: float = Form(.4, ge=.05, le=.95), idempotency_key: str = Form(..., min_length=8, max_length=64),
                      metadata: str = Form("{}", max_length=4096), paired_metadata: str = Form("{}", max_length=4096),
                      registration: str = Form("{}", max_length=4096), db: Session = Depends(get_db),
                      pair_options: str = Form("{}", max_length=8192), follow_up: Optional[str] = Form(None, max_length=512),
                      user: User = Depends(require_roles("admin", "operator"))):
    if not db.scalar(select(Mission.id).where(Mission.id == mission_id, visible_mission(Mission.id, user))):
        raise HTTPException(404, "请选择平台内的有效任务")
    if not idempotency_key.strip():
        raise HTTPException(422, "请求标识不能为空")
    try:
        meta = FrameMetadata.model_validate_json(metadata).model_dump(mode="json")
        pair_meta = FrameMetadata.model_validate_json(paired_metadata).model_dump(mode="json")
        mapping = Registration.model_validate_json(registration).model_dump(mode="json")
        options = PairOptions.model_validate_json(pair_options).model_dump(mode="json")
    except ValidationError as exc:
        raise HTTPException(422, "采样或配准参数无效：检查时间、矩阵及同名点；手动配准至少需要 6 对拟合点和 2 对独立检查点，坐标须为 0–1 且不能重复") from exc
    if any(value is not None for value in mapping.values()):
        if paired_image is None or any(value is None for value in mapping.values()):
            raise HTTPException(422, "外部标定需要两张原图、完整的九项矩阵、标定记录标识和红外像素误差")
    if mapping.get("homography") is not None and options["mode"] != "auto":
        raise HTTPException(422, "已提供标定矩阵时不能同时使用手动配准，请选择一种配准方式")
    if paired_image is None and options["mode"] != "auto":
        raise HTTPException(422, "同名点配准需要同时提供 RGB 与热红外照片")
    try:
        ref = FollowupRef.model_validate_json(follow_up) if follow_up is not None else None
    except ValidationError as exc:
        raise HTTPException(422, "补拍来源无效，请从待补拍候选重新进入") from exc
    primary, pixel_hash, width, height = await read_image(image)
    other = await read_image(paired_image) if paired_image else None
    image_hash = hashlib.sha256(primary).hexdigest()
    paired_hash = hashlib.sha256(other[0]).hexdigest() if other else None
    source = {"followupOf": ref.model_dump()} if ref else {}
    digest = hashlib.sha256(json.dumps({**source, "mission": mission_id, "modality": modality, "confidence": confidence,
        "metadata": meta, "pairedMetadata": pair_meta if other else None, "registration": mapping if other else None,
        "pairOptions": options if other else None,
        "image": image_hash, "pairedImage": paired_hash}, sort_keys=True).encode()).hexdigest()
    pixels = {modality: pixel_hash}
    if other:
        pixels["THERMAL" if modality == "RGB" else "RGB"] = other[1]
    if other and pixel_hash == other[1]:
        raise HTTPException(422, "配对图像不能是同一张文件；请提供实际对应的 RGB 与热红外图")
    actor_id = user.id
    scope = actor_id + ":" + idempotency_key

    def existing():
        row = db.scalar(select(AnalysisTask).where(AnalysisTask.idempotency_scope == scope))
        if row:
            if row.input_digest != digest:
                raise HTTPException(409, "同一请求标识已用于不同证据，请重新发起提交")
            return {"data": task_data(row), "existing": True}
        return None

    def enqueue():
        previous = existing()
        if previous:
            return previous
        check_capacity(db, actor_id)
        if ref:
            check_followup_images(db, ref, mission_id, {image_hash, paired_hash} if other else {image_hash}, set(pixels.values()))
        # Hashing model files can block on cold or network-backed storage.
        # Release the read transaction before I/O; recheck under the write lock.
        db.rollback()
        try:
            snapshots = model_snapshots(["RGB", "THERMAL"] if other else [modality])
            learned = learned_identity() if other and options["mode"] == "auto" and mapping.get("homography") is None else None
        except (ModelRuntimeUnavailable, MultiModelRuntimeUnavailable) as exc:
            raise HTTPException(503, "提交前模型校验未通过，请检查已部署权重与模型卡") from exc
        with admission_transaction(db):
            if not db.scalar(select(Mission.id).where(Mission.id == mission_id, visible_mission(Mission.id, user))):
                raise HTTPException(404, "请选择有权访问的巡检任务")
            previous = existing()
            if previous:
                return previous
            check_capacity(db, actor_id)
            if ref:
                validate_followup(db, ref, mission_id)
            frame = EvidenceFrame(id=new_id(), mission_id=mission_id, modality=modality, image=primary,
                sha256=image_hash, width=width, height=height, metadata_json=meta)
            db.add(frame)
            pair = None
            if other:
                second = EvidenceFrame(id=new_id(), mission_id=mission_id, modality="RGB" if modality == "THERMAL" else "THERMAL",
                    image=other[0], sha256=paired_hash, width=other[2], height=other[3], metadata_json=pair_meta)
                db.add(second)
                db.flush()
                pair = EvidencePair(id=new_id(), rgb_frame_id=frame.id if modality == "RGB" else second.id,
                    thermal_frame_id=frame.id if modality == "THERMAL" else second.id, registration=mapping)
                db.add(pair)
            db.flush()
            row = AnalysisTask(id=new_id(), actor_id=actor_id, mission_id=mission_id, frame_id=frame.id,
                pair_id=pair.id if pair else None, idempotency_scope=scope, input_digest=digest,
                config={**source, "pixelSha256RGB8v1": pixels, "schemaVersion": "analysis-config-2.0", "profile": "precision", "confidence": confidence,
                        "iou": .7, "resolutionPolicy": "model_native_validated", "modelSnapshots": snapshots,
                        "pairOptions": options if other and mapping.get("homography") is None else None,
                        "associationPolicyVersion": ASSOCIATION_VERSION if other else None,
                        "fileClockPolicy":FILE_CLOCK_POLICY if other else None,
                        "registrationPolicyVersion": REGISTRATION_VERSION if other and mapping.get("homography") is None else None,
                        "learnedModelSnapshot": learned})
            db.add(row)
            if ref:
                db.flush()
                db.add(CandidateFollowup(task_id=row.id, observation_id=ref.observationId,
                                         detection_index=ref.detectionIndex, revision=ref.revision))
            db.add(AuditLog(actor_id=actor_id, action="analysis.enqueue", resource_type="analysis_task", resource_id=row.id,
                detail="原图证据；已验证的模型原生配置", request_id=getattr(request.state, "request_id", None)))
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                previous = existing()
                if previous:
                    return previous
                raise
            return {"data": task_data(row)}
    return await run_in_threadpool(enqueue)


@router.get("/tasks")
def list_tasks(mission_id: Optional[str] = None, limit: int = Query(50, ge=1, le=100),
               db: Session = Depends(get_db), user: User = Depends(current_user)):
    query = select(AnalysisTask).where(visible_mission(AnalysisTask.mission_id, user)).options(defer(AnalysisTask.result))
    if mission_id:
        query = query.where(AnalysisTask.mission_id == mission_id)
    rows = db.scalars(query.order_by(AnalysisTask.created_at.desc(), AnalysisTask.id.desc()).limit(limit)).all()
    return {"data": [task_data(row) for row in rows]}


@router.get("/queue")
def queue_health(db: Session = Depends(get_db), user: User = Depends(current_user)):
    now = utcnow()
    allowed = visible_mission(AnalysisTask.mission_id, user)
    counts = dict(db.execute(select(AnalysisTask.state, func.count()).where(allowed).group_by(AnalysisTask.state)).all())
    oldest = db.scalar(select(func.min(AnalysisTask.created_at)).where(allowed, AnalysisTask.state == "queued"))
    waiting = max(0., (now - oldest.replace(tzinfo=timezone.utc)).total_seconds()) if oldest else 0.
    expired = db.scalar(select(func.count()).select_from(AnalysisTask).where(
        allowed, AnalysisTask.state.in_(["running", "cancel_requested"]),
        (AnalysisTask.lease_until.is_(None)) | (AnalysisTask.lease_until < now)))
    return {"data": {"checkedAt": utc_iso(now), "states": counts,
        "active": sum(counts.get(state, 0) for state in ACTIVE), "oldestQueuedSeconds": round(waiting, 2),
        "expiredLeases": expired, "capacity": {"global": GLOBAL_LIMIT, "perActor": ACTOR_LIMIT},
        "admissionScope": "database_transaction", "inferenceScope": "single_process",
        "overdue": waiting > 120 or bool(expired)}}


def find_task(db, task_id, user):
    row = db.scalar(select(AnalysisTask).where(AnalysisTask.id == task_id, visible_mission(AnalysisTask.mission_id,user)))
    if row is None:
        raise HTTPException(404, "分析任务不存在")
    return row


def task_frame(db, row, modality, *, original=False):
    if row.pair_id:
        pair = db.get(EvidencePair, row.pair_id)
        if pair is None or row.frame_id not in (pair.rgb_frame_id, pair.thermal_frame_id):
            raise HTTPException(409, "配对证据记录无效")
        frame_id = pair.rgb_frame_id if modality == "RGB" else pair.thermal_frame_id
    else:
        frame_id = row.frame_id
    frame = db.get(EvidenceFrame, frame_id)
    if frame is None or frame.modality != modality or frame.mission_id != row.mission_id:
        raise HTTPException(404, "此任务没有该通道的原图")
    if hashlib.sha256(frame.image).hexdigest() != frame.sha256:
        raise HTTPException(409, "原图完整性校验失败，不能展示对应结果")
    lineage = (row.result or {}).get("lineage", [])
    channel_frames = [item for item in lineage if item.get("modality") == modality]
    if lineage and (len(channel_frames) != 1 or channel_frames[0].get("frameId") != frame.id):
        raise HTTPException(409, "原图与本任务的通道记录不一致，请核对证据")
    saved = channel_frames[0] if channel_frames else None
    if saved and saved["sha256"] != frame.sha256:
        raise HTTPException(409, "原图已改变，不能复用此前检测或配准结果")
    if original:
        return frame.image
    try:
        content, width, height = canonical_image(frame.image)
    except (ValueError, UnidentifiedImageError, Image.DecompressionBombError, SyntaxError, OSError) as exc:
        raise HTTPException(409, "留档原图无法解码，请重新提交完整原图") from exc
    if (width, height) != (frame.width, frame.height):
        raise HTTPException(409, "原图尺寸与检测记录不一致")
    return content


@router.get("/tasks/{task_id}/frames/{modality}")
def evidence_image(task_id: str, modality: Literal["RGB", "THERMAL"], original: bool = False, db: Session = Depends(get_db),
                   user: User = Depends(current_user)):
    headers = {"Cache-Control": "private, no-store"}
    if original:
        # Archived bytes need an integrity check, but no raster decode slot.
        content = task_frame(db, find_task(db, task_id, user), modality, original=True)
        mime = "image/jpeg" if content.startswith(b"\xff\xd8\xff") else "image/png"
        return Response(content, media_type=mime, headers=headers)
    if not decode_slots.acquire(blocking=False):
        raise HTTPException(429, "原图读取忙，请稍后重试", headers={"Retry-After": "1"})
    try:
        content = task_frame(db, find_task(db, task_id, user), modality)
        return Response(content, media_type="image/png", headers=headers)
    finally:
        decode_slots.release()


@router.get("/tasks/{task_id}/fusion-image")
def fusion_image(task_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    row = find_task(db, task_id, user)
    registration = (row.result or {}).get("registration") or {}
    if row.state != "succeeded" or not row.pair_id or registration.get("state") != "accepted":
        raise HTTPException(409, "配准尚未通过，不能生成融合图；两通道原图仍可独立查看")
    fusion = row.result.get("fusion") or {}
    if fusion.get("state") != "associated" or time_conflict(fusion):
        raise HTTPException(409, "两路证据尚未通过关联校验，请分别查看原图和对应的复核提示")
    if not decode_slots.acquire(blocking=False):
        raise HTTPException(429, "融合预览忙，请稍后重试", headers={"Retry-After": "1"})
    try:
        content = registered_thermal_preview(task_frame(db, row, "RGB"), task_frame(db, row, "THERMAL"), registration["homography"], support_polygons=registration.get("supportPolygons"))
        return Response(content, media_type="image/png", headers={"Cache-Control": "private, no-store"})
    finally:
        decode_slots.release()


def task_reviews(db, row):
    ids = [item["id"] for item in (row.result or {}).get("reviewObservations", [])]
    if row.observation_id and row.observation_id not in ids:
        ids.append(row.observation_id)
    if not ids:
        return []
    observations = db.execute(select(LiveObservation, LiveObservation.prediction["count"].as_integer(),
                                     LiveObservation.prediction["analysisTaskId"].as_string()).options(
        defer(LiveObservation.image), defer(LiveObservation.prediction)).where(
        LiveObservation.id.in_(ids), LiveObservation.mission_id == row.mission_id))
    by_id = {o.id: (o, count or 0) for o, count, source in observations if source == row.id or o.id == row.observation_id}
    histories = review_entries(db, list(by_id))
    followups = followup_tasks(db, list(by_id))
    return [{"observationId": o.id, "modality": o.modality, "workOrderId": o.work_order_id,
             "candidateOrders": order_links(o), "followups": followups[o.id],
             **review_snapshot(o, histories[o.id], detail=True, count=count)}
            for o, count in (by_id[i] for i in ids if i in by_id)]


@router.get("/tasks/{task_id}")
def detail(task_id: str, include_pair_snapshot: bool = True, db: Session = Depends(get_db), user: User = Depends(current_user)):
    row = find_task(db, task_id, user)
    data = task_data(row, True)
    data["reviews"] = task_reviews(db, row)
    if row.observation_id and (not row.pair_id or include_pair_snapshot):
        observation = db.get(LiveObservation, row.observation_id)
        data["observation"] = observation_with_image(db, observation)
    return {"data": data}


def export_data(db, task_id, user):
    # Start a fresh read snapshot after authentication. Order links, decisions
    # and workflow details must describe the same committed instant.
    db.rollback()
    if db.get_bind().dialect.name == "sqlite":
        db.connection().exec_driver_sql("BEGIN")
    elif db.get_bind().dialect.name == "postgresql":
        db.connection(execution_options={"isolation_level":"REPEATABLE READ"})
    row = find_task(db, task_id, user)
    if row.state != "succeeded":
        raise HTTPException(409, "仅可导出已完成的分析结果")
    data = task_data(row, True)
    data["exportedAt"] = utc_iso(utcnow())
    data["reviews"] = task_reviews(db, row)
    if row.observation_id:
        data["review"] = next((item for item in data["reviews"] if item["observationId"] == row.observation_id), None)
    order_ids = {link["workOrderId"] for r in data["reviews"] for link in r["candidateOrders"]}
    order_ids.update(r["workOrderId"] for r in data["reviews"] if r.get("workOrderId"))
    data["workOrders"] = []
    if order_ids:
        orders = db.execute(select(WorkOrder, WorkOrderWorkflow.details)
                            .outerjoin(WorkOrderWorkflow, WorkOrderWorkflow.work_order_id == WorkOrder.id)
                            .where(WorkOrder.id.in_(order_ids)).order_by(WorkOrder.id))
        for order, details in orders:
            details = details or {}
            data["workOrders"].append({"id":order.id, "title":order.title, "owner":order.owner,
                "status":order.status, "priority":order.priority, "dueAt":utc_iso(order.due_at) if order.due_at else None,
                "reviewer":details.get("reviewer"), "requirements":details.get("requirements"),
                "fieldLocation":details.get("fieldLocation"), "surveyPanel":details.get("surveyPanel")})
    return row, data


@router.get("/tasks/{task_id}/export")
def export(task_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    _, data = export_data(db, task_id, user)
    db.rollback()
    return JSONResponse(data, headers={"Content-Disposition": f'attachment; filename="analysis-{task_id}.json"',
                                       "Cache-Control":"private, no-store"})


@router.get("/tasks/{task_id}/field-package")
def field_package(task_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    if not decode_slots.acquire(blocking=False):
        raise HTTPException(429, "证据导出繁忙，请稍后重试", headers={"Retry-After":"2"})
    try:
        row, data = export_data(db, task_id, user)
        frames = data["result"].get("lineage", [])
        channels = [frame.get("modality") for frame in frames]
        if (not channels or any(c not in {"RGB", "THERMAL"} for c in channels) or len(set(channels)) != len(channels)
                or (set(channels) != {"RGB", "THERMAL"} if row.pair_id else len(channels) != 1)):
            raise HTTPException(409, "缺少完整的原图通道追溯记录，可查看已保存的分析 JSON")
        raw = {c: task_frame(db, row, c, original=True) for c in channels}
        db.rollback()
        try:
            bundle = build_package(data, raw)
        except (ValueError, OSError, Image.DecompressionBombError, SyntaxError) as exc:
            raise HTTPException(409, "归档图像或坐标校验未通过，无法生成现场证据包") from exc
        return Response(bundle, media_type="application/zip", headers={
            "Content-Disposition":f'attachment; filename="inspection-{task_id}.zip"', "Cache-Control":"private, no-store"})
    finally:
        decode_slots.release()


@router.post("/tasks/{task_id}/{action}")
def transition(task_id: str, action: Literal["cancel", "retry"], db: Session = Depends(get_db),
               user: User = Depends(require_roles("admin", "operator"))):
    row = find_task(db, task_id, user)
    if user.role != "admin" and row.actor_id != user.id:
        raise HTTPException(403, "只能管理本人提交的分析任务")
    if action == "cancel":
        if row.state not in ACTIVE:
            if row.state == "cancelled":
                return {"data": task_data(row)}
            raise HTTPException(409, "此任务已结束，无法取消")
        target = "cancelled" if row.state == "queued" else "cancel_requested"
        values = {"state": target}
        if target == "cancelled":
            values["completed_at"] = utcnow()
    else:
        if row.state != "failed" or row.attempts >= MAX_ATTEMPTS:
            raise HTTPException(409, "仅失败且未达到三次执行上限的任务可重试")
        target = "queued"
        values = {"state": target, "error": None, "result": None, "completed_at": None}
    with admission_transaction(db):
        if action == "retry":
            check_capacity(db, row.actor_id)
        expected_state = row.state
        row = find_task(db, task_id, user)
        db.refresh(row)
        if row.state != expected_state:
            raise HTTPException(409, "任务状态已改变，请刷新")
        changed = db.execute(update(AnalysisTask).where(AnalysisTask.id == task_id, AnalysisTask.state == row.state).values(**values))
        if changed.rowcount != 1:
            db.rollback()
            raise HTTPException(409, "任务状态已改变，请刷新")
        db.add(AuditLog(actor_id=user.id, action="analysis." + action, resource_type="analysis_task", resource_id=task_id))
        db.commit()
    db.refresh(row)
    return {"data": task_data(row)}
