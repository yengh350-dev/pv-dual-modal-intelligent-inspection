"""Survey geometry for a single PV site. Horizontal calculations use a local WGS84 plane."""
import math
from datetime import date
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field
from shapely.geometry import LineString, Point, Polygon, box
from shapely.strtree import STRtree



class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


class Metadata(Contract):
    site: str = Field(min_length=1, max_length=120)
    source: str = Field(min_length=2, max_length=240)
    surveyedOn: date
    kind: Literal["survey", "example"]
    datum: Literal["WGS84"]
    heightDatum: Literal["ellipsoid_m", "unknown"]
    horizontalErrorM: float = Field(gt=0, le=100)
    verticalErrorM: Optional[float] = Field(None, gt=0, le=100)


class FieldRecord(Contract):
    source: str = Field(min_length=2, max_length=240)
    surveyedOn: date
    horizontalErrorM: float = Field(gt=0, le=100)
    verticalErrorM: Optional[float] = Field(None, gt=0, le=100)


class Properties(Contract):
    kind: Literal["boundary", "panel", "exclusion", "waypoint", "terrain"]
    record: Optional[FieldRecord] = None
    row: Optional[str] = Field(None, min_length=1, max_length=64)
    position: Optional[int] = Field(None, ge=1, le=1000000)


class Geometry(Contract):
    type: Literal["Point", "Polygon"]
    coordinates: list


class Feature(Contract):
    type: Literal["Feature"]
    id: str = Field(min_length=1, max_length=64)
    properties: Properties
    geometry: Geometry


class Survey(Contract):
    type: Literal["FeatureCollection"]
    survey: Metadata
    features: List[Feature] = Field(min_length=2, max_length=5000)


def coordinate(values, height_datum):
    if not isinstance(values, list) or len(values) not in (2, 3) or any(
        type(v) not in (int, float) or abs(v) > 1e7 or not math.isfinite(v) for v in values
    ):
        raise ValueError("坐标必须是有限数值 [经度, 纬度] 或 [经度, 纬度, 椭球高米]")
    lon, lat = values[:2]
    if not -180 <= lon <= 180 or not -89 <= lat <= 89:
        raise ValueError("经纬度超出支持范围，请检查经纬顺序及坐标系")
    if len(values) == 3 and (height_datum != "ellipsoid_m" or not -1000 <= values[2] <= 10000):
        raise ValueError("有高程的坐标须声明 WGS84 椭球高，并使用米")
    return values


def ecef(lon, lat):
    # Footprints are projected at h=0 so horizontal co-location is independent of altitude.
    lon, lat = math.radians(lon), math.radians(lat)
    n = 6378137 / math.sqrt(1 - 0.0066943799901413165 * math.sin(lat) ** 2)
    return (n * math.cos(lat) * math.cos(lon), n * math.cos(lat) * math.sin(lon),
            n * (1 - 0.0066943799901413165) * math.sin(lat))


class SiteGeometry:
    def __init__(self, survey):
        self.meta = survey.survey
        if self.meta.surveyedOn > date.today():
            raise ValueError("测绘日期不能晚于今天")
        if self.meta.heightDatum == "unknown" and self.meta.verticalErrorM is not None:
            raise ValueError("高程基准未知时请留空垂直误差")
        boundaries = [f for f in survey.features if f.properties.kind == "boundary"]
        if len(boundaries) != 1:
            raise ValueError("每个场站分区须有且仅有一个场界 Polygon")
        self.boundary_id = boundaries[0].id
        self.origin = self.vertices(boundaries[0])[0][:2]
        self.xyz0 = ecef(*self.origin)
        self.lon, self.lat = map(math.radians, self.origin)
        self.items, self.shapes, self.panels, self.exclusions = {}, {}, [], []
        self.terrain = []
        self.horizontal_error = self.meta.horizontalErrorM
        self.vertical_error = self.meta.verticalErrorM
        slots = set()
        for feature in survey.features:
            key, props = feature.id, feature.properties
            if props.record:
                if props.record.surveyedOn > date.today():
                    raise ValueError(key + " 现场记录日期不能晚于今天")
                self.horizontal_error = max(self.horizontal_error, props.record.horizontalErrorM)
                if any(len(v) == 3 for v in self.vertices(feature)):
                    self.vertical_error = None if None in (self.vertical_error, props.record.verticalErrorM) else max(self.vertical_error, props.record.verticalErrorM)
            if key in self.items:
                raise ValueError("重复的对象编号：" + key)
            vertices = self.vertices(feature)
            local = [self.local(v) for v in vertices]
            if any(math.hypot(*v[:2]) > 10000 for v in local):
                raise ValueError(key + " 超出场界原点 10 km，请检查坐标或拆分分区")
            shape = Point(local[0][:2]) if props.kind == "waypoint" else Polygon([v[:2] for v in local])
            if not shape.is_valid or (props.kind != "waypoint" and shape.area < 0.01):
                raise ValueError(key + " 轮廓自交、退化或面积不足")
            if props.kind == "panel":
                if len(vertices) != 5 or not shape.equals(shape.convex_hull) or not props.row or props.position is None:
                    raise ValueError(key + " 须提供凸四角组件轮廓、row 和 position")
                slot = (props.row, props.position)
                if slot in slots:
                    raise ValueError(key + " 与同一排已有组件位置编号重复")
                slots.add(slot)
                self.panels.append(key)
            if props.kind == "terrain":
                if len(vertices) != 4 or len(vertices[0]) != 3:
                    raise ValueError(key + " 地形三角面需要三个带椭球高的顶点")
                self.terrain.append(key)
            if props.kind == "exclusion":
                self.exclusions.append(key)
            if props.kind == "boundary":
                self.boundary = shape
            center = vertices[0] if props.kind == "waypoint" else None
            if props.kind == "panel":
                corners = vertices[:-1]
                center = [sum(v[i] for v in corners) / 4 for i in range(len(corners[0]))]
            self.items[key] = dict(id=key, kind=props.kind, row=props.row, position=props.position,
                                   record=props.record.model_dump(mode="json") if props.record else None, vertices=local, coordinate=center, center=self.local(center) if center else None)
            self.shapes[key] = shape
        if not self.panels:
            raise ValueError("至少需要一块带编号的组件")
        for key in self.panels:
            if not self.boundary.covers(self.shapes[key]):
                raise ValueError(key + " 组件超出场界，请核对同一坐标系和场站")
        self.terrain_index = STRtree([self.shapes[k] for k in self.terrain])
        self.panel_index = STRtree([self.shapes[k] for k in self.panels])
        self.exclusion_index = STRtree([self.shapes[k] for k in self.exclusions])

    def vertices(self, feature):
        coords = feature.geometry.coordinates
        if feature.properties.kind == "waypoint":
            if feature.geometry.type != "Point":
                raise ValueError(feature.id + " 转折点须使用 Point")
            return [coordinate(coords, self.meta.heightDatum)]
        if feature.geometry.type != "Polygon" or len(coords) != 1 or not isinstance(coords[0], list) or not 4 <= len(coords[0]) <= 513:
            raise ValueError(feature.id + " 须提供单外环 Polygon（最多 512 条边）；场内限制区请单独绘制")
        ring = [coordinate(v, self.meta.heightDatum) for v in coords[0]]
        if ring[0] != ring[-1] or len({len(v) for v in ring}) != 1 or len({tuple(v[:2]) for v in ring[:-1]}) != len(ring)-1:
            raise ValueError(feature.id + " 轮廓须闭合，各顶点维度一致且不能重复")
        return ring

    def local(self, v):
        x, y, z = [a-b for a, b in zip(ecef(*v[:2]), self.xyz0)]
        if abs(v[0]-self.origin[0]) > 180 or math.sqrt(x*x + y*y + z*z) > 20000:
            # A distant point can project close to the origin on a tangent plane.
            return [1e8, 1e8, None]
        east = -math.sin(self.lon)*x + math.cos(self.lon)*y
        north = -math.sin(self.lat)*(math.cos(self.lon)*x + math.sin(self.lon)*y) + math.cos(self.lat)*z
        return [east, north, v[2] if len(v) == 3 else None]

    def locate(self, longitude, latitude, uncertainty):
        point = Point(self.local([longitude, latitude])[:2])
        radius = self.horizontal_error + uncertainty
        indices = self.panel_index.query(box(point.x-radius, point.y-radius, point.x+radius, point.y+radius))
        matches = []
        budgets = {}
        for i in indices:
            key = self.panels[i]
            panel_error = (self.items[key]["record"] or {}).get("horizontalErrorM", self.meta.horizontalErrorM)
            budget = panel_error + uncertainty
            if self.shapes[key].distance(point) <= budget:
                matches.append(key)
                budgets[key] = budget
        matches.sort()
        unique = (len(matches) == 1 and self.shapes[matches[0]].contains(point)
                  and self.shapes[matches[0]].boundary.distance(point) > budgets[matches[0]])
        return dict(status="interior" if unique else "ambiguous" if matches else "outside",
                    candidates=matches, errorBudgetM=max(budgets.values(), default=radius))

    def terrain_profile(self, segment, a, b):
        if a["height"] is None or b["height"] is None:
            return False, None
        intervals, gaps = [], []
        for j in self.terrain_index.query(segment, predicate="intersects"):
            key = self.terrain[j]
            cut = segment.intersection(self.shapes[key])
            if cut.is_empty:
                continue
            v0, v1, v2 = self.items[key]["vertices"][:3]
            ux, uy, uz = (v1[k]-v0[k] for k in range(3))
            vx, vy, vz = (v2[k]-v0[k] for k in range(3))
            det = ux*vy - uy*vx
            ts = []
            for x, y in [cut.coords[0], cut.coords[-1]]:
                t = segment.project(Point(x,y), normalized=True) if segment.length else 0
                ts.append(t)
                dx, dy = x-v0[0], y-v0[1]
                terrain_z = v0[2] + ((dx*vy-dy*vx)*uz + (ux*dy-uy*dx)*vz)/det
                route_z = a["height"] + t*(b["height"]-a["height"]) if segment.length else min(a["height"], b["height"])
                gaps.append(route_z-terrain_z)
            intervals.append((min(ts),max(ts)) if segment.length else (0,1))
        end = 0.0
        for start, stop in sorted(intervals):
            if start > end+1e-9:
                break
            end = max(end,stop)
        return end >= 1-1e-9, min(gaps) if gaps else None

    def horizontal_bound(self, key):
        record = self.items[key]["record"]
        return record["horizontalErrorM"] if record else self.meta.horizontalErrorM

    def plan(self, stops, offset, clearance, terrain_minimum=5):
        if not 2 <= len(stops) <= 2000:
            raise ValueError("航线需要 2 至 2000 个航点")
        points, issues, targets = [], [], set()
        for key in stops:
            item = self.items.get(key)
            if not item or item["center"] is None:
                raise ValueError("未知组件或转折点：" + key)
            if points and points[-1]["id"] == key:
                raise ValueError("相邻航点不能相同：" + key)
            x, y, h = item["center"]
            if item["kind"] == "panel":
                targets.add(key)
                h = None if h is None else h + offset
            points.append(dict(id=key, xy=[x,y], height=h, lonLat=item["coordinate"][:2]))
        if not targets:
            raise ValueError("巡检航线至少需要一个组件目标")
        total, spatial = 0.0, 0.0
        largest_margin = 0.0
        missing_terrain, lowest_gap = [], None
        site_edge = self.boundary.boundary
        for i, (a, b) in enumerate(zip(points, points[1:]), 1):
            geom = LineString([a["xy"], b["xy"]]) if a["xy"] != b["xy"] else Point(a["xy"])
            total += geom.length
            if a["height"] is not None and b["height"] is not None:
                spatial += math.hypot(geom.length, a["height"] - b["height"])
            reasons = []
            endpoint_bound = max(self.horizontal_bound(a["id"]), self.horizontal_bound(b["id"]))
            required = clearance + endpoint_bound
            edge_margin = required + self.horizontal_bound(self.boundary_id)
            largest_margin = max(largest_margin, edge_margin)
            if not self.boundary.covers(geom) or geom.distance(site_edge) <= edge_margin:
                reasons.append(f"越界或场界余量不足（需超过 {edge_margin:.2f} m）")
            # Use the site-wide upper bound only to find possible neighbours.
            xmin, ymin, xmax, ymax = geom.bounds
            radius = required + self.horizontal_error
            near = self.exclusion_index.query(box(xmin-radius, ymin-radius, xmax+radius, ymax+radius))
            conflicts = []
            for j in near:
                key = self.exclusions[j]
                zone_margin = required + self.horizontal_bound(key)
                largest_margin = max(largest_margin, zone_margin)
                if geom.distance(self.shapes[key]) <= zone_margin:
                    conflicts.append(f"{key}（需超过 {zone_margin:.2f} m）")
            conflicts.sort()
            if conflicts:
                reasons.append("进入限制区缓冲范围：" + "、".join(conflicts[:8]))
            covered, gap = self.terrain_profile(geom, a, b)
            if not covered:
                missing_terrain.append(i)
            if gap is not None:
                lowest_gap = gap if lowest_gap is None else min(lowest_gap, gap)
                if gap < terrain_minimum + 2*(self.vertical_error or 0):
                    reasons.append("地形净空不足（名义净空 %.2f m）" % gap)
            if reasons:
                issues.append(dict(segment=i, message="；".join(reasons)))
        complete = all(p["height"] is not None for p in points)
        return dict(points=points, issues=issues, horizontalM=round(total,2), spatialM=round(spatial,2) if complete else None,
                    terrainMissing=missing_terrain, minSampledClearanceM=None if lowest_gap is None else round(lowest_gap,2),
                    verticalErrorM=self.vertical_error, targets=len(targets), panelCount=len(self.panels), marginM=largest_margin, heightComplete=complete)

