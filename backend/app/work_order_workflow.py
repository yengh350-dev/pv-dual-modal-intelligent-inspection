from copy import deepcopy
from fastapi import HTTPException
from sqlalchemy import func, select, true

from .mission_access import visible_mission
from .models import ScenarioPlan, EnergyMember, EnergyCase, EnergyStation, Anomaly, CandidateOrder, LiveObservation, Mission, WorkOrder


def visible_order(user):
    if user.role == "admin":
        return true()
    granted = select(EnergyMember.station_id).where(EnergyMember.user_id == user.id)
    private = select(EnergyCase.id).where(EnergyCase.work_order_id == WorkOrder.id,
        EnergyCase.station_id.not_in(granted)).correlate(WorkOrder)
    scene = select(ScenarioPlan.id).where(ScenarioPlan.work_order_id == WorkOrder.id,
        ScenarioPlan.station_id.not_in(granted)).correlate(WorkOrder)
    legacy_frame = select(LiveObservation.id).where(LiveObservation.work_order_id == WorkOrder.id,
        ~visible_mission(LiveObservation.mission_id, user)).correlate(WorkOrder)
    candidate = select(CandidateOrder.work_order_id).join(LiveObservation,
        CandidateOrder.observation_id == LiveObservation.id).where(CandidateOrder.work_order_id == WorkOrder.id,
        ~visible_mission(LiveObservation.mission_id, user)).correlate(WorkOrder)
    return ~private.exists() & ~scene.exists() & ~legacy_frame.exists() & ~candidate.exists()


def orders_with_site(site=None):
    # UNION also collapses the first indexed order's legacy compatibility link.
    evidence = select(LiveObservation.work_order_id.label("order_id"), LiveObservation.mission_id).where(
        LiveObservation.work_order_id.is_not(None)).union(
        select(CandidateOrder.work_order_id, LiveObservation.mission_id).join(
            LiveObservation, CandidateOrder.observation_id == LiveObservation.id)).subquery()
    station_name = func.coalesce(Mission.site, EnergyStation.name)
    query = select(WorkOrder, station_name.label("site")).outerjoin(Anomaly, WorkOrder.anomaly_id == Anomaly.id).outerjoin(
        evidence, evidence.c.order_id == WorkOrder.id).outerjoin(
        Mission, Mission.id == func.coalesce(Anomaly.mission_id, evidence.c.mission_id))
    query = query.outerjoin(EnergyCase, EnergyCase.work_order_id == WorkOrder.id).outerjoin(
        ScenarioPlan, ScenarioPlan.work_order_id == WorkOrder.id).outerjoin(
        EnergyStation, EnergyStation.id == func.coalesce(EnergyCase.station_id, ScenarioPlan.station_id))
    return query.where(station_name == site) if site else query


def default_details():
    return {
        "reviewer": "", "requirements": "", "notes": "",
        "checklist": [
            {"id": "safety", "label": "完成现场作业安全确认", "done": False},
            {"id": "measure", "label": "记录现场复测结果", "done": False},
            {"id": "evidence", "label": "核对处置前后证据", "done": False},
            {"id": "resolution", "label": "填写处置结论与遗留问题", "done": False},
        ],
    }


def validate_update(order, details, payload):
    if order.status in {"已关闭", "已取消"} and payload.model_dump(exclude_none=True).keys() - {"expected_revision"}:
        raise HTTPException(409, "终态工单不可直接修改")
    updated = deepcopy(details)
    for field in ("reviewer", "notes"):
        value = getattr(payload, field)
        if value is not None:
            updated[field] = value
    if payload.checklist is not None:
        supplied = {item.id: item.model_dump() for item in payload.checklist}
        expected = {item["id"] for item in details["checklist"]}
        if len(supplied) != len(payload.checklist) or set(supplied) != expected:
            raise HTTPException(422, "作业清单项目不能删除或重复")
        updated["checklist"] = [
            {**item, "done": supplied[item["id"]]["done"]} for item in details["checklist"]
        ]
    resolution = (payload.resolution if payload.resolution is not None else order.resolution or "").strip()
    if payload.status in {"待验收", "已关闭"}:
        if not all(item["done"] for item in updated["checklist"]) or not resolution:
            raise HTTPException(422, "提交验收前须完成全部作业清单并填写处置结论")
        if not updated["reviewer"].strip():
            raise HTTPException(422, "请指定验收负责人")
        owner = payload.owner if payload.owner is not None else order.owner
        if updated["reviewer"] == owner:
            raise HTTPException(422, "执行负责人和验收负责人不能为同一人")
    if payload.status == "已取消" and not resolution:
        raise HTTPException(422, "取消工单必须填写原因")
    return updated
