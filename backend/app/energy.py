"""Station-scoped metering, intervention decisions and verification."""
import hashlib
import json
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from heapq import nsmallest
from uuid import uuid4
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .database import get_db
from .energy_analysis import compute, parse_csv, verify_window, trial_recovery, VERSION
from .models import (Anomaly, AuditLog, EnergyCase, EnergyIntervalClaim, EnergyMember, EnergyMeter,
                     EnergyReading, EnergyStation, Mission, SiteSurvey, User, WorkOrder, WorkOrderWorkflow)
from .security import current_user, require_roles
from .work_order_workflow import default_details

router = APIRouter(prefix="/api/v1/energy", tags=["station-energy"])
writer = require_roles("admin", "operator")


class Input(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid", allow_inf_nan=False)


class ImportData(Input):
    site: str = Field(min_length=1, max_length=120)
    asset: str = Field(min_length=1, max_length=120)
    reference_asset: str = Field(min_length=1, max_length=120)
    target: str = Field(min_length=1, max_length=80)
    reference: str = Field(min_length=1, max_length=80)
    csv: Annotated[str, StringConstraints(strip_whitespace=False)] = Field(min_length=1, max_length=600000)
    price: Optional[float] = Field(None, ge=0, le=100)
    cost: Optional[float] = Field(None, ge=0, le=10000000)
    share: Optional[float] = Field(None, ge=0, le=1)


class Grant(Input):
    site: str = Field(min_length=1, max_length=120)
    email: str = Field(min_length=3, max_length=160)
    enabled: bool = True


class Review(Input):
    revision: int = Field(ge=1)
    action: Literal["estimate", "defer", "resume"]
    reason: str = Field(min_length=4, max_length=500)
    price: Optional[float] = Field(None, ge=0, le=100)
    cost: Optional[float] = Field(None, ge=0, le=10000000)
    share: Optional[float] = Field(None, ge=0, le=1)
    share_source: Literal["manual", "pilot"] = "manual"


Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=32)]


class Coverage(Input):
    array: Code
    modules: list[Code] = Field(max_length=300)
    whole: bool


class MeterScope(Input):
    revision: int = Field(ge=1)
    level: Literal["方阵", "逆变器", "组串", "组件"]
    coverage: list[Coverage] = Field(min_length=1, max_length=32)
    basis: str = Field(min_length=4, max_length=300)


class CleaningPilot(Input):
    revision: int = Field(ge=1)
    target: str = Field(min_length=1, max_length=80)
    reference: str = Field(min_length=1, max_length=80)
    location: str = Field(min_length=1, max_length=120)
    basis: str = Field(min_length=4, max_length=500)
    csv: Annotated[str, StringConstraints(strip_whitespace=False)] = Field(min_length=1, max_length=600000)


class Dispatch(Input):
    evidence_id: Optional[str] = Field(None, max_length=36)
    revision: int = Field(ge=1)
    reason: str = Field(min_length=4, max_length=500)
    owner: str = Field(min_length=1, max_length=80)
    kind: str = Field(pattern="^(inspection|cleaning)$")


class Followup(Input):
    csv: Annotated[str, StringConstraints(strip_whitespace=False)] = Field(min_length=1, max_length=600000)
    actual_cost: float = Field(ge=0, le=10000000)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def audit(db, user, request, action, ident, detail, resource="energy_case"):
    db.add(AuditLog(actor_id=user.id, action=action, resource_type=resource,
                    resource_id=ident, detail=detail, request_id=request.state.request_id))


def commit(db):
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "记录已变更或区间已占用，请刷新后重试") from exc


def station_for(db, user, name, create=False):
    station = db.scalar(select(EnergyStation).where(EnergyStation.name == name))
    if station and (user.role == "admin" or db.get(EnergyMember, (station.id, user.id))):
        return station
    if not station and user.role == "admin" and create:
        known = db.scalar(select(Mission.id).where(Mission.site == name).limit(1)) or db.scalar(
            select(SiteSurvey.site).where(SiteSurvey.site == name).limit(1))
        if known:
            station = EnergyStation(id=str(uuid4()), name=name)
            db.add(station)
            try:
                db.flush()
            except IntegrityError as exc:
                db.rollback()
                raise HTTPException(409, "另一用户刚启用了此场站，请重试") from exc
            return station
    raise HTTPException(404, "场站未登记或账号未获该站运营权限")


def scoped_cases(db, user):
    query = select(EnergyCase, EnergyStation.name, WorkOrder.status).join(
        EnergyStation, EnergyCase.station_id == EnergyStation.id).outerjoin(WorkOrder, WorkOrder.id == EnergyCase.work_order_id)
    if user.role != "admin":
        query = query.join(EnergyMember, EnergyMember.station_id == EnergyStation.id).where(EnergyMember.user_id == user.id)
    return query


def load_case(db, user, ident):
    row = db.execute(scoped_cases(db, user).where(EnergyCase.id == ident)).first()
    if not row:
        raise HTTPException(404, "诊断不存在或未获该场站授权")
    return row


def summary(case, site, order_status):
    return dict(id=case.id, site=site, asset=case.inputs["asset"], target=case.target, reference=case.reference,
                first=case.result["first"], last=case.result["last"], state=case.result["state"],
                loss=case.result.get("loss"), order=case.work_order_id, orderStatus=order_status,
                verified=bool(case.verification), deferred=case.deferred, revision=case.revision)


@router.get("/sites")
def sites(db: Session = Depends(get_db), user: User = Depends(current_user)):
    names = select(EnergyStation.name)
    if user.role == "admin":
        names = names.union(select(Mission.site), select(SiteSurvey.site))
    else:
        names = names.join(EnergyMember).where(EnergyMember.user_id == user.id)
    return {"data": sorted(db.scalars(names))}


@router.post("/access")
def access(payload: Grant, request: Request, db: Session = Depends(get_db), user: User = Depends(require_roles("admin"))):
    station = station_for(db, user, payload.site, create=True)
    member = db.scalar(select(User).where(func.lower(User.email) == payload.email.lower(), User.is_active.is_(True)))
    if not member:
        raise HTTPException(404, "未找到启用的账号")
    key = (station.id, member.id)
    grant = db.get(EnergyMember, key)
    if payload.enabled and not grant:
        db.add(EnergyMember(station_id=station.id, user_id=member.id))
    elif not payload.enabled and grant:
        db.delete(grant)
    audit(db, user, request, "energy.access", station.id, f"{member.id} · {payload.enabled}", "energy_station")
    commit(db)
    return {"data": {"enabled": payload.enabled}}


def save_readings(db, station_id, target, reference, rows):
    for code, field in [(target, "target"), (reference, "reference")]:
        for offset in range(0, len(rows), 400):
            chunk = rows[offset:offset + 400]
            existing = dict(db.execute(select(EnergyReading.start, EnergyReading.kwh).where(
                EnergyReading.station_id == station_id, EnergyReading.meter == code,
                EnergyReading.start.in_([r["start"] for r in chunk]))).all())
            for r in chunk:
                if r["start"] in existing:
                    if existing[r["start"]] != r[field]:
                        raise HTTPException(409, f"{code} 在 {r['start']} 的电量与已归档原始读数冲突")
                else:
                    db.add(EnergyReading(station_id=station_id, meter=code, start=r["start"], kwh=r[field]))


@router.post("/cases")
def import_case(payload: ImportData, request: Request, db: Session = Depends(get_db), user: User = Depends(writer)):
    station = station_for(db, user, payload.site, create=True)
    if payload.target == payload.reference or payload.asset == payload.reference_asset:
        raise HTTPException(422, "请选择两个独立计量的可比设备")
    rows, source = parse_csv(payload.csv, {"baseline", "inspect"})
    params = payload.model_dump(exclude={"csv"})
    fingerprint = digest([station.id, params, rows, VERSION])
    prior = db.scalar(select(EnergyCase).where(EnergyCase.fingerprint == fingerprint))
    if prior:
        return {"data": {"id": prior.id, "reused": True}}
    for code, asset in [(payload.target, payload.asset), (payload.reference, payload.reference_asset)]:
        meter = db.get(EnergyMeter, (station.id, code))
        if meter and meter.asset != asset:
            raise HTTPException(409, f"表计 {code} 已绑定 {meter.asset}，请核对接线或使用新表号")
        if not meter:
            db.add(EnergyMeter(station_id=station.id, code=code, asset=asset))
    result = compute(rows, payload.price, payload.cost, payload.share)
    record = EnergyCase(id=str(uuid4()), station_id=station.id, target=payload.target, reference=payload.reference,
                        fingerprint=fingerprint, inputs={**params, "source": source, "sourceText": payload.csv, "originalEconomics": {k: params[k] for k in ("price", "share", "cost")}, "rows": rows, "fileHash": hashlib.sha256(payload.csv.encode()).hexdigest()},
                        result=result)
    db.add(record)
    save_readings(db, station.id, record.target, record.reference, rows)
    if result["state"] != "insufficient":
        for row in rows:
            if row["phase"] == "inspect":
                db.add(EnergyIntervalClaim(station_id=station.id, meter=record.target, start=row["start"], case_id=record.id))
    audit(db, user, request, "energy.import", record.id, f"{station.name} · {len(rows)} 个刻钟")
    commit(db)
    return {"data": {"id": record.id, "reused": False}}


@router.get("/cases")
def list_cases(site: str = Query(..., min_length=1, max_length=120), page: int = Query(1, ge=1),
               db: Session = Depends(get_db), user: User = Depends(current_user)):
    query = scoped_cases(db, user).where(EnergyStation.name == site)
    rows = db.execute(query.order_by(EnergyCase.created_at.desc(), EnergyCase.id).offset((page - 1)*20).limit(21)).all()
    return {"data": [summary(*r) for r in rows[:20]], "hasMore": len(rows) > 20}


@router.get("/meters")
def list_meters(site: str = Query(..., min_length=1, max_length=120), q: str = Query("", max_length=120),
                page: int = Query(1, ge=1), db: Session = Depends(get_db), user: User = Depends(current_user)):
    latest = (select(EnergyCase.id).where(EnergyCase.station_id == EnergyMeter.station_id,
        EnergyCase.target == EnergyMeter.code).order_by(EnergyCase.created_at.desc(), EnergyCase.id.desc())
        .correlate(EnergyMeter).limit(1).scalar_subquery())
    query = (select(EnergyMeter, latest.label("diagnosis")).join(EnergyStation, EnergyStation.id == EnergyMeter.station_id)
             .where(EnergyStation.name == site))
    if user.role != "admin":
        query = query.join(EnergyMember, EnergyMember.station_id == EnergyStation.id).where(EnergyMember.user_id == user.id)
    if q.strip():
        query = query.where(EnergyMeter.code.icontains(q.strip(), autoescape=True) |
                            EnergyMeter.asset.icontains(q.strip(), autoescape=True))
    rows = db.execute(query.order_by(EnergyMeter.code).offset((page-1)*20).limit(21)).all()
    return {"data":[{"code":m.code,"asset":m.asset,"diagnosis":case} for m,case in rows[:20]],"hasMore":len(rows)>20}


@router.get("/pending")
def pending(site: Optional[str] = Query(None, max_length=120), db: Session = Depends(get_db), user: User = Depends(current_user)):
    query = scoped_cases(db, user).where(
        (EnergyCase.result["state"].as_string() == "review") & (EnergyCase.deferred.is_(False)) &
        ((EnergyCase.work_order_id.is_(None)) | ((WorkOrder.status == "已关闭") & EnergyCase.verification.is_(None))))
    if site:
        query = query.where(EnergyStation.name == site)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    first = db.execute(query.order_by(EnergyCase.created_at, EnergyCase.id).limit(1)).first()
    return {"data": {"count": total, "first": summary(*first) if first else None}}


@router.get("/cases/{ident}")
def detail(ident: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    case, site, state = load_case(db, user, ident)
    return {"data": {**summary(case, site, state), "inputs": case.inputs, "analysis": case.result,
                     "note": case.decision_note, "verification": case.verification}}


@router.post("/cases/{ident}/review")
def review(ident: str, payload: Review, request: Request, db: Session = Depends(get_db), user: User = Depends(writer)):
    case, _, _ = load_case(db, user, ident)
    if case.work_order_id or case.result["state"] != "review":
        raise HTTPException(409, "仅待处置的少发电记录可复核")
    values = {"revision": payload.revision + 1, "decision_note": payload.reason}
    if payload.action == "estimate":
        share = payload.share
        if payload.share_source == "pilot":
            pilot = case.inputs.get("pilot")
            if not pilot:
                raise HTTPException(422, "请先登记可比的试洗记录")
            share = pilot["share"]
        if None in (payload.cost, payload.price, share):
            raise HTTPException(422, "请填写完整的估值条件")
        net = round(case.result["low"] * share * payload.price - payload.cost, 2)
        values["inputs"] = {**case.inputs, "price": payload.price, "cost": payload.cost, "share": share, "shareSource": payload.share_source}
        values["result"] = {**case.result, "net": net}
    else:
        values["deferred"] = payload.action == "defer"
    changed = db.execute(update(EnergyCase).where(EnergyCase.id == ident, EnergyCase.revision == payload.revision,
        EnergyCase.work_order_id.is_(None)).values(**values))
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "诊断已被更新，请刷新核对")
    audit(db, user, request, "energy.review", ident, payload.model_dump_json(exclude_none=True))
    commit(db)
    return {"data": {"id": ident}}


def save_field_record(db, case, revision, key, value, request, user):
    updated = db.execute(update(EnergyCase).where(EnergyCase.id == case.id, EnergyCase.revision == revision,
        EnergyCase.work_order_id.is_(None)).values(inputs={**case.inputs, key: value}, revision=revision+1))
    if updated.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "诊断已更新或已经派单，请刷新记录")
    audit(db, user, request, "energy." + key, case.id,
          json.dumps({k:v for k,v in value.items() if k != "sourceText"}, ensure_ascii=False))
    commit(db)


@router.get("/cases/{ident}/previous-scope")
def previous_scope(ident: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    case, _, _ = load_case(db, user, ident)
    prior = db.scalar(select(EnergyCase).where(EnergyCase.station_id == case.station_id, EnergyCase.target == case.target,
        EnergyCase.id != ident, EnergyCase.inputs["scope"]["level"].as_string().is_not(None))
        .order_by(EnergyCase.created_at.desc(), EnergyCase.id.desc()).limit(1))
    return {"data": prior.inputs["scope"] if prior else None}


@router.post("/cases/{ident}/scope")
def set_scope(ident: str, payload: MeterScope, request: Request, db: Session = Depends(get_db), user: User = Depends(writer)):
    case, _, _ = load_case(db, user, ident)
    arrays = {c.array for c in payload.coverage}
    if len(arrays) != len(payload.coverage) or sum(len(c.modules) for c in payload.coverage) > 500:
        raise HTTPException(422, "每个方阵填写一次，单份清单最多 500 块组件")
    for item in payload.coverage:
        if item.whole == bool(item.modules) or len(set(item.modules)) != len(item.modules) or "*" in item.modules:
            raise HTTPException(422, "请明确整阵覆盖，或填写互不重复的组件编号")
    if payload.level == "组件" and (len(arrays) != 1 or len(payload.coverage[0].modules) != 1):
        raise HTTPException(422, "组件级独立计量须对应唯一组件")
    value = {**payload.model_dump(exclude={"revision"}), "actor":user.id}
    save_field_record(db, case, payload.revision, "scope", value, request, user)
    return {"data":value}


@router.post("/cases/{ident}/pilot")
def record_pilot(ident: str, payload: CleaningPilot, request: Request, db: Session = Depends(get_db), user: User = Depends(writer)):
    case, _, _ = load_case(db, user, ident)
    if case.result["state"] != "review" or case.work_order_id or case.deferred:
        raise HTTPException(409, "请在待处置的少发电诊断中登记试洗")
    if payload.target in (case.target,case.reference,payload.reference) or payload.reference == case.target:
        raise HTTPException(422, "试洗区需独立计量，待清洗区与健康对照应保持原状")
    signature = digest(payload.model_dump(exclude={"revision"}))
    previous = case.inputs.get("pilot")
    if previous:
        if previous["fingerprint"] == signature:
            return {"data": {k:v for k,v in previous.items() if k != "sourceText"}}
        raise HTTPException(409, "该诊断已有试洗记录，可回看或据现场情况另行估值")
    rows, source = parse_csv(payload.csv, {"baseline", "inspect", "after"})
    result = trial_recovery(rows)
    value = {**result, **payload.model_dump(exclude={"csv","revision"}), "source":source,
             "fingerprint":signature, "actor":user.id}
    save_readings(db, case.station_id, payload.target, payload.reference, rows)
    save_field_record(db, case, payload.revision, "pilot", {**value,"sourceText":payload.csv}, request, user)
    return {"data":value}


def evidence_query(site, scope):
    query = select(Anomaly).join(Mission).where(Mission.site == site, Anomaly.status != "已排除")
    if not scope:
        return query.where(False)
    filters = []
    for area in scope["coverage"]:
        array_match = Anomaly.array_code == area["array"]
        filters.append(array_match if area["whole"] else and_(array_match, Anomaly.module_code.in_(area["modules"])))
    return query.where(or_(*filters))


def utc_stamp(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value is None:
        return None
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def evidence_clock(result):
    valid = sorted({utc_stamp(p["start"]) for p in result.get("trend", [])})
    return valid, utc_stamp(result.get("first")), utc_stamp(result.get("last"))


def timed_event(event, clock):
    valid, first, last = clock
    stamp = utc_stamp(event.detected_at)
    relation, offset, closest = "unknown", None, None
    if stamp is not None and valid:
        length = timedelta(minutes=15)
        idx = bisect_right(valid, stamp)
        previous = valid[idx - 1] if idx else None
        following = valid[idx] if idx < len(valid) else None
        if previous and stamp < previous + length:
            relation, offset, closest = "within", 0, previous
        else:
            # Only the adjacent valid intervals can have the nearest boundary.
            choices = []
            if previous:
                choices.append(((stamp - previous - length).total_seconds(), previous))
            if following:
                choices.append(((following - stamp).total_seconds(), following))
            offset, closest = min(choices)
            relation = ("before" if stamp < (first or valid[0]) else
                        "after" if stamp >= (last or valid[-1]) + length else "gap")
    return {"id":event.id, "location":f"{event.array_code} / {event.module_code}", "type":event.type,
            "mission":event.mission_id, "detectedAt":stamp.isoformat() if stamp else None,
            "windowRelation":relation, "offsetSeconds":offset,
            "matchedStart":closest.isoformat() if closest else None}


WINDOW_TEXT = {"within":"有效计量时段内", "before":"观察期前", "after":"观察期后",
               "gap":"观察期内缺少可比计量", "unknown":"时段待核实"}


@router.get("/cases/{ident}/evidence")
def evidence(ident: str, q: str = Query("", max_length=80), db: Session = Depends(get_db), user: User = Depends(current_user)):
    case, site, _ = load_case(db, user, ident)
    query = evidence_query(site, case.inputs.get("scope"))
    if q.strip():
        query = query.where(Anomaly.module_code.icontains(q.strip(), autoescape=True) | Anomaly.id.icontains(q.strip(), autoescape=True))
    clock = evidence_clock(case.result)
    rows = db.execute(query.with_only_columns(Anomaly.id, Anomaly.mission_id, Anomaly.array_code,
        Anomaly.module_code, Anomaly.type, Anomaly.detected_at).execution_options(yield_per=256))
    def rank(item):
        offset = item["offsetSeconds"]
        stamp = item["detectedAt"]
        return (item["windowRelation"] != "within", offset if offset is not None else float("inf"),
                -utc_stamp(stamp).timestamp() if stamp else float("inf"), item["id"])
    return {"data":nsmallest(50, (timed_event(row, clock) for row in rows), key=rank)}


@router.post("/cases/{ident}/dispatch")
def dispatch(ident: str, payload: Dispatch, request: Request, db: Session = Depends(get_db), user: User = Depends(writer)):
    case, site, _ = load_case(db, user, ident)
    if case.work_order_id:
        return {"data": {"id": case.work_order_id}}
    if case.deferred or case.result["state"] != "review":
        raise HTTPException(409, "仅持续少发且达到质量条件的记录可从此处派单")
    if payload.kind == "cleaning" and (case.result["net"] is None or case.result["net"] <= 0):
        raise HTTPException(409, "普通清洗需先取得正的保守预估净收益，可先安排现场复核")
    source = None
    if payload.evidence_id:
        event = db.scalar(evidence_query(site, case.inputs.get("scope")).where(Anomaly.id == payload.evidence_id))
        if not event:
            raise HTTPException(422, "请核对计量范围：影像须属于本站已登记的覆盖位置，且仍为有效事件")
        source = timed_event(event, evidence_clock(case.result))
    kind = "分区清洗" if payload.kind == "cleaning" else "少发电复核"
    order = WorkOrder(id="WO-" + uuid4().hex[:18], title=f"{kind} · {case.inputs['asset']}",
                      status="待排程", owner=payload.owner, priority="中")
    db.add(order)
    db.flush()
    claimed = db.execute(update(EnergyCase).where(EnergyCase.id == ident, EnergyCase.work_order_id.is_(None), EnergyCase.revision == payload.revision, EnergyCase.deferred.is_(False)).values(work_order_id=order.id, revision=payload.revision + 1,
        inputs={**case.inputs, "evidence": source}))
    if claimed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "该诊断已更新，请刷新后重新确认")
    requirements = [payload.reason, f"待查 {case.inputs['asset']}（表 {case.target}）；参照 {case.inputs['reference_asset']}（表 {case.reference}）"]
    if source:
        requirements.append(f"现场核对 {source['location']} · {source['id']} · {WINDOW_TEXT[source['windowRelation']]}")
    details = {**default_details(), "requirements": "\n".join(requirements), "energySource": {"site": site, "id": ident}}
    db.add(WorkOrderWorkflow(work_order_id=order.id, revision=1, details=details))
    audit(db, user, request, "work_order.create", order.id, f"{site} · {kind} · {payload.reason}", "work_order")
    commit(db)
    return {"data": {"id": order.id}}


@router.post("/cases/{ident}/verify")
def verify(ident: str, payload: Followup, request: Request, db: Session = Depends(get_db), user: User = Depends(writer)):
    case, site, state = load_case(db, user, ident)
    if state != "已关闭":
        raise HTTPException(409, "请先在关联工单完成独立验收，再导入作业后复测")
    rows, source = parse_csv(payload.csv, {"after"})
    fingerprint = digest([rows, payload.actual_cost])
    if case.verification:
        if case.verification["fingerprint"] == fingerprint:
            return {"data": case.verification}
        raise HTTPException(409, "本次核验已归档，请核对原记录")
    closed = db.scalar(select(func.max(AuditLog.created_at)).where(AuditLog.resource_type == "work_order",
        AuditLog.resource_id == case.work_order_id, AuditLog.action == "work_order.update"))
    if not closed or rows[0]["start"] <= max(case.result["last"], closed.replace(tzinfo=timezone.utc).isoformat()):
        raise HTTPException(422, "复测区间必须在本次工单关闭时间之后")
    result = verify_window(rows, case.result, case.inputs["price"], payload.actual_cost)
    saved = {**result, "fingerprint": fingerprint, "actualCost": payload.actual_cost, "source":source, "sourceText":payload.csv, "rows": rows, "actor": user.id}
    changed = db.execute(update(EnergyCase).where(EnergyCase.id == ident, EnergyCase.verification.is_(None)).values(verification=saved))
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "核验记录已更新，请刷新")
    save_readings(db, case.station_id, case.target, case.reference, rows)
    for row in rows:
        db.add(EnergyIntervalClaim(station_id=case.station_id, meter=case.target, start=row["start"], case_id=ident))
    audit(db, user, request, "energy.verify", ident, f"{site} · {result['delta']} kWh")
    commit(db)
    return {"data": saved}

