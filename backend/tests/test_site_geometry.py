import copy
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models import Mission, User
from app.security import current_user
from app.site_geometry import SiteGeometry, Survey
from app.spatial import PanelRef, panel_snapshot


def coord(x, y, z=None):
    return [121+x/96000, 31+y/111000] + ([] if z is None else [z])


def polygon(key, kind, pts, **props):
    return dict(type="Feature", id=key, properties=dict(kind=kind, **props),
                geometry=dict(type="Polygon", coordinates=[pts+[pts[0]]]))


def rect(key, kind, x, y, w, h, z=None, **props):
    return polygon(key, kind, [coord(x,y,z),coord(x+w,y,z),coord(x+w,y+h,z),coord(x,y+h,z)], **props)


def document():
    return dict(type="FeatureCollection", survey=dict(site="场站A", source="现场测量记录", kind="survey",
                surveyedOn="2025-01-01", datum="WGS84", heightDatum="ellipsoid_m", horizontalErrorM=.05,
                verticalErrorM=.1), features=[rect("边界","boundary",0,0,30,20),
                rect("A","panel",4,4,2,2,10,row="R",position=1),
                rect("B","panel",16,4,2,2,11,row="R",position=2)])


class GeometryTests(unittest.TestCase):
    def geometry(self, doc):
        return SiteGeometry(Survey.model_validate(doc))

    def test_position_ranges_and_adjacent_uncertainty(self):
        doc=document()
        doc["features"].append(rect("C","panel",6.1,4,2,2,10,row="R",position=3))
        g=self.geometry(doc)
        self.assertEqual(g.locate(*coord(5,5), .1)["status"],"interior")
        shared=g.locate(*coord(6.05,5),.08)
        self.assertEqual(shared["status"],"ambiguous")
        self.assertEqual(shared["candidates"],["A","C"])
        self.assertEqual(g.locate(*coord(29,9),.1)["status"],"outside")
        self.assertEqual(g.locate(-59,-31,.1)["status"],"outside")
        self.assertEqual(g.locate(*coord(5,5),1.2)["status"],"ambiguous")

    def test_segment_crossing_and_missing_ground(self):
        doc=document()
        doc["features"].append(rect("临时围挡","exclusion",10,4,1,3))
        g=self.geometry(doc)
        m=g.plan(["A","B"],10,1)
        self.assertIn("临时围挡",m["issues"][0]["message"])
        self.assertEqual(m["terrainMissing"],[1])
        self.assertLess(abs(m["horizontalM"]-12),.15)
        self.assertGreater(m["spatialM"],m["horizontalM"])
        self.assertIsNone(m["minSampledClearanceM"])

    def test_crossing_concave_site_boundary(self):
        doc=document()
        doc["features"][0]=polygon("边界","boundary",[coord(x,y) for x,y in [(0,0),(30,0),(30,20),(13,20),(13,3),(10,3),(10,20),(0,20)]])
        g=self.geometry(doc)
        self.assertIn("场界",g.plan(["A","B"],10,.2)["issues"][0]["message"])

    def test_terrain_slope_mesh_continuity_and_gap(self):
        doc=document()
        doc["features"] += [polygon("地1","terrain",[coord(0,0,18),coord(30,0,21),coord(30,20,21)]),
                            polygon("地2","terrain",[coord(0,0,18),coord(30,20,21),coord(0,20,18)])]
        g=self.geometry(doc)
        m=g.plan(["A","B"],10,.1,5)
        self.assertEqual(m["terrainMissing"],[])
        self.assertAlmostEqual(m["minSampledClearanceM"],1.3,places=1)
        self.assertIn("地形净空",m["issues"][0]["message"])
        self.assertEqual(g.plan(["A","B"],20,.1,5)["issues"],[])
        del doc["features"][-1]
        partial=self.geometry(doc).plan(["A","B"],20,.1,5)
        self.assertEqual(partial["terrainMissing"],[1])

    def test_no_fabricated_elevation_or_accuracy(self):
        doc=document()
        doc["features"][1]=rect("A","panel",4,4,2,2,row="R",position=1)
        m=self.geometry(doc).plan(["A","B"],10,.1)
        self.assertIsNone(m["spatialM"])
        self.assertIsNone(m["points"][0]["height"])
        doc["features"][2]["properties"]["record"]=dict(source="现场补测",surveyedOn="2025-02-02",horizontalErrorM=1.1)
        g=self.geometry(doc)
        self.assertEqual(g.horizontal_error,1.1)
        self.assertIsNone(g.vertical_error)
        self.assertEqual(g.locate(*coord(5,5),.1)["status"],"interior")
        self.assertEqual(g.locate(*coord(17,5),.1)["status"],"ambiguous")

    def test_precision_of_remote_object_does_not_expand_local_boundary(self):
        doc=document()
        other=rect("远端标志","panel",24,14,2,2,10,row="S",position=1)
        other["properties"]["record"]=dict(source="现场初测",surveyedOn="2025-02-01",horizontalErrorM=12)
        doc["features"].append(other)
        m=self.geometry(doc).plan(["A","B"],10,1)
        self.assertEqual(m["issues"],[])
        self.assertAlmostEqual(m["marginM"],1.1)

    def test_nearby_zone_uses_its_own_error_and_endpoint_error(self):
        doc=document()
        zone=rect("围栏","exclusion",10,8.5,2,2)
        zone["properties"]["record"]=dict(source="围栏复测",surveyedOn="2025-02-01",horizontalErrorM=3)
        doc["features"].append(zone)
        m=self.geometry(doc).plan(["A","B"],10,1)
        self.assertIn("围栏",m["issues"][0]["message"])
        self.assertAlmostEqual(m["marginM"],4.05)

    def test_invalid_features_fail_import(self):
        for case in ("swapped","height","duplicate","unclosed","self_crossing","far","bad_number","slot"):
            doc=document()
            f=doc["features"][1]
            v=f["geometry"]["coordinates"][0]
            if case=="swapped": v[1][:2]=[31,121]
            elif case=="height": doc["survey"]["heightDatum"]="unknown"
            elif case=="duplicate": f["id"]="B"
            elif case=="unclosed": v[-1]=v[1]
            elif case=="self_crossing": v[1],v[2]=v[2],v[1]
            elif case=="far": v[1][:2]=[-59,-31]
            elif case=="bad_number": v[1][0]="121.5"
            else: f["properties"]["position"]=2
            with self.subTest(case=case),self.assertRaises(ValueError):
                self.geometry(doc)


class SpatialApiTests(unittest.TestCase):
    def setUp(self):
        self.engine=create_engine("sqlite://",connect_args={"check_same_thread":False},poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db=Session(self.engine)
        self.user=User(id="survey-admin",name="工程师",email="eng@example.com",password_hash="test",role="admin")
        self.db.add(self.user)
        for key,site in [("m1","场站A"),("m2","场站A"),("m3","场站B")]:
            self.db.add(Mission(id=key,site=site,name=key,aircraft="测试机",payload="RGB",status="计划中"))
        self.db.commit()
        app.dependency_overrides[get_db]=lambda:self.db
        app.dependency_overrides[current_user]=lambda:self.user
        self.client=TestClient(app)
        self.url="/api/v1/missions/m1/spatial"

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()
        self.db.close()
        self.engine.dispose()

    def post(self,url,payload,status=200):
        response=self.client.post(url,json=payload)
        self.assertEqual(response.status_code,status,response.text)
        return response.json().get("data")

    def test_field_change_carries_stops_pins_history_and_checks_stale_edits(self):
        self.post(self.url+"/surveys",dict(baseRevision=0,document=document()),201)
        data=dict(surveyRevision=1,baseRevision=0,stops=["A","B"],panelOffsetM=8,lateralMarginM=1)
        self.post(self.url+"/route",data)
        patch=dict(baseRevision=1,featureId="施工",feature=rect("施工","exclusion",9,4,2,2),
                   note="施工围挡进场",record=dict(source="现场踏勘",surveyedOn="2025-02-01",horizontalErrorM=.2))
        self.post(self.url+"/changes",patch,201)
        self.post(self.url+"/changes",patch,409)
        self.post(self.url+"/route",dict(data,baseRevision=1),409)
        old=self.client.get(self.url).json()["data"]
        self.assertEqual((old["surveyRevision"],old["latestSurvey"]),(1,2))
        new=self.client.get(self.url+"?revision=2").json()["data"]
        self.assertEqual(new["carriedRoute"]["stops"],["A","B"])
        self.assertIn("施工围挡进场",new["revisionNote"])
        revised=self.post(self.url+"/route",dict(data,surveyRevision=2,baseRevision=1))
        archived = self.client.get(self.url+"/archive/1").json()["data"]
        self.assertEqual(archived["surveyRevision"],1)
        self.assertEqual(archived["plan"]["metrics"]["issues"],[])
        self.assertEqual(len(archived["document"]["features"]),3)
        self.assertEqual(self.client.get(self.url+"/versions").json()["data"],dict(latestSurvey=2,routeRevision=2))
        self.assertEqual(len(revised["plan"]["metrics"]["issues"]),1)
        self.assertEqual(self.client.get(self.url.replace("m1","m2")).json()["data"]["latestSurvey"],2)
        self.assertEqual(self.client.get(self.url.replace("m1","m3")).json()["data"]["latestSurvey"],0)
        self.post(self.url+"/changes",dict(patch,feature=None,baseRevision=2,note="施工已清场"),201)
        self.assertEqual(len(self.client.get(self.url+"/document?revision=3").json()["data"]["features"]),3)
        self.assertEqual(len(self.client.get(self.url+"/document?revision=2").json()["data"]["features"]),4)

    def test_preview_is_read_only_and_list_distinguishes_stale_plans(self):
        self.post(self.url+"/surveys",dict(baseRevision=0,document=document()),201)
        data=dict(surveyRevision=1,baseRevision=0,stops=["A","B"],panelOffsetM=8,lateralMarginM=1)
        trial=self.post(self.url+"/preview",data)
        self.assertEqual(self.client.get(self.url+"/versions").json()["data"]["routeRevision"],0)
        self.assertEqual(self.post(self.url+"/route",data)["plan"],trial)
        self.post(self.url+"/surveys",dict(baseRevision=1,document=document()),201)
        self.post(self.url+"/preview",dict(data,baseRevision=1),409)
        missions={r["id"]:r for r in self.client.get("/api/v1/missions").json()["data"]}
        self.assertEqual((missions["m1"]["routeSurveyRevision"],missions["m1"]["surveyRevision"]),(1,2))
        self.assertIsNone(missions["m2"]["routeSurveyRevision"])
        self.assertEqual(missions["m3"]["surveyRevision"],0)

    def test_visit_history_is_scoped_to_panel_and_route_revision(self):
        self.post(self.url+"/surveys",dict(baseRevision=0,document=document()),201)
        data=dict(surveyRevision=1,baseRevision=0,stops=["A","B"],panelOffsetM=8,lateralMarginM=1)
        self.post(self.url+"/route",data)
        visits=self.url+"/archive/1/visits"
        body=dict(panelId="A",baseRevision=0,outcome="需复查",note="现场标识遮挡")
        self.post(visits,dict(body,panelId="边界"),422)
        self.post(visits,body,201)
        self.post(visits,body,409)
        self.post(visits,dict(body,baseRevision=1,outcome="已到场核对",note="核对现场铭牌"),201)
        history=self.client.get(visits).json()["data"]
        self.assertEqual([v["revision"] for v in history],[1,2])
        self.assertEqual(history[-1]["author"],"工程师")
        self.post(self.url+"/route",dict(data,baseRevision=1))
        self.assertEqual(self.client.get(self.url+"/archive/2/visits").json()["data"],[])
        self.assertEqual(self.client.get(self.url+"/archive/1").json()["data"]["fieldVisits"],history)
        self.user.role="viewer"
        self.post(visits,dict(body,baseRevision=2),403)

    def test_permission_site_and_snapshot(self):
        payload=dict(baseRevision=0,document=document())
        self.post(self.url.replace("m1","m3")+"/surveys",payload,422)
        self.user.role="viewer"
        self.post(self.url+"/surveys",payload,403)
        self.user.role="operator"
        self.post(self.url+"/surveys",payload,201)
        ref=PanelRef(surveyRevision=1,panelId="A")
        snap=panel_snapshot(self.db,"m1",ref)
        self.assertEqual(snap["position"],1)
        wrong=copy.deepcopy(payload)
        wrong["baseRevision"]=1
        wrong["document"]["survey"]["kind"]="example"
        self.post(self.url+"/surveys",wrong,422)
        wrong["baseRevision"]=0
        wrong["document"]["survey"]["site"]="场站B"
        self.post(self.url.replace("m1","m3")+"/surveys",wrong,201)
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            panel_snapshot(self.db,"m3",ref)

