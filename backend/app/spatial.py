"""Versioned site surveys and mission-specific inspection drafts."""
from datetime import date, timezone
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .database import get_db
from .models import Mission, MissionRoute, PanelVisit, SiteSurvey, User
from .security import current_user, require_roles
from .site_geometry import Contract, Feature, FieldRecord, SiteGeometry, Survey

router = APIRouter(prefix="/api/v1/missions/{mission_id}/spatial", tags=["航线与组件定位"])
editor = require_roles("admin", "operator")


def mission_for(db, key):
    mission = db.get(Mission, key)
    if mission is None:
        raise HTTPException(404, "任务不存在")
    return mission


def latest_survey(db, site):
    return db.scalar(select(func.max(SiteSurvey.revision)).where(SiteSurvey.site == site)) or 0


def latest_route(db, key):
    return db.scalar(select(MissionRoute).where(MissionRoute.mission_id == key).order_by(MissionRoute.revision.desc()).limit(1))


def load_survey(db, site, revision):
    row = db.get(SiteSurvey, (site, revision))
    if row is None:
        raise HTTPException(404, "此场站没有该版测绘资料")
    return Survey.model_validate({k:v for k,v in row.document.items() if k != "revisionNote"})


def geometry(survey):
    try:
        return SiteGeometry(survey)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def scene(db, mission, revision=None):
    latest = latest_survey(db, mission.site)
    route = latest_route(db, mission.id)
    version = revision if revision is not None else route.survey_revision if route else latest
    data = dict(site=mission.site, mission=mission.name, latestSurvey=latest, surveyRevision=version,
                routeRevision=route.revision if route else 0, routeSurvey=route.survey_revision if route else None,
                route=route.plan if route and route.survey_revision == version else None,
                carriedRoute={k:v for k,v in route.plan.items() if k != "metrics"} if route and route.survey_revision != version else None, metadata=None, items=[])
    if version:
        geo = geometry(load_survey(db, mission.site, version))
        meta = geo.meta.model_dump(mode="json")
        meta.update(horizontalErrorM=geo.horizontal_error, verticalErrorM=geo.vertical_error)
        row = db.get(SiteSurvey, (mission.site, version))
        author = db.get(User, row.actor_id)
        data.update(metadata=meta, items=list(geo.items.values()), revisionNote=row.document.get("revisionNote", "导入场站测绘资料"),
                    recordedAt=row.created_at.replace(tzinfo=timezone.utc).isoformat() if row.created_at.tzinfo is None else row.created_at.isoformat(), recordedBy=author.name if author else None)
    return data


@router.get("")
def get_scene(mission_id: str, revision: Optional[int] = Query(None, ge=1), db: Session = Depends(get_db), user: User = Depends(current_user)):
    return {"data": scene(db, mission_for(db, mission_id), revision)}


@router.get("/versions")
def versions(mission_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    mission = mission_for(db, mission_id)
    route_rev = db.scalar(select(func.max(MissionRoute.revision)).where(MissionRoute.mission_id == mission_id)) or 0
    return {"data": {"latestSurvey": latest_survey(db, mission.site), "routeRevision": route_rev}}


def visit_rows(db, mission_id, revision):
    rows = db.execute(select(PanelVisit, User.name).join(User, PanelVisit.actor_id == User.id)
        .where(PanelVisit.mission_id == mission_id, PanelVisit.route_revision == revision)
        .order_by(PanelVisit.panel_id, PanelVisit.revision))
    return [dict(panelId=r.panel_id, revision=r.revision, outcome=r.outcome, note=r.note, author=author,
                 recordedAt=(r.created_at.replace(tzinfo=timezone.utc) if r.created_at.tzinfo is None else r.created_at).isoformat())
            for r, author in rows]


class VisitInput(Contract):
    panelId: str = Field(min_length=1, max_length=64)
    baseRevision: int = Field(ge=0)
    outcome: Literal["已到场核对", "需复查", "无法到达"]
    note: str = Field(min_length=2, max_length=500)


@router.get("/archive/{revision}/visits")
def get_visits(mission_id: str, revision: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    if not db.get(MissionRoute, (mission_id, revision)):
        raise HTTPException(404, "航线版本不存在")
    return {"data": visit_rows(db, mission_id, revision)}


@router.post("/archive/{revision}/visits", status_code=201)
def record_visit(mission_id: str, revision: int, payload: VisitInput, db: Session = Depends(get_db), user: User = Depends(editor)):
    route = db.get(MissionRoute, (mission_id, revision))
    if not route:
        raise HTTPException(404, "航线版本不存在")
    survey = load_survey(db, route.site, route.survey_revision)
    if survey.survey.kind != "survey" or payload.panelId not in route.plan["stops"] or not any(
        f.id == payload.panelId and f.properties.kind == "panel" for f in survey.features
    ):
        raise HTTPException(422, "请选择本版航线中的实测组件")
    current = db.scalar(select(func.max(PanelVisit.revision)).where(PanelVisit.mission_id == mission_id,
        PanelVisit.route_revision == revision, PanelVisit.panel_id == payload.panelId)) or 0
    if current != payload.baseRevision:
        raise HTTPException(409, "已有新的现场回执，请读取并核对后提交")
    persist(db, PanelVisit(mission_id=mission_id, route_revision=revision, panel_id=payload.panelId,
                           revision=current+1, actor_id=user.id, outcome=payload.outcome, note=payload.note))
    return {"data": {"revision": current+1}}


@router.get("/archive/{revision}")
def archived_record(mission_id: str, revision: int, db: Session = Depends(get_db), user: User = Depends(current_user)):
    mission_for(db, mission_id)
    row = db.get(MissionRoute, (mission_id, revision))
    if row is None:
        raise HTTPException(404, "找不到该版航线")
    survey = load_survey(db, row.site, row.survey_revision)
    return {"data": {"purpose": "inspection_planning_draft", "missionId": mission_id, "site": row.site,
                     "routeRevision": revision, "surveyRevision": row.survey_revision, "plan": row.plan,
                     "fieldVisits": visit_rows(db, mission_id, revision),
                     "document": survey.model_dump(mode="json", exclude_none=True)}}


class Import(Contract):
    baseRevision: int = Field(ge=0)
    document: Survey


def persist(db, row):
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "数据已由其他人更新，请重新读取版本")


@router.post("/surveys", status_code=201)
def import_survey(mission_id: str, payload: Import, db: Session = Depends(get_db), user: User = Depends(editor)):
    mission = mission_for(db, mission_id)
    if payload.document.survey.site != mission.site:
        raise HTTPException(422, "测绘文件中的场站名称与任务不符")
    latest = latest_survey(db, mission.site)
    if latest != payload.baseRevision:
        raise HTTPException(409, "场站已有新版测绘资料，请刷新后确认")
    if latest and payload.document.survey.kind == "example" and load_survey(db, mission.site, latest).survey.kind == "survey":
        raise HTTPException(422, "实测场站不可用示例底图替换")
    geometry(payload.document)
    persist(db, SiteSurvey(site=mission.site, revision=latest+1, actor_id=user.id, document=payload.document.model_dump(mode="json")))
    return {"data": {"revision": latest+1}}


class FieldChange(Contract):
    baseRevision: int = Field(ge=1)
    featureId: str = Field(min_length=1, max_length=64)
    feature: Optional[Feature] = None
    record: FieldRecord
    note: str = Field(min_length=3, max_length=240)


@router.get("/document")
def export_survey(mission_id: str, revision: int = Query(..., ge=1), db: Session = Depends(get_db), user: User = Depends(current_user)):
    mission = mission_for(db, mission_id)
    return {"data": load_survey(db, mission.site, revision).model_dump(mode="json", exclude_none=True)}


@router.post("/changes", status_code=201)
def change_feature(mission_id: str, payload: FieldChange, db: Session = Depends(get_db), user: User = Depends(editor)):
    mission = mission_for(db, mission_id)
    latest = latest_survey(db, mission.site)
    if latest != payload.baseRevision:
        raise HTTPException(409, "现场底图已变化，请刷新后核对")
    survey = load_survey(db, mission.site, latest)
    if payload.record.surveyedOn > date.today():
        raise HTTPException(422, "现场记录日期不能晚于今天")
    prior = next((f for f in survey.features if f.id == payload.featureId), None)
    if not prior and not payload.feature:
        raise HTTPException(404, "找不到要移除的场站对象")
    if payload.feature and (payload.feature.id != payload.featureId or prior and prior.properties.kind != payload.feature.properties.kind):
        raise HTTPException(422, "现场修订须保持同一对象的编号和类型")
    features = [f for f in survey.features if f.id != payload.featureId]
    if payload.feature:
        payload.feature.properties.record = payload.record
        features.append(payload.feature)
    if not 2 <= len(features) <= 5000:
        raise HTTPException(422, "场站需保留场界和组件，且最多 5000 个对象")
    survey.features = features
    geometry(survey)
    operation = "修订" if prior and payload.feature else "新增" if payload.feature else "移除"
    note = f"{operation} {payload.featureId} · {payload.note} · {payload.record.source} · {payload.record.surveyedOn}"
    document = survey.model_dump(mode="json")
    document["revisionNote"] = note
    persist(db, SiteSurvey(site=mission.site, revision=latest+1, actor_id=user.id, document=document))
    return {"data": {"revision": latest+1}}


class RouteInput(Contract):
    surveyRevision: int = Field(ge=1)
    baseRevision: int = Field(ge=0)
    stops: List[str] = Field(min_length=2, max_length=2000)
    panelOffsetM: float = Field(gt=0, le=500)
    lateralMarginM: float = Field(gt=0, le=500)
    minTerrainM: float = Field(5, gt=0, le=500)


def check_plan(db, mission_id, payload):
    mission = mission_for(db, mission_id)
    route_revision = db.scalar(select(func.max(MissionRoute.revision)).where(MissionRoute.mission_id == mission_id)) or 0
    if route_revision != payload.baseRevision or latest_survey(db, mission.site) != payload.surveyRevision:
        raise HTTPException(409, "航线或底图已更新，请重新读取并核对规划")
    geo = geometry(load_survey(db, mission.site, payload.surveyRevision))
    try:
        metrics = geo.plan(payload.stops, payload.panelOffsetM, payload.lateralMarginM, payload.minTerrainM)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return mission, dict(stops=payload.stops, panelOffsetM=payload.panelOffsetM, lateralMarginM=payload.lateralMarginM,
                         minTerrainM=payload.minTerrainM, metrics=metrics)


@router.post("/preview")
def preview_route(mission_id: str, payload: RouteInput, db: Session = Depends(get_db), user: User = Depends(current_user)):
    _, plan = check_plan(db, mission_id, payload)
    return {"data": plan}


@router.post("/route")
def save_route(mission_id: str, payload: RouteInput, db: Session = Depends(get_db), user: User = Depends(editor)):
    mission, plan = check_plan(db, mission_id, payload)
    revision = payload.baseRevision+1
    persist(db, MissionRoute(mission_id=mission_id, revision=revision, site=mission.site,
                             survey_revision=payload.surveyRevision, plan=plan, actor_id=user.id))
    return {"data": {"revision": revision, "plan": plan}}


class GroundFix(Contract):
    surveyRevision: int = Field(ge=1)
    longitude: float = Field(ge=-180, le=180)
    latitude: float = Field(ge=-89, le=89)
    uncertaintyM: float = Field(gt=0, le=1000)


@router.post("/locate")
def locate(mission_id: str, payload: GroundFix, db: Session = Depends(get_db), user: User = Depends(current_user)):
    mission = mission_for(db, mission_id)
    geo = geometry(load_survey(db, mission.site, payload.surveyRevision))
    return {"data": geo.locate(payload.longitude, payload.latitude, payload.uncertaintyM)}


class PanelRef(Contract):
    surveyRevision: int = Field(ge=1)
    panelId: str = Field(min_length=1, max_length=64)


def panel_snapshot(db, mission_id, ref):
    mission = mission_for(db, mission_id)
    geo = geometry(load_survey(db, mission.site, ref.surveyRevision))
    panel = geo.items.get(ref.panelId)
    if not panel or panel["kind"] != "panel" or geo.meta.kind == "example":
        raise HTTPException(422, "请在本场站的实测底图中选择已人工核对的组件")
    return dict(site=mission.site, surveyRevision=ref.surveyRevision, panelId=ref.panelId,
                row=panel["row"], position=panel["position"], coordinate=panel["coordinate"],
                horizontalErrorM=(panel["record"] or {}).get("horizontalErrorM", geo.meta.horizontalErrorM), source=(panel["record"] or {}).get("source", geo.meta.source), method="manual_asset_identification")

