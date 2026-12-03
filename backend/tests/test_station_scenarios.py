import itertools
import random
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models import Mission, User, OperatingSlot
from app.scene_planning import Cold, Fleet, available, cold, fleet
from app.security import current_user

START="2032-04-12T10:00:00+08:00"


def slot(cap=10, pv=8, price=.9):
    return dict(capacity=cap,pv=pv,price=price,export=.3)


def vehicle(name,departure,demand):
    return dict(vehicle=name,charger=name,arrival=0,departure=departure,demand=demand,power=10)


def fleet_input():
    return dict(start=START,slots=[slot(),slot()],vehicles=[vehicle("v1",2,16)])


def cold_input():
    return dict(start=START,slots=[slot(),slot()],room="库1",initial=3,low=1,high=5,target=3,
                warming=1,cooling=2,power=3,min_run=1,sensor_ok=True)


def lot():
    return dict(destination="接收方",threshold=80,modules=[
        dict(serial="PV001",location="A/1",mass=23,power_pct=86,insulation="pass",damage=False),
        dict(serial="PV002",location="A/2",mass=24,power_pct=72,insulation="fail",damage=True)])


def roof_input():
    return dict(zone="屋面B",area=1000,usable=.5,density=.2,yield_kwh=1000,own_share=.5,
                buy=1,sell=.4,repair=20000,solar_cost=2000,downtime=10000,annual_om=10000,years=5,
                rate=0,structure="S-1",fire="F-1",waterproof="W-1")


class Algorithms(unittest.TestCase):
    def test_fleet_matches_exhaustive_integer_optimum(self):
        rng=random.Random(123)
        for _ in range(18):
            vals=dict(start=START,slots=[slot(2,rng.randrange(3),x) for x in [1.1,.7,1]],
                      vehicles=[dict(vehicle="a",charger="1",arrival=0,departure=2,demand=rng.randrange(1,4),power=2),
                                dict(vehicle="b",charger="2",arrival=1,departure=3,demand=rng.randrange(1,4),power=2)])
            model=Fleet(**vals);result=fleet(model,available(model,{}))
            solutions=[]
            for x,y,z,w in itertools.product(range(3),repeat=4):
                if x+y>model.vehicles[0].demand or z+w>model.vehicles[1].demand or y+z>2:continue
                loads=[x,y+z,w]
                fee=sum(min(l,s.pv)*s.export+max(l-s.pv,0)*s.price for l,s in zip(loads,model.slots))
                solutions.append((-sum(loads),round(fee,2)))
            self.assertEqual((-result["metrics"][0][1],result["metrics"][2][1]),min(solutions))

    def test_deadline_and_charge_overlap(self):
        model=Fleet(**{**fleet_input(),"vehicles":[vehicle("a",1,15),vehicle("b",2,5)]})
        self.assertEqual(fleet(model,available(model,{}))["metrics"][1][1],5)
        with self.assertRaises(ValueError):
            Fleet(**{**fleet_input(),"vehicles":[vehicle("a",2,3),{**vehicle("b",2,3),"charger":"a"}]})

    def test_cold_optimum_and_sensor_defrost_gates(self):
        m=Cold(**{**cold_input(),"slots":[slot(pv=0,price=1),slot(pv=10,price=1)]})
        r=cold(m,available(m,{}));self.assertTrue(r["ready"])
        self.assertEqual([v[1] for v in r["rows"]],["待机","制冷"])
        for replacement in [dict(sensor_ok=False),dict(slots=[{**slot(),"defrost":True}]*2),dict(low=2,high=3,min_run=2)]:
            m=Cold(**{**cold_input(),**replacement})
            self.assertFalse(cold(m,available(m,{}))["ready"])


class StationScenarios(unittest.TestCase):
    def setUp(self):
        engine=create_engine("sqlite://",connect_args={"check_same_thread":False},poolclass=StaticPool)
        event.listen(engine,"connect",lambda c,_:c.execute("PRAGMA foreign_keys=ON"))
        Base.metadata.create_all(engine)
        self.session=sessionmaker(engine,autoflush=False,expire_on_commit=False)
        with self.session.begin() as db:
            for k in ("admin","operator","viewer"):
                db.add(User(id=k,name=k,role=k,email=k+"@test.example",password_hash="unused"))
            for site in ("甲站","乙站"):
                db.add(Mission(id=site,name=site,site=site,aircraft="test",payload="RGB",status="计划中"))
        self.actor="admin"
        def db_dep():
            with self.session() as db:yield db
        def identity():
            with self.session() as db:return db.get(User,self.actor)
        app.dependency_overrides.update({get_db:db_dep,current_user:identity})
        self.client=TestClient(app)
        self.addCleanup(engine.dispose);self.addCleanup(app.dependency_overrides.clear);self.addCleanup(self.client.close)

    def post(self,path,data,status=200):
        r=self.client.post("/api/v1/"+path,json=data)
        self.assertEqual(r.status_code,status,r.text)
        return r.json().get("data")

    def enable(self,k,site="甲站",enabled=True):
        self.post("scenarios/station",dict(site=site,kind=k,enabled=enabled))

    def create(self,k,inputs,site="甲站",key=None,status=200,**extra):
        return self.post("scenarios/plans",dict(site=site,kind=k,title="现场方案",inputs=inputs,request_key=key or str(uuid4()),**extra),status)

    def act(self,p,a,status=200,**extra):
        return self.post("scenarios/plans/"+p["id"]+"/actions",dict(action=a,revision=p["revision"],note="现场核对后记录",**extra),status)

    def get(self,p):
        return self.client.get("/api/v1/scenarios/plans/"+p["id"]).json()["data"]

    def test_shared_allocation_and_rollback(self):
        self.enable("charging");self.enable("cold")
        v=self.create("charging",fleet_input())
        c=self.create("cold",cold_input())
        self.act(v,"adopt")
        self.act(c,"adopt",409)
        changed=self.create("cold",cold_input())
        self.assertFalse(changed["ready"])
        with self.session() as db:
            rows=db.scalars(select(OperatingSlot)).all()
            self.assertEqual(sum(i.used for i in rows),16)
            self.assertEqual(sum(i.solar for i in rows),16)
        self.assertEqual(self.get(c)["status"],"draft")

    def test_withdrawn_future_plan_releases_station_and_charger(self):
        self.enable("charging")
        a=self.act(self.create("charging",fleet_input()),"adopt")
        self.act(a,"withdraw")
        b=self.create("charging",fleet_input())
        self.assertTrue(b["ready"])
        self.assertEqual(self.act(b,"adopt")["status"],"adopted")

    def test_shadowed_charger_and_room(self):
        self.enable("charging");v={**fleet_input(),"vehicles":[vehicle("a",2,1)]}
        a=self.create("charging",v);self.act(a,"adopt")
        b=self.create("charging",v);self.act(b,"adopt",409)

    def test_capabilities_idempotency_and_site_permissions(self):
        self.enable("roof"); key=str(uuid4());a=self.create("roof",roof_input(),key=key)
        self.assertEqual(a["id"],self.create("roof",roof_input(),key=key)["id"])
        self.create("roof",{**roof_input(),"area":1200},key=key,status=409)
        self.enable("roof",enabled=False);self.act(a,"adopt",409)
        self.enable("roof");self.act(a,"adopt",422);self.act(a,"adopt",roof_option="repair");self.act(a,"adopt",409)
        self.actor="operator"
        self.assertEqual(self.client.get("/api/v1/scenarios/plans/"+a["id"]).status_code,404)
        self.assertEqual(self.client.get("/api/v1/scenarios/pending").json()["data"]["count"],0)
        self.actor="admin";self.post("energy/access",dict(site="甲站",email="viewer@test.example"))
        self.actor="viewer";self.assertEqual(self.get(a)["site"],"甲站")
        self.create("roof",roof_input(),status=403)

    def test_roof_comparison_gate_and_work_order(self):
        self.enable("roof");p=self.create("roof",{**roof_input(),"fire":""})
        self.assertEqual(self.get(p)["result"]["metrics"][-1][1],100000)
        self.act(p,"adopt",409);p=self.act(p,"dispatch",owner="工程师")
        order=self.client.get("/api/v1/work-orders/"+p["order"]).json()["data"]
        self.assertEqual(order["scenarioSource"],{"site":"甲站","id":p["id"]})
        self.assertIn(order["id"],[x["id"] for x in self.client.get("/api/v1/work-orders",params={"site":"甲站"}).json()["data"]])
        self.actor="operator"
        self.assertEqual(self.client.get("/api/v1/work-orders/"+p["order"]).status_code,404)

    def test_retired_serial_and_receipt(self):
        self.enable("retirement");a=self.create("retirement",lot());a=self.act(a,"adopt")
        b=self.create("retirement",lot());self.act(b,"adopt",409)
        self.act(a,"finish",422,receipt="receipt",measured=47)
        a=self.act(a,"finish",receipt="RCPT-01",receiver="接收单位",measured=46.8)
        self.assertEqual(self.get(a)["receipt"]["weightDifference"],-.2)
        trace=self.client.get("/api/v1/scenarios/trace",params={"site":"甲站","serial":"PV002"}).json()["data"]
        self.assertIn("隔离",trace["grade"])
        self.assertEqual(trace["receipt"]["receipt"],"RCPT-01")
        self.enable("retirement",site="乙站")
        b=self.create("retirement",lot(),site="乙站")
        self.assertEqual(self.act(b,"adopt")["status"],"adopted")

