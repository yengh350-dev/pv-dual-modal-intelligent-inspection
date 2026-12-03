"""Advisory planning with hourly station budgets; no device commands."""
from datetime import datetime, timezone, timedelta
from heapq import heappop, heappush
from typing import Annotated, Literal, Optional

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

Number = Annotated[float, Field(ge=0, le=1e8, allow_inf_nan=False)]
Positive = Annotated[float, Field(gt=0, le=1e8, allow_inf_nan=False)]
Name = Annotated[str, Field(min_length=1, max_length=100)]
Kind = Literal["charging", "cold", "roof", "retirement"]
LABELS = {"charging":"车队充电", "cold":"冷库预冷", "roof":"屋顶改造", "retirement":"退役追溯"}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Slot(Strict):
    pv: Number
    capacity: Number
    price: Number
    export: Number
    defrost: bool = False


class Horizon(Strict):
    start: datetime
    slots: list[Slot] = Field(min_length=1, max_length=24)

    @model_validator(mode="after")
    def absolute_hour(self):
        if self.start.utcoffset() is None or self.start.minute or self.start.second or self.start.microsecond:
            raise ValueError("开始时间须为带时区的整点")
        return self


class Vehicle(Strict):
    vehicle: Name
    charger: Name
    arrival: int = Field(ge=0, lt=24)
    departure: int = Field(gt=0, le=24)
    demand: Positive
    power: Positive


class Fleet(Horizon):
    vehicles: list[Vehicle] = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def check_reservations(self):
        names, occupied = set(), set()
        for v in self.vehicles:
            if v.vehicle in names or not v.arrival < v.departure <= len(self.slots):
                raise ValueError("车辆不得重复，到离站时间须在所填时段内")
            names.add(v.vehicle)
            for h in range(v.arrival, v.departure):
                if (v.charger,h) in occupied:
                    raise ValueError("同桩预约时段重叠，请调整车辆或桩位")
                occupied.add((v.charger,h))
        return self


class Cold(Horizon):
    room: Name
    initial: float = Field(ge=-80, le=60)
    low: float = Field(ge=-80, le=60)
    high: float = Field(ge=-80, le=60)
    target: float = Field(ge=-80, le=60)
    warming: Number
    cooling: Positive
    power: Positive
    min_run: int = Field(ge=1, le=8)
    sensor_ok: bool

    @model_validator(mode="after")
    def bounds(self):
        if not self.low <= self.target <= self.high or self.low >= self.high:
            raise ValueError("交班目标须在批准的库温范围内")
        return self


class Roof(Strict):
    zone: Name
    area: Positive
    usable: float = Field(gt=0, le=1)
    density: Positive
    yield_kwh: Positive
    own_share: float = Field(ge=0, le=1)
    buy: Number
    sell: Number
    repair: Number
    solar_cost: Number
    downtime: Number
    annual_om: Number
    years: int = Field(ge=1, le=40)
    rate: float = Field(ge=0, le=1)
    structure: str = Field(default="", max_length=160)
    fire: str = Field(default="", max_length=160)
    waterproof: str = Field(default="", max_length=160)


class Module(Strict):
    serial: Name
    location: Name
    mass: Positive
    power_pct: Optional[float] = Field(None, ge=0, le=150)
    insulation: Literal["pass","fail","unknown"]
    damage: bool


class Retirement(Strict):
    destination: Name
    threshold: float = Field(gt=0, le=100)
    modules: list[Module] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def no_duplicates(self):
        if len({m.serial for m in self.modules}) != len(self.modules):
            raise ValueError("批内组件序列号重复")
        return self


def moments(plan):
    return [(plan.start.astimezone(timezone.utc)+timedelta(hours=i)).isoformat() for i in range(len(plan.slots))]


def available(plan, reserved):
    out = []
    for t, slot in zip(moments(plan), plan.slots):
        claim = reserved.get(t)
        if claim and (abs(slot.capacity-claim.capacity)>1e-6 or abs(slot.pv-claim.pv)>1e-6):
            raise HTTPException(409,"该整点已有已采纳计划，光伏预测和场站可用容量须与其一致")
        out.append((max(0,slot.capacity-(claim.used if claim else 0)),max(0,slot.pv-(claim.solar if claim else 0))))
    return out


def use_slot(load, slot, free_pv):
    # Cover local load from PV first. Value forgone export along with purchased electricity.
    solar = min(load, free_pv)
    return solar, solar*slot.export + (load-solar)*slot.price


def fleet(plan, limits):
    """Minimum-cost maximum flow. Negative reverse edges allow reassignment across slots."""
    n, h = len(plan.vehicles), len(plan.slots)
    source, sink = n+h, n+h+1
    graph = [[] for _ in range(sink+1)]
    def edge(a,b,cap,cost):
        f=[b,len(graph[b]),cap,cost]
        graph[a].append(f)
        graph[b].append([a,len(graph[a])-1,0.,-cost])
        return f
    vehicle_edges = []
    for i,v in enumerate(plan.vehicles):
        edge(source,i,v.demand,0.)
        vehicle_edges.append([(j,edge(i,n+j,v.power,0.)) for j in range(v.arrival,v.departure)])
    for j,(cap,pv) in enumerate(limits):
        s=plan.slots[j]
        if s.export>s.price:
            raise HTTPException(422,"当前充电模型按光伏自用优先估算，需采用上网边际价值不高于购电价的时段")
        solar=min(cap,pv)
        edge(n+j,sink,solar,s.export)
        edge(n+j,sink,cap-solar,s.price)
    potential=[0.] * len(graph)
    while True:
        dist=[float("inf")] * len(graph)
        parent=[None]*len(graph)
        dist[source]=0.
        queue=[(0.,source)]
        while queue:
            d,a=heappop(queue)
            if d>dist[a]+1e-10:
                continue
            for k,(b,rev,cap,cost) in enumerate(graph[a]):
                if cap<=1e-8:
                    continue
                nd=d+max(0.,cost+potential[a]-potential[b])
                if nd < dist[b]-1e-10:
                    dist[b]=nd
                    parent[b]=(a,k)
                    heappush(queue,(nd,b))
        if parent[sink] is None:
            break
        for i,d in enumerate(dist):
            if d<float("inf"):
                potential[i]+=d
        path=[]
        b=sink
        while b!=source:
            a,k=parent[b]
            path.append((a,k))
            b=a
        amount=min(graph[a][k][2] for a,k in path)
        for a,k in path:
            b,rev,cap,cost=graph[a][k]
            graph[a][k][2]-=amount
            graph[b][rev][2]+=amount
    totals=[0.]*h
    rows, shortage=[],0.
    for v,links in zip(plan.vehicles,vehicle_edges):
        schedule={str(j+1):round(v.power-e[2],6) for j,e in links if v.power-e[2]>1e-8}
        for j,e in links:
            totals[j]+=v.power-e[2]
        deficit=max(0.,v.demand-sum(v.power-e[2] for j,e in links))
        shortage+=deficit
        rows.append([v.vehicle,v.charger,"、".join(f"{k}时段 {x:g}" for k,x in schedule.items()) or "—",round(deficit,3)])
    claims, cost = [],0.
    for j,load in enumerate(totals):
        solar, fee=use_slot(load,plan.slots[j],limits[j][1])
        cost+=fee
        claims.append([load,solar])
    return dict(ready=shortage<1e-6, conclusion="可提交车队调度员采纳" if shortage<1e-6 else "离站前可供电量不足，请调整班次或容量",
        metrics=[["计划供电",round(sum(totals),3),"kWh"],["离站缺口",round(shortage,3),"kWh"],["窗口用电成本",round(cost,2),"元"]],
        columns=["车辆","预约桩","分时供电（kWh）","缺口（kWh）"], rows=rows, claims=claims)


def cold(plan, limits):
    # With constant calibrated temperature change, hour and total run hours uniquely determine model temperature.
    def temperature(hours,on_hours):
        return plan.initial + hours*plan.warming - on_hours*plan.cooling
    states={(0,0):(0.,[])}
    if not plan.sensor_ok or not plan.low<=plan.initial<=plan.high:
        states={}
    for i,slot in enumerate(plan.slots):
        next_states={}
        for (total,run),(cost,schedule) in states.items():
            for on in (0,1):
                if on and (slot.defrost or limits[i][0]+1e-8<plan.power) or not on and 0<run<plan.min_run:
                    continue
                count=total+on
                temp=temperature(i+1,count)
                if not plan.low-1e-8<=temp<=plan.high+1e-8:
                    continue
                _,fee=use_slot(plan.power*on,slot,limits[i][1])
                key=(count,min(plan.min_run,run+1) if on else 0)
                if key not in next_states or cost+fee<next_states[key][0]:
                    next_states[key]=(cost+fee,schedule+[on])
        states=next_states
    feasible=[v for (cnt,run),v in states.items() if temperature(len(plan.slots),cnt)<=plan.target+1e-8 and run in (0,plan.min_run)]
    if not feasible:
        return dict(ready=False,conclusion="温度探头待核实" if not plan.sensor_ok else "当前温控、除霜或功率约束下无可行班次",metrics=[],columns=[],rows=[],claims=[])
    cost,schedule=min(feasible,key=lambda v:v[0])
    rows,claims,count=[],[],0
    for i,on in enumerate(schedule):
        count+=on
        load=on*plan.power
        solar,_=use_slot(load,plan.slots[i],limits[i][1])
        rows.append([i+1,"制冷" if on else "除霜" if plan.slots[i].defrost else "待机",round(temperature(i+1,count),2),round(load,3)])
        claims.append([load,solar])
    return dict(ready=True,conclusion="可提交制冷班长复核排班",metrics=[["用电量",round(count*plan.power,2),"kWh"],["预计交班库温",round(temperature(len(schedule),count),2),"°C"],["窗口用电成本",round(cost,2),"元"]],columns=["时段","建议","预测末端库温（°C）","负荷（kW）"],rows=rows,claims=claims)


def roof(p):
    kw=p.area*p.usable*p.density
    annual=kw*p.yield_kwh
    net=annual*(p.buy*p.own_share + p.sell*(1-p.own_share))-p.annual_om
    capex=p.solar_cost*kw
    factor=sum((1+p.rate)**(-i) for i in range(1,p.years+1))
    base=p.repair+p.downtime
    missing=[label for label,v in [("结构",p.structure),("消防",p.fire),("防水",p.waterproof)] if not v]
    return dict(ready=not missing,conclusion="待提交专业签审资料："+ "、".join(missing) if missing else "已登记签审依据，可提交业主比选",
        metrics=[["可布置容量",round(kw,2),"kWp"],["年发电估算",round(annual,1),"kWh"],["增设光伏净现值",round(net*factor-capex,2),"元"]],
        columns=["方案","一次投入含停产（元）","年增量现金流（元）","测算期净现值（元）"],
        rows=[["仅翻修",round(base,2),0,round(-base,2)],["翻修并增设光伏",round(base+capex,2),round(net,2),round(net*factor-base-capex,2)]],claims=[])


def retirement(p):
    rows=[]
    pending=0
    for m in p.modules:
        if m.damage or m.insulation=="fail":
            grade="隔离，转专业回收评估"
        elif m.power_pct is None or m.insulation=="unknown":
            grade="待补测"
            pending+=1
        elif m.power_pct < p.threshold:
            grade="专业回收评估"
        else:
            grade="待专业复用鉴定"
        rows.append([m.serial,m.location,grade,round(m.mass,3)])
    return dict(ready=pending==0, conclusion="补齐缺失检测后交接" if pending else "分选清单已就绪，待核对接收方",
        metrics=[["组件数",len(rows),"块"],["登记总重",round(sum(m.mass for m in p.modules),3),"kg"],["待补测",pending,"块"]],
        columns=["序列号","拆卸位置","分选建议","质量（kg）"],rows=rows,claims=[])

