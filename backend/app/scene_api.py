from datetime import datetime, timezone
from typing import Literal, Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field, ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from .database import get_db
from .energy import audit, commit, digest, sites, station_for, writer
from .models import (AuditLog, EnergyCase, EnergyMember, EnergyStation, OperatingReservation,
    OperatingSlot, RetiredSerial, ScenarioPlan, StationCapability, User, WorkOrder, WorkOrderWorkflow)
from .scene_planning import (LABELS, Cold, Fleet, Kind, Retirement, Roof, Strict, available,
    cold, fleet, moments, retirement, roof)
from .security import current_user, require_roles
from .work_order_workflow import default_details

router=APIRouter(prefix="/api/v1/scenarios",tags=["station-scenarios"])
MODELS={"charging":Fleet,"cold":Cold,"roof":Roof,"retirement":Retirement}


class Toggle(Strict):
    site: str = Field(min_length=1,max_length=120)
    kind: Kind
    enabled: bool


class Proposal(Strict):
    site: str = Field(min_length=1,max_length=120)
    kind: Kind
    title: str = Field(min_length=2,max_length=120)
    inputs: dict
    request_key: UUID
    source_id: Optional[str] = Field(None,max_length=36)


class Action(Strict):
    revision: int = Field(ge=1)
    action: Literal["adopt","finish","dispatch","withdraw"]
    note: str = Field(min_length=3,max_length=500)
    owner: str = Field(default="",max_length=80)
    receipt: str = Field(default="",max_length=180)
    receiver: str = Field(default="",max_length=120)
    roof_option: Optional[Literal["repair","combined"]] = None
    measured: Optional[float] = Field(None,ge=0,le=1e10)
    temperature: Optional[float] = Field(None,ge=-100,le=100)
    excursion_minutes: Optional[int] = Field(None,ge=0)


def scope(db,user):
    q=select(ScenarioPlan,EnergyStation.name).join(EnergyStation)
    if user.role!="admin":
        q=q.join(EnergyMember,EnergyMember.station_id==EnergyStation.id).where(EnergyMember.user_id==user.id)
    return q


def get_plan(db,user,ident):
    item=db.execute(scope(db,user).where(ScenarioPlan.id==ident)).first()
    if not item:
        raise HTTPException(404,"方案不存在或未获本站授权")
    return item


def brief(row,site):
    return dict(id=row.id,site=site,kind=row.kind,title=row.title,status=row.status,revision=row.revision,
                ready=row.result["ready"],conclusion=row.result["conclusion"],order=row.work_order_id,source=row.source_id)


@router.get("/station")
def capabilities(site:str=Query(...,min_length=1,max_length=120),db:Session=Depends(get_db),user:User=Depends(current_user)):
    if site not in sites(db,user)["data"]:
        raise HTTPException(404,"未获本站授权")
    station=db.scalar(select(EnergyStation).where(EnergyStation.name==site))
    enabled=[]
    if station:
        enabled=list(db.scalars(select(StationCapability.kind).where(
            StationCapability.station_id==station.id,StationCapability.enabled.is_(True))))
    return {"data":{"enabled":enabled}}


@router.post("/station")
def configure(body:Toggle,request:Request,db:Session=Depends(get_db),user:User=Depends(require_roles("admin"))):
    st=station_for(db,user,body.site,create=True)
    item=db.get(StationCapability,(st.id,body.kind))
    if not item:
        db.add(StationCapability(station_id=st.id,kind=body.kind,enabled=body.enabled))
    else:
        item.enabled=body.enabled
    audit(db,user,request,"scenario.configure",st.id,body.kind+" "+str(body.enabled),"energy_station")
    commit(db)
    return {"data":{"enabled":body.enabled}}


def calculate(db,station_id,kind,values):
    try:
        model=MODELS[kind].model_validate(values)
    except ValidationError as exc:
        error=exc.errors(include_url=False)[0]
        raise HTTPException(422,"请核对 "+" / ".join(map(str,error["loc"]))+" · "+error["msg"]) from exc
    if kind in ("charging","cold"):
        slots={r.start:r for r in db.scalars(select(OperatingSlot).where(OperatingSlot.station_id==station_id,OperatingSlot.start.in_(moments(model))))}
        limits=available(model,slots)
        result=(fleet if kind=="charging" else cold)(model,limits)
        result["budget"]=[{"start":t,"freeCapacity":cap,"freePV":pv} for t,(cap,pv) in zip(moments(model),limits)]
    else:
        result=(roof if kind=="roof" else retirement)(model)
    return model,result


@router.get("/pending")
def pending(site:Optional[str]=Query(None,max_length=120),db:Session=Depends(get_db),user:User=Depends(current_user)):
    q=scope(db,user).where(ScenarioPlan.status.in_(("draft","adopted")))
    if site:q=q.where(EnergyStation.name==site)
    first=db.execute(q.order_by(ScenarioPlan.created_at,ScenarioPlan.id).limit(1)).first()
    return {"data":{"count":db.scalar(select(func.count()).select_from(q.subquery())),"first":brief(*first) if first else None}}


@router.get("/plans")
def listing(site:str=Query(...,max_length=120),kind:Optional[Kind]=None,page:int=Query(1,ge=1),
            db:Session=Depends(get_db),user:User=Depends(current_user)):
    q=scope(db,user).where(EnergyStation.name==site)
    if kind:q=q.where(ScenarioPlan.kind==kind)
    rows=db.execute(q.order_by(ScenarioPlan.created_at.desc(),ScenarioPlan.id).offset((page-1)*20).limit(21)).all()
    return {"data":[brief(*r) for r in rows[:20]],"more":len(rows)>20}


@router.post("/plans")
def create(body:Proposal,request:Request,db:Session=Depends(get_db),user:User=Depends(writer)):
    st=station_for(db,user,body.site)
    key=digest([st.id,str(body.request_key)])
    checksum=digest(body.model_dump(mode="json",exclude={"request_key"}))
    prior=db.scalar(select(ScenarioPlan).where(ScenarioPlan.request_key==key))
    if prior:
        if prior.original_digest!=checksum:raise HTTPException(409,"本次请求内容已更改，请刷新")
        return {"data":brief(prior,st.name)}
    cap=db.get(StationCapability,(st.id,body.kind))
    if not cap or not cap.enabled:raise HTTPException(409,"请先启用本站的这项业务")
    if body.source_id:
        source=db.get(EnergyCase,body.source_id)
        if not source or source.station_id!=st.id:raise HTTPException(422,"来源计量诊断不属于本站")
    model,result=calculate(db,st.id,body.kind,body.inputs)
    row=ScenarioPlan(id=str(uuid4()),station_id=st.id,kind=body.kind,title=body.title,original_digest=checksum,
        request_key=key,source_id=body.source_id,inputs=model.model_dump(mode="json"),result=result)
    db.add(row)
    audit(db,user,request,"scenario.create",row.id,body.title,"station_scenario")
    commit(db)
    return {"data":brief(row,st.name)}


@router.get("/trace")
def trace(site:str=Query(...,min_length=1,max_length=120), serial:str=Query(...,min_length=1,max_length=100),
          db:Session=Depends(get_db),user:User=Depends(current_user)):
    found=db.execute(scope(db,user).join(RetiredSerial,RetiredSerial.plan_id==ScenarioPlan.id)
        .where(EnergyStation.name==site,RetiredSerial.serial==serial.strip())).first()
    if not found:raise HTTPException(404,"本站暂无该序列号的已采纳交接记录")
    row,name=found
    item=next(r for r in row.inputs["modules"] if r["serial"]==serial.strip())
    grade=next(r[2] for r in row.result["rows"] if r[0]==item["serial"])
    return {"data":{**brief(row,name),"module":item,"grade":grade,"destination":row.inputs["destination"],"receipt":row.receipt}}


@router.get("/plans/{ident}")
def detail(ident:str,db:Session=Depends(get_db),user:User=Depends(current_user)):
    row,site=get_plan(db,user,ident)
    logs=db.scalars(select(AuditLog).where(AuditLog.resource_type=="station_scenario",AuditLog.resource_id==ident).order_by(AuditLog.created_at,AuditLog.id))
    return {"data":{**brief(row,site),"inputs":row.inputs,"result":row.result,"receipt":row.receipt,"history":[
        {"time":log.created_at.isoformat(),"action":log.action,"detail":log.detail,"actor":log.actor_id} for log in logs]}}


def reserve(db,row):
    if row.kind=="retirement":
        for m in row.inputs["modules"]:
            if db.get(RetiredSerial,(row.station_id,m["serial"])):
                raise HTTPException(409,"组件已登记在其他采纳批次："+m["serial"])
            db.add(RetiredSerial(station_id=row.station_id,serial=m["serial"],plan_id=row.id))
    if row.kind not in ("charging","cold"):return
    model=MODELS[row.kind].model_validate(row.inputs)
    times=moments(model)
    # Protect the exact plan reviewed by the operator; never silently re-optimise on adoption.
    for i,(load,solar) in enumerate(row.result["claims"]):
        if load<=1e-8:continue
        slot=model.slots[i]
        key=(row.station_id,times[i])
        if not db.get(OperatingSlot,key):
            db.add(OperatingSlot(station_id=row.station_id,start=times[i],capacity=slot.capacity,pv=slot.pv,used=load,solar=solar))
        else:
            changed=db.execute(update(OperatingSlot).where(OperatingSlot.station_id==key[0],OperatingSlot.start==key[1],
                OperatingSlot.capacity==slot.capacity,OperatingSlot.pv==slot.pv,
                OperatingSlot.used+load<=slot.capacity+1e-7,OperatingSlot.solar+solar<=slot.pv+1e-7
                ).values(used=OperatingSlot.used+load,solar=OperatingSlot.solar+solar))
            if changed.rowcount!=1:raise HTTPException(409,"本站同期容量或光伏余量已变，请复制并重新计算")
    reservations=[]
    if row.kind=="cold":
        reservations=[(t,"库房/"+model.room) for t in times]
    else:
        for v in model.vehicles:
            for t in times[v.arrival:v.departure]:
                reservations.extend([(t,"车辆/"+v.vehicle),(t,"充电桩/"+v.charger)])
    for t,asset in reservations:
        if db.get(OperatingReservation,(row.station_id,t,asset)):raise HTTPException(409,"已被其他计划占用："+asset)
        db.add(OperatingReservation(station_id=row.station_id,start=t,asset=asset,plan_id=row.id))


@router.post("/plans/{ident}/actions")
def action(ident:str,body:Action,request:Request,db:Session=Depends(get_db),user:User=Depends(writer)):
    row,site=get_plan(db,user,ident)
    if row.revision!=body.revision:raise HTTPException(409,"方案已变更，请刷新")
    values={"revision":body.revision+1}
    if body.action=="adopt":
        if row.status!="draft" or not row.result["ready"]:raise HTTPException(409,"需先补齐条件再采纳")
        cap=db.get(StationCapability,(row.station_id,row.kind))
        if not cap or not cap.enabled:raise HTTPException(409,"本站已暂停该业务")
        if row.kind=="roof":
            if not body.roof_option:
                raise HTTPException(422,"请选择采纳的屋面方案")
            values["result"]={**row.result,"roofOption":body.roof_option}
        reserve(db,row)
        values["status"]="adopted"
    elif body.action=="withdraw":
        if row.status not in ("draft","adopted"):
            raise HTTPException(409,"该记录已终结")
        if row.status=="adopted" and row.kind in ("charging","cold"):
            model=MODELS[row.kind].model_validate(row.inputs)
            if model.start<=datetime.now(timezone.utc):
                raise HTTPException(409,"班次已开始，请登记现场回执保留实际占用记录")
            for t,(load,solar) in zip(moments(model),row.result["claims"]):
                if load<=1e-8:continue
                db.execute(update(OperatingSlot).where(OperatingSlot.station_id==row.station_id,
                    OperatingSlot.start==t).values(used=OperatingSlot.used-load,solar=OperatingSlot.solar-solar))
                db.execute(delete(OperatingSlot).where(OperatingSlot.station_id==row.station_id,
                    OperatingSlot.start==t,OperatingSlot.used<1e-7))
            db.execute(delete(OperatingReservation).where(OperatingReservation.plan_id==row.id))
        if row.status=="adopted" and row.kind=="retirement":
            db.execute(delete(RetiredSerial).where(RetiredSerial.plan_id==row.id))
        if row.work_order_id and db.get(WorkOrder,row.work_order_id).status not in ("已关闭","已取消"):
            raise HTTPException(409,"请先处理关联工单")
        values["status"]="withdrawn"
    elif body.action=="dispatch":
        if row.work_order_id or row.status not in ("draft","adopted") or not body.owner:
            raise HTTPException(409,"请核对执行负责人和工单状态")
        order=WorkOrder(id="WO-"+uuid4().hex[:18],title=LABELS[row.kind]+" · "+row.title,
                        owner=body.owner,status="待排程",priority="中")
        db.add(order)
        db.flush()
        db.add(WorkOrderWorkflow(work_order_id=order.id,revision=1,details={**default_details(),"requirements":body.note,
            "scenarioSource":{"site":site,"id":ident}}))
        audit(db,user,request,"work_order.create",order.id,order.title,"work_order")
        values["work_order_id"]=order.id
    elif body.action=="finish":
        if row.status!="adopted" or not body.receipt:raise HTTPException(422,"需先采纳，并填写现场凭据编号")
        if row.work_order_id and db.get(WorkOrder,row.work_order_id).status!="已关闭":
            raise HTTPException(409,"请先完成关联工单验收")
        if body.measured is None:raise HTTPException(422,"请填写现场实测值")
        if row.kind=="cold" and (body.temperature is None or body.excursion_minutes is None):
            raise HTTPException(422,"请填写实测交班库温和越界时长")
        if row.kind=="retirement" and (not body.receiver or body.measured<=0):
            raise HTTPException(422,"请登记实际接收方及正的过磅重量")
        receipt=body.model_dump(exclude={"revision","action","owner"})
        if row.kind=="charging":
            receipt["energyDifference"]=round(body.measured-row.result["metrics"][0][1],3)
        if row.kind=="cold":
            receipt["energyDifference"]=round(body.measured-row.result["metrics"][0][1],3)
            receipt["temperatureMet"]=row.inputs["low"]<=body.temperature<=row.inputs["target"] and body.excursion_minutes==0
        if row.kind=="roof":
            receipt["investmentDifference"]=round(body.measured-row.result["rows"][0 if row.result.get("roofOption")=="repair" else 1][1],2)
        if row.kind=="retirement":
            receipt["weightDifference"]=round(body.measured-sum(m["mass"] for m in row.inputs["modules"]),3)
        values.update(status="finished",receipt=receipt)
    change=db.execute(update(ScenarioPlan).where(ScenarioPlan.id==ident,ScenarioPlan.revision==body.revision).values(**values))
    if change.rowcount!=1:
        db.rollback()
        raise HTTPException(409,"状态已被更新，请刷新")
    audit(db,user,request,"scenario."+body.action,ident,body.note,"station_scenario")
    commit(db)
    return {"data":brief(row,site)}

