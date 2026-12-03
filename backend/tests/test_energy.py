import unittest
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.energy_analysis import HEADER, parse_csv
from app.main import app
from app.models import Anomaly, AuditLog, EnergyReading, Mission, User
from app.security import current_user


def sample(phase, start, values, state="normal"):
    return [f"{(start + timedelta(minutes=15*i)).isoformat()},{phase},{v},10,{state}" for i, v in enumerate(values)]


START = datetime(2024, 2, 1, 2, tzinfo=timezone.utc)


def readings(inspect=6):
    lines = [",".join(HEADER)]
    for day in range(3):
        lines.extend(sample("baseline", START + timedelta(days=day), [10] * 8))
    return lines + sample("inspect", START + timedelta(days=3), [inspect] * 8)


class EnergyTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        event.listen(engine, "connect", lambda conn, _: conn.execute("PRAGMA foreign_keys=ON"))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.session = sessionmaker(engine, expire_on_commit=False, autoflush=False)
        with self.session.begin() as db:
            db.add_all([Mission(id="m"+s, name=s, site=s, aircraft="RGB", payload="RGB", status="计划中") for s in ("甲站","乙站")])
            db.add_all([User(id=r, name=r, role=r, email=r+"@test.example", password_hash="test") for r in ("admin","operator","viewer")])
        self.actor = "admin"
        def database():
            with self.session() as db:
                yield db
        def identity():
            with self.session() as db:
                return db.get(User, self.actor)
        app.dependency_overrides.update({get_db:database,current_user:identity})
        self.addCleanup(app.dependency_overrides.clear)
        self.client=TestClient(app)
        self.addCleanup(self.client.close)
        self.base=dict(site="甲站", asset="屋面南组", reference_asset="屋面北组", target="M1", reference="M2",
                       csv="\n".join(readings()), price=.5, cost=20, share=1)

    def post(self, path, values, status=200):
        r=self.client.post("/api/v1/energy/"+path,json=values)
        self.assertEqual(r.status_code,status,r.text)
        return r.json().get("data")

    def detail(self, ident):
        r=self.client.get("/api/v1/energy/cases/"+ident)
        self.assertEqual(r.status_code,200,r.text)
        return r.json()["data"]

    def case(self, **overrides):
        return self.post("cases",{**self.base,**overrides})["id"]

    def assign(self, ident, kind="inspection", revision=1, status=200):
        return self.post("cases/"+ident+"/dispatch",dict(kind=kind,revision=revision,owner="现场执行员",reason="现场复查并记录电流"),status)

    def test_units_dedup_overlap_and_transaction(self):
        ident=self.case()
        c=self.detail(ident)
        self.assertEqual([c["loss"],c["analysis"]["actual"],c["analysis"]["net"]],[32,48,-4])
        self.assertEqual(self.case(csv=self.base["csv"]+"\n"+readings()[-1]),ident)
        self.assertNotEqual(self.case(site="乙站"),ident)
        self.post("cases",{**self.base,"cost":19},409)
        self.post("cases",{**self.base,"asset":"另一台机"},409)
        self.post("cases",{**self.base,"csv":self.base["csv"].replace(",6,10,normal",",5,10,normal")},409)
        with self.session() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(EnergyReading)),128)

    def test_power_and_cumulative_units(self):
        head = ",".join(HEADER)
        csv = "\n".join(readings()).replace("target_kwh,reference_kwh","target_kw,reference_kw")
        power = self.detail(self.case(csv=csv))
        self.assertEqual(power["analysis"]["actual"],12)
        self.assertEqual(power["inputs"]["source"]["unit"],"kW")
        reghead=head.replace("target_kwh,reference_kwh","target_total_kwh,reference_total_kwh")
        raw=[reghead]
        for day in range(4):
            for i in range(9):
                t=(START+timedelta(days=day,minutes=15*i)).isoformat()
                phase="inspect" if day==3 else "baseline"
                raw.append(f"{t},{phase},{day*100+i*(6 if day==3 else 10)},{day*100+i*10},normal")
        cumulative=self.detail(self.case(site="乙站",csv="\n".join(raw)))
        self.assertEqual(cumulative["loss"],32)
        self.assertEqual(cumulative["inputs"]["source"]["unpaired"],4)
        raw=[reghead]+sample("after",START,[1,3,2,4])
        data,source=parse_csv("\n".join(raw),{"after"})
        self.assertEqual([len(data),source["reset"],source["unpaired"]],[2,1,1])

    def test_unstable_reference_and_cross_site_evidence(self):
        lines=readings()
        lines[1:9]=[line.replace("baseline,10,10","baseline,5,10") for line in lines[1:9]]
        case=self.detail(self.case(csv="\n".join(lines)))
        self.assertEqual(case["state"],"insufficient")
        ident=self.case(site="乙站")
        payload=dict(revision=1,kind="inspection",owner="值班员",reason="核对位置和证据",evidence_id="missing")
        self.post("cases/"+ident+"/dispatch",payload,422)

    def test_validation_quality_and_gaps(self):
        for bad in [self.base["csv"].replace("+00:00",""),self.base["csv"].replace(",6,10,",",NaN,10,"),
                    self.base["csv"]+"\n"+readings()[-1].replace(",6,",",4,")]:
            self.post("cases",{**self.base,"csv":bad},422)
        ident=self.case(csv=self.base["csv"].replace("inspect,6,10,normal","inspect,6,10,curtailed"))
        self.assertEqual(self.detail(ident)["analysis"]["excluded"],{"curtailed":8})
        self.assign(ident,status=409)
        rows=readings()[:-8]
        for day in range(4):
            rows.extend(sample("inspect",START+timedelta(days=3+day),[6,6]))
        c=self.detail(self.case(csv="\n".join(rows)))
        self.assertEqual(c["state"],"observe")
        self.assertEqual(c["analysis"]["streak"],2)

    def test_review_and_restore(self):
        ident=self.case()
        self.assign(ident,"cleaning",status=409)
        path="cases/"+ident+"/review"
        self.post(path,dict(revision=1,action="defer",reason="雨后进行复采"))
        self.assertEqual(self.client.get("/api/v1/energy/pending").json()["data"]["count"],0)
        self.post(path,dict(revision=1,action="resume",reason="试洗已完成"),409)
        self.post(path,dict(revision=2,action="resume",reason="试洗已完成"))
        self.post(path,dict(revision=3,action="estimate",reason="试洗记录与实际报价",price=1,cost=6,share=.5))
        self.assertEqual(self.detail(ident)["analysis"]["net"],10)
        oid=self.assign(ident,"cleaning",revision=4)["id"]
        self.assertEqual(self.assign(ident,"cleaning",revision=4)["id"],oid)
        orders=self.client.get("/api/v1/work-orders",params={"site":"甲站"}).json()["data"]
        self.assertEqual([o["id"] for o in orders],[oid])
        self.assertEqual(orders[0]["energySource"]["id"],ident)

    def test_site_grants_and_existing_order_entrypoints(self):
        ident=self.case()
        oid=self.assign(ident)["id"]
        grant=dict(site="甲站",email="operator@test.example",enabled=True)
        self.actor="operator"
        self.assertEqual(self.client.get("/api/v1/energy/cases/"+ident).status_code,404)
        self.assertEqual(self.client.get("/api/v1/work-orders/"+oid).status_code,404)
        self.assertEqual(self.client.get("/api/v1/workspace/search",params={"q":oid}).json()["data"],[])
        self.post("access",grant,403)
        self.actor="admin"
        self.post("access",grant)
        self.actor="operator"
        self.assertEqual(self.detail(ident)["site"],"甲站")
        self.post("cases",{**self.base,"site":"乙站"},404)
        self.actor="admin"
        self.post("access",{**grant,"enabled":False})
        self.actor="operator"
        self.assertEqual(self.client.get("/api/v1/energy/pending").json()["data"]["count"],0)
        self.actor="viewer"
        self.post("cases",self.base,403)

    def test_acceptance_followup_and_negative_delta(self):
        ident=self.case()
        order=self.assign(ident)["id"]
        path="cases/"+ident+"/verify"
        body={"csv":"\n".join([",".join(HEADER)]+sample("after",START+timedelta(days=8),[5]*8)),"actual_cost":10}
        self.post(path,body,409)
        url="/api/v1/work-orders/"+order
        info=self.client.get(url).json()["data"]
        for state in ("已派发","处理中","待验收","已关闭"):
            values=dict(status=state,reviewer="admin",resolution="现场复测并留档",checklist=[{**x,"done":True} for x in info["checklist"]])
            r=self.client.patch(url,json=values)
            self.assertEqual(r.status_code,200,r.text)
        self.post(path,body,422)
        with self.session.begin() as db:
            for log in db.scalars(select(AuditLog).where(AuditLog.resource_id==order)):
                log.created_at=START+timedelta(days=7)
        report=self.post(path,body)
        self.assertEqual([report["delta"],report["net"]],[-8,-14])
        self.assertEqual(self.post(path,body),report)
        self.post(path,{**body,"actual_cost":20},409)
        self.assertEqual(self.client.get("/api/v1/energy/pending").json()["data"]["count"],0)


    def scope_payload(self):
        return dict(revision=1, level="逆变器", basis="据接线表 R-78 核对",
                    coverage=[dict(array="A",whole=False,modules=["07"]),dict(array="B",whole=True,modules=[])])

    def test_matching_evidence_through_dispatch(self):
        ident=self.case()
        path=f"cases/{ident}/"
        with self.session.begin() as db:
            for id,site,array,module,status in [
                ("matched","甲站","A","07","待复核"),("wrong","甲站","A","08","待复核"),
                ("whole","甲站","B","11","待复核"),("rejected","甲站","A","07","已排除"),
                ("foreign","乙站","A","07","待复核")]:
                db.add(Anomaly(id=id,mission_id="m"+site,array_code=array,module_code=module,status=status,
                               type="热异常",severity="高",delta_t=12,confidence=.91,alignment=.95))
        def candidates():
            return {e["id"] for e in self.client.get("/api/v1/energy/"+path+"evidence").json()["data"]}
        self.assertFalse(candidates())
        scope=self.scope_payload()
        self.post(path+"scope",{**scope,"level":"组件"},422)
        self.post(path+"scope",scope)
        self.post(path+"scope",scope,409)
        self.assertEqual(candidates(),{"matched","whole"})
        args=dict(kind="inspection",revision=2,owner="值班员",reason="现场核查温升")
        for bad in ["wrong","rejected","foreign"]:
            self.post(path+"dispatch",{**args,"evidence_id":bad},422)
        self.post(path+"dispatch",{**args,"evidence_id":"matched"})
        self.assertEqual(self.detail(ident)["inputs"]["evidence"]["id"],"matched")
        self.post(path+"scope",{**scope,"revision":3},409)

    def test_evidence_ranking_uses_valid_intervals_before_result_limit(self):
        ident = self.case()
        path = "cases/"+ident+"/"
        self.post(path+"scope", self.scope_payload())
        start = START + timedelta(days=3)
        with self.session.begin() as db:
            for i in range(55):
                stamp = start if i == 0 else start+timedelta(days=i)
                db.add(Anomaly(id="record-"+str(i), mission_id="m甲站", array_code="A", module_code="07",
                    status="已确认", type="热异常", severity="高", delta_t=12, confidence=.9,
                    alignment=.95, detected_at=stamp))
        rows = self.client.get("/api/v1/energy/"+path+"evidence").json()["data"]
        self.assertEqual(len(rows), 50)
        self.assertEqual((rows[0]["id"], rows[0]["windowRelation"]), ("record-0","within"))
        self.assertEqual((rows[1]["id"], rows[1]["windowRelation"]), ("record-1","after"))
        self.post(path+"dispatch", dict(revision=2,owner="巡检员",kind="inspection",reason="现场检查编号",
                                      evidence_id="record-1"))
        self.assertEqual(self.detail(ident)["inputs"]["evidence"], rows[1])

    def test_time_match_preserves_gaps_endpoints_and_utc_offsets(self):
        from types import SimpleNamespace
        from app.energy import evidence_clock, timed_event
        start=START
        clock=evidence_clock(dict(first=start,last=start+timedelta(minutes=45),
            trend=[{"start":start},{"start":start+timedelta(minutes=30)}]))
        event=SimpleNamespace(id="e", mission_id="m", type="影像", array_code="A", module_code="07")
        for minutes, relation, distance in [(-1,"before",60),(0,"within",0),(15,"gap",0),
                (20,"gap",300),(30,"within",0),(59,"gap",840),(60,"after",900)]:
            event.detected_at=(start+timedelta(minutes=minutes)).astimezone(timezone(timedelta(hours=8)))
            row=timed_event(event,clock)
            self.assertEqual((row["windowRelation"],row["offsetSeconds"]),(relation,distance))
        self.assertEqual(timed_event(event,evidence_clock({}))["windowRelation"],"unknown")

    def test_scope_reuse_and_meter_directory(self):
        ident=self.case()
        self.post(f"cases/{ident}/scope",self.scope_payload())
        day=lambda r:r.replace("2024-02-0","2024-03-0")
        nxt=self.case(csv=day(self.base["csv"]))
        def previous(i):
            return self.client.get(f"/api/v1/energy/cases/{i}/previous-scope").json()["data"]
        self.assertEqual(previous(nxt)["level"],"逆变器")
        self.assertIsNone(previous(self.case(site="乙站")))
        def meters():
            return self.client.get("/api/v1/energy/meters",params={"site":"甲站","q":"M"}).json()["data"]
        self.assertEqual([(r["code"],r["diagnosis"]) for r in meters()],[("M1",nxt),("M2",None)])
        self.actor="operator"
        self.assertEqual(meters(),[])
        self.post(f"cases/{nxt}/scope",self.scope_payload(),404)

    def pilot_payload(self,after=8,hour_shift=0):
        csv=readings()+sample("after",START+timedelta(days=4,hours=hour_shift),[after]*8)
        return dict(revision=1,target="P1",reference="M2",location="试洗小区 B-1",basis="同朝向同型组件且遮挡相近，对照区保持原状",csv="\n".join(csv))

    def test_pilot_derived_estimate_and_retries(self):
        ident=self.case()
        path=f"cases/{ident}/"
        payload=self.pilot_payload()
        trial=self.post(path+"pilot",payload)
        self.assertEqual(trial["pairs"],8)
        self.assertAlmostEqual(trial["share"],.5)
        self.assertEqual(self.post(path+"pilot",payload),trial)
        self.post(path+"pilot",{**payload,"location":"其他区"},409)
        review=dict(revision=2,action="estimate",reason="核对光照与污损记录",share_source="pilot",share=1,price=1,cost=5)
        self.post(path+"review",review)
        record=self.detail(ident)
        self.assertEqual(record["analysis"]["net"],11)
        self.assertEqual(record["inputs"]["shareSource"],"pilot")
        self.assertIn("sourceText",record["inputs"]["pilot"])
        self.assertTrue(self.assign(ident,"cleaning",revision=3)["id"])

    def test_pilot_rejects_unmatched_reused_and_stale_inputs(self):
        ident=self.case()
        path=f"cases/{ident}/"
        payload=self.pilot_payload()
        self.post(path+"pilot",{**payload,"target":"M1"},422)
        self.post(path+"pilot",{**payload,"csv":payload["csv"].replace("2024-02-05","2024-02-02")},422)
        self.post(path+"pilot",self.pilot_payload(hour_shift=6),422)
        self.post(path+"pilot",{**payload,"revision":9},409)
        self.assertNotIn("pilot",self.detail(ident)["inputs"])
        self.post(path+"review",dict(revision=1,action="estimate",reason="核对现场数据",share_source="pilot",price=1,cost=5),422)
        trial=self.post(path+"pilot",self.pilot_payload(after=5))
        self.assertEqual(trial["share"],0)
        self.assertLess(trial["afterRatio"],trial["beforeRatio"])
