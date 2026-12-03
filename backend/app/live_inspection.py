import base64
import hashlib
import io
import math
from datetime import datetime, timezone
from typing import Literal, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field, ConfigDict
from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased, defer
from starlette.concurrency import run_in_threadpool

from .candidate_review import append_decision, followup_tasks, review_entries, review_snapshot
from .database import get_db
from .evidence_fusion import capture_datetime
from .mission_access import visible_mission
from .models import AnalysisTask, EvidencePair, EvidenceFrame, AuditLog, CandidateOrder, CandidateReview, LiveObservation, Mission, User, WorkOrder, WorkOrderWorkflow
from .model_runtime import predict_image, ModelRuntimeUnavailable
from .multimodel_runtime import predict_visible_defect, MultiModelRuntimeUnavailable
from .spatial import PanelRef, panel_snapshot
from .security import current_user, require_roles
from .work_order_workflow import default_details
from .vision_geometry import open_raster
from .inference_capacity import interactive_inference

router = APIRouter(prefix="/api/v1/live", tags=["视频巡检"])
MAX_IMAGE_BYTES = 2 * 1024 * 1024


def utc_iso(value):
    return value.replace(tzinfo=timezone.utc).isoformat() if value.tzinfo is None else value.astimezone(timezone.utc).isoformat()


def order_links(row):
    return [{"detectionIndex": link.detection_index, "workOrderId": link.work_order_id}
            for link in row.candidate_orders]


def archived_capture_times(db, task_ids):
    if not task_ids:
        return {}
    rows = db.execute(select(AnalysisTask.id, AnalysisTask.mission_id, EvidenceFrame.modality,
                             EvidenceFrame.metadata_json["timestamp_kind"].as_string(),
                             EvidenceFrame.metadata_json["captured_at"].as_string())
        .outerjoin(EvidencePair, EvidencePair.id == AnalysisTask.pair_id)
        .join(EvidenceFrame, or_(EvidenceFrame.id == AnalysisTask.frame_id, EvidenceFrame.id == EvidencePair.rgb_frame_id,
                                 EvidenceFrame.id == EvidencePair.thermal_frame_id))
        .where(AnalysisTask.id.in_(task_ids), EvidenceFrame.mission_id == AnalysisTask.mission_id))
    return {(task, mission, channel): (kind, at) for task, mission, channel, kind, at in rows}


def capture_time(row, kind, source_task, archived):
    instant = row.captured_at
    if not kind and source_task:
        kind, original = archived.get((source_task, row.mission_id, row.modality), ("unknown", None))
        # SQLite formerly stored local wall time without its offset. Recover UTC
        # from the immutable input metadata, even for records created years ago.
        try:
            instant = capture_datetime(original) if original else None
            if instant is not None and instant.tzinfo is None:
                instant = None
        except ValueError:
            instant = None
    elif not kind and row.source_kind in {"recording", "hls"}:
        kind = "browser_sample"
    if kind in {"device_capture", "browser_sample"} and instant is not None:
        return kind, utc_iso(instant)
    return "unknown", None


def observation_data(row, include_image=False, entries=(), summary_fields=None, *, timing=("unknown", None)):
    count, model_id = summary_fields if summary_fields is not None else (row.prediction.get("count", 0), row.prediction.get("modelId"))
    result = {"id": row.id, "missionId": row.mission_id, "sourceKind": row.source_kind,
              "sourceName": row.source_name, "modality": row.modality, "mediaTime": row.media_time,
              "capturedAt": timing[1], "timestampKind": timing[0], "createdAt": utc_iso(row.created_at),
              "count": count, "modelId": model_id,
              "candidateOrders": order_links(row), "workOrderId": row.work_order_id, "imageHash": row.image_hash}
    result.update(review_snapshot(row, entries, detail=include_image, count=count))
    if include_image:
        mime = "image/png" if row.image.startswith(b"\x89PNG") else "image/jpeg"
        result.update(prediction=row.prediction, imageData=f"data:{mime};base64," + base64.b64encode(row.image).decode("ascii"))
    return result


def normalize_frame(content):
    try:
        with open_raster(content) as image:
            if image.width * image.height > 16_000_000:
                raise HTTPException(413, "帧尺寸过大，请缩小到 4096×4096 像素以内")
            image.load()
            image = ImageOps.exif_transpose(image).convert("RGB")
            image.thumbnail((1600, 1600))
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=90)
            return output.getvalue()
    except (UnidentifiedImageError, SyntaxError, OSError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, "无法解码此帧，请使用有效的 JPEG 或 PNG") from exc


@router.get("/observations")
def list_observations(mission_id: Optional[str] = None, recapture_only: bool = False, before: Optional[str] = Query(None, max_length=36), limit: int = Query(30, ge=1, le=100),
                      db: Session = Depends(get_db), user: User = Depends(current_user)):
    query = select(LiveObservation, LiveObservation.prediction["count"].as_integer(),
                   LiveObservation.prediction["modelId"].as_string(), LiveObservation.prediction["timestampKind"].as_string(),
                   LiveObservation.prediction["analysisTaskId"].as_string()).options(
                       defer(LiveObservation.image), defer(LiveObservation.prediction))
    query = query.where(visible_mission(LiveObservation.mission_id, user))
    if mission_id:
        query = query.where(LiveObservation.mission_id == mission_id)
    if recapture_only:
        newer = aliased(CandidateReview)
        superseded = select(newer.revision).where(newer.observation_id == CandidateReview.observation_id,
            newer.detection_index == CandidateReview.detection_index,
            newer.revision > CandidateReview.revision).correlate(CandidateReview).exists()
        outstanding = select(CandidateReview.revision).where(CandidateReview.observation_id == LiveObservation.id,
            CandidateReview.decision == "recapture", ~superseded).exists()
        query = query.where(outstanding)
    if before:
        cursor = db.execute(select(LiveObservation.created_at, LiveObservation.mission_id)
                            .where(LiveObservation.id == before, visible_mission(LiveObservation.mission_id, user))).one_or_none()
        if not cursor or (mission_id and cursor.mission_id != mission_id):
            raise HTTPException(422, "记录游标与任务不匹配，请重新读取")
        query = query.where(or_(LiveObservation.created_at < cursor.created_at,
                            and_(LiveObservation.created_at == cursor.created_at, LiveObservation.id < before)))
    rows = db.execute(query.order_by(LiveObservation.created_at.desc(), LiveObservation.id.desc()).limit(limit+1)).all()
    visible = rows[:limit]
    latest = review_entries(db, [row.id for row, *_ in visible], latest_only=True)
    archived = archived_capture_times(db, {task for _, _, _, kind, task in visible if task and not kind})
    return {"data": [observation_data(row, entries=latest[row.id], summary_fields=(count or 0, model),
                                      timing=capture_time(row, kind, task, archived))
                     for row, count, model, kind, task in visible],
            "nextCursor": visible[-1][0].id if len(rows) > limit else None}


def observation_with_image(db, row):
    task = row.prediction.get("analysisTaskId")
    kind = row.prediction.get("timestampKind")
    archived = archived_capture_times(db, [task] if task and not kind else [])
    return observation_data(row, True, review_entries(db, [row.id])[row.id],
                            timing=capture_time(row, kind, task, archived))


@router.get("/observations/{observation_id}")
def observation_detail(observation_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    row = db.scalar(select(LiveObservation).where(LiveObservation.id == observation_id, visible_mission(LiveObservation.mission_id, user)))
    if not row:
        raise HTTPException(404, "冻结帧不存在")
    return {"data": {**observation_with_image(db, row),
                     "followups": followup_tasks(db, [row.id])[row.id]}}


@router.post("/observations", status_code=201)
async def save_observation(request: Request, image: UploadFile = File(...),
                           mission_id: str = Form(..., max_length=32),
                           source_kind: Literal["recording", "hls"] = Form(...),
                           source_name: str = Form(..., min_length=2, max_length=120),
                           modality: Literal["RGB", "THERMAL"] = Form(...),
                           media_time: float = Form(..., ge=0),
                           captured_at: datetime = Form(...),
                           confidence: float = Form(.4, ge=.05, le=.95),
                           db: Session = Depends(get_db), user: User = Depends(require_roles("admin", "operator"))):
    if not db.scalar(select(Mission.id).where(Mission.id == mission_id, visible_mission(Mission.id, user))):
        raise HTTPException(404, "请先选择平台内的有效任务")
    if not source_name.strip() or not math.isfinite(media_time):
        raise HTTPException(422, "来源名称或视频时间无效")
    now = datetime.now(timezone.utc)
    if captured_at.tzinfo is None or abs((captured_at.astimezone(timezone.utc) - now).total_seconds()) > 300:
        raise HTTPException(422, "采样时间须包含时区，且须在当前时间前后五分钟内")
    if image.content_type not in {"image/jpeg", "image/png"}:
        raise HTTPException(415, "仅支持 JPEG 或 PNG")
    content = await image.read(MAX_IMAGE_BYTES + 1)
    if not content or len(content) > MAX_IMAGE_BYTES:
        raise HTTPException(413, "冻结帧须为非空且小于 2 MB 的图像")
    with interactive_inference(db):
        normalized = await run_in_threadpool(normalize_frame, content)
        predictor = predict_image if modality == "THERMAL" else predict_visible_defect
        try:
            prediction = await run_in_threadpool(predictor, normalized, ".jpg", confidence, .7)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (ModelRuntimeUnavailable, MultiModelRuntimeUnavailable) as exc:
            raise HTTPException(503, str(exc)) from exc
        row = LiveObservation(id="OBS-" + uuid4().hex[:20], actor_id=user.id,
                              mission_id=mission_id, source_kind=source_kind, source_name=source_name.strip(),
                              modality=modality, media_time=media_time, captured_at=captured_at.astimezone(timezone.utc),
                              image=normalized, image_hash=hashlib.sha256(normalized).hexdigest(), prediction=prediction)
        db.add(row)
        db.add(AuditLog(actor_id=user.id, action="live.snapshot", resource_type="live_observation",
                        resource_id=row.id, detail=f"{mission_id}; {modality}; {prediction['modelId']}",
                        request_id=getattr(request.state, "request_id", None)))
        db.commit()
        return {"data": observation_data(row, True, timing=("browser_sample", utc_iso(row.captured_at)))}


class ReviewDecision(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    decision: Literal["dismissed", "recapture", "pending"]
    note: str = Field(min_length=5, max_length=2000)
    revision: int = Field(ge=0)


@router.put("/observations/{observation_id}/candidates/{index}/review")
def review_candidate(observation_id: str, index: int, payload: ReviewDecision,
                     db: Session = Depends(get_db), user: User = Depends(require_roles("admin", "operator"))):
    row = db.scalar(select(LiveObservation).options(defer(LiveObservation.image)).where(LiveObservation.id == observation_id, visible_mission(LiveObservation.mission_id,user)))
    if row is None:
        raise HTTPException(404, "留档帧不存在")
    if not 0 <= index < len(row.prediction.get("detections", [])):
        raise HTTPException(422, "请选择原图上的有效候选框")
    if (row.work_order_id and not row.candidate_orders) or db.get(CandidateOrder, (row.id, index)):
        raise HTTPException(409, "已有工单，请在工单中跟进")
    append_decision(db, row.id, index, payload.decision, payload.note, user, payload.revision)
    db.commit()
    return {"data": review_snapshot(row, review_entries(db, [row.id])[row.id], detail=True)}


class DispatchObservation(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    detection_index: int = Field(ge=0)
    review_revision: Optional[int] = Field(default=None, ge=0)
    panel: Optional[PanelRef] = None
    location: str = Field(min_length=3, max_length=120)
    review_note: str = Field(min_length=5, max_length=2000)
    owner: str = Field(min_length=2, max_length=80)
    reviewer: str = Field(min_length=2, max_length=80)
    priority: Literal["紧急", "高", "中", "低"] = "中"
    due_at: datetime


@router.post("/observations/{observation_id}/dispatch")
def dispatch_observation(request: Request, observation_id: str, payload: DispatchObservation,
                         db: Session = Depends(get_db), user: User = Depends(require_roles("admin", "operator"))):
    row = db.scalar(select(LiveObservation).where(LiveObservation.id == observation_id, visible_mission(LiveObservation.mission_id, user)))
    if not row:
        raise HTTPException(404, "冻结帧不存在")
    detections = row.prediction.get("detections", [])
    if payload.detection_index >= len(detections):
        raise HTTPException(422, "请选择原图上的有效候选框")
    for link in row.candidate_orders:
        if link.detection_index == payload.detection_index:
            return {"data": {"id": link.work_order_id, "existing": True}}
    if row.work_order_id and not row.candidate_orders:
        # Historical orders have no candidate key. Keep their original scope.
        return {"data": {"id": row.work_order_id, "existing": True}}
    if payload.owner == payload.reviewer:
        raise HTTPException(422, "执行与验收负责人不能相同")
    if payload.due_at.tzinfo is None or payload.due_at <= datetime.now(timezone.utc):
        raise HTTPException(422, "截止时间须包含时区且晚于当前时间")
    panel = panel_snapshot(db, row.mission_id, payload.panel) if payload.panel else None
    location = f"{panel['row']} 排 / {panel['position']} 位 / {panel['panelId']}" if panel else payload.location
    detection = detections[payload.detection_index]
    try:
        append_decision(db, row.id, payload.detection_index, "dispatched", payload.review_note, user, payload.review_revision)
    except HTTPException as exc:
        db.rollback()
        existing = db.get(CandidateOrder, (observation_id, payload.detection_index))
        if exc.status_code == 409 and existing:
            return {"data": {"id": existing.work_order_id, "existing": True}}
        raise
    order_id = "WO-" + datetime.now(timezone.utc).strftime("%y%m%d") + "-" + uuid4().hex[:6].upper()
    db.add(WorkOrder(id=order_id, title=f"现场复核：{location} · {detection['className']}"[:180],
                     owner=payload.owner, priority=payload.priority, status="已派发",
                     due_at=payload.due_at.astimezone(timezone.utc), anomaly_id=None))
    db.flush()
    candidate_key = (observation_id, payload.detection_index)
    db.add(CandidateOrder(observation_id=observation_id, detection_index=payload.detection_index, work_order_id=order_id))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = db.get(CandidateOrder, candidate_key)
        if existing is None:
            raise
        return {"data": {"id": existing.work_order_id, "existing": True}}
    # Older clients link to the first order at observation level.
    db.execute(update(LiveObservation).where(
        LiveObservation.id == observation_id, LiveObservation.work_order_id.is_(None)
    ).values(work_order_id=order_id))
    source_label = "上传原图" if row.source_kind == "upload" else "视频冻结帧"
    requirements = (f"{source_label} {row.id} · 候选 #{payload.detection_index + 1}；任务 {row.mission_id}；来源 {row.source_name}（{row.source_kind}）。\n"
                    f"人工定位：{location}；候选：{detection['className']}；模型分数 {detection['confidence']:.3f}。\n"
                    f"复核：{payload.review_note}\n单帧模型候选不构成故障诊断，须现场复测。无辐射测温与自动地理定位。")
    if panel:
        requirements += f"\n实测组件 {panel['panelId']} · {panel['row']} 排 {panel['position']} 位 · 底图 v{panel['surveyRevision']} · WGS84 {panel['coordinate'][:2]}"
    db.add(WorkOrderWorkflow(work_order_id=order_id, revision=1,
        details={**default_details(), "reviewer": payload.reviewer, "requirements": requirements, "fieldLocation":location,
                 **({"surveyPanel": panel} if panel else {}), "liveObservationId": row.id, "detectionIndex": payload.detection_index, "missionId": row.mission_id}))
    db.add(AuditLog(actor_id=user.id, action="live.dispatch", resource_type="work_order",
                   resource_id=order_id, detail=f"observation={row.id}; manual_location={location}; detection={payload.detection_index}",
                   request_id=getattr(request.state, "request_id", None)))
    db.commit()
    return {"data": {"id": order_id, "existing": False}}
