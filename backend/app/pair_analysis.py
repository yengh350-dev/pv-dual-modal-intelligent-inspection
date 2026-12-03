"""Paired still-image workflow: measured geometry and complementary evidence.

No temperature is inferred from display colors. A spatial match is not a
learned joint probability, camera calibration or proof of synchronous capture.
"""
import io
from typing import Annotated, Literal

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, model_validator

Coordinate = Annotated[float, Field(ge=0, le=1)]


class ControlPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    rgb: tuple[Coordinate, Coordinate]
    thermal: tuple[Coordinate, Coordinate]
    role: Literal["fit", "check"] = "fit"


class PairOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    mode: Literal["auto", "control_points"] = "auto"
    points: list[ControlPoint] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def valid_points(self):
        if self.mode == "auto" and self.points:
            raise ValueError("自动配准不接受手动点，请选择同名点模式")
        if self.mode == "control_points":
            if sum(p.role == "fit" for p in self.points) < 6 or sum(p.role == "check" for p in self.points) < 2:
                raise ValueError("至少需要 6 对拟合点和 2 对独立检查点")
            for channel in ("rgb", "thermal"):
                coords = [getattr(p, channel) for p in self.points]
                if len(set(coords)) != len(coords):
                    raise ValueError("拟合点与检查点不能重复，请选择不同位置")
        return self


def inside_support(polygon, support, minimum_fraction=.8):
    """A local fit must not be extrapolated to unrelated image regions."""
    import cv2
    import numpy as np
    if support is None:
        return True  # Legacy externally calibrated full-view mapping.
    region = np.asarray(support, dtype=np.float32)
    if region.ndim != 2 or region.shape[1] != 2 or len(region) < 3 or not np.isfinite(region).all() or not cv2.isContourConvex(region):
        return False
    area = abs(cv2.contourArea(polygon))
    overlap, _ = cv2.intersectConvexConvex(polygon.astype(np.float32), region)
    return area > 1e-12 and overlap / area >= minimum_fraction


def spatial_regions(rgb, thermal, fusion, registration):
    """Retain all detections; mapped footprints never become new detections."""
    import cv2
    import numpy as np

    matrix = None
    if fusion.get("state", "associated") == "associated" and registration and registration.get("state") == "accepted":
        matrix = np.asarray(registration["homography"], dtype=np.float64).reshape(3, 3)
    inverse = np.linalg.inv(matrix) if matrix is not None else None
    support = (registration or {}).get("supportPolygons") or {}
    viewport = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], dtype=np.float32)

    def polygon(item):
        box = item["boxNormalized"]
        x, y, w, h = [float(box[k]) for k in ("x", "y", "width", "height")]
        if not np.isfinite([x, y, w, h]).all() or min(x, y) < 0 or min(w, h) <= 0 or max(x+w, y+h) > 1.000002:
            return None
        return np.array([[x, y], [min(1., x+w), y], [min(1., x+w), min(1., y+h)], [x, min(1., y+h)]], dtype=np.float32)

    def mapped(poly, transform, channel):
        if poly is None or transform is None:
            return None
        source, target = ("rgb", "thermal") if channel == "RGB" else ("thermal", "rgb")
        if not inside_support(poly, support.get(source)):
            return None
        denominator = poly @ transform[2, :2] + transform[2, 2]
        if denominator.min() <= 1e-8 and denominator.max() >= -1e-8:
            return None
        projected = cv2.perspectiveTransform(poly[None].astype(np.float64), transform)[0].astype(np.float32)
        if not np.isfinite(projected).all() or not cv2.isContourConvex(projected):
            return None
        total = abs(cv2.contourArea(projected))
        area, clipped = cv2.intersectConvexConvex(projected, viewport)
        if total <= 1e-12 or area / total < .5 or clipped is None:
            return None
        clipped = clipped.reshape(-1, 2)
        return clipped if inside_support(clipped, support.get(target)) else None

    def values(poly):
        return np.round(poly, 6).tolist() if poly is not None else None

    rd, td = rgb.get("detections", []), thermal.get("detections", [])
    if len(rd) > 300 or len(td) > 300:
        return []
    regions, used_rgb, used_thermal = [], set(), set()
    for match in fusion.get("matches", []):
        i, j = match["rgbIndex"], match["thermalIndex"]
        used_rgb.add(i)
        used_thermal.add(j)
        regions.append({"id": f"pair-{i}-{j}", "kind": "co_observed", "rgbIndex": i, "thermalIndex": j,
                        "rgbPolygon": values(polygon(rd[i])), "thermalPolygon": values(polygon(td[j])),
                        "spatialIoU": match["spatialIoU"]})
    for channel, detections, used, transform in (("RGB", rd, used_rgb, matrix), ("THERMAL", td, used_thermal, inverse)):
        for i, item in enumerate(detections):
            if i in used:
                continue
            native = polygon(item)
            candidate_reasons = fusion.get("candidateReview", {}).get(channel, {}).get(str(i), [])
            footprint = None if candidate_reasons else mapped(native, transform, channel)
            regions.append({"id": f"{channel.lower()}-{i}", "kind": "rgb_only" if channel == "RGB" else "thermal_only",
                "rgbIndex": i if channel == "RGB" else None, "thermalIndex": i if channel == "THERMAL" else None,
                "reviewReasons": candidate_reasons,
                "rgbPolygon": values(native if channel == "RGB" else footprint),
                "thermalPolygon": values(native if channel == "THERMAL" else footprint)})
    return regions


def pair_summary(predictions, fusion, registration):
    rgb = predictions.get("RGB", {}).get("count", 0)
    thermal = predictions.get("THERMAL", {}).get("count", 0)
    return {
        "method": "registered_complementary_evidence",
        "rgbCandidates": rgb, "thermalCandidates": thermal,
        "coObservedRegions": len(fusion.get("matches", [])),
        "spatialReady": bool(registration and registration.get("state") == "accepted" and fusion.get("state") == "associated"),
        "temperatureAvailable": False, "geolocationAvailable": False,
        "automaticFaultConclusion": False, "automaticDispatchEligible": False,
        "modelScopeWarnings": ["RGB 模型基于单片电池近景数据；无人机整场景能力未验证。", "热红外模型的原数据集指标不能代表当前场站或此配对集的检测精度。"],
        "conclusion": ("双通道检测未完整完成，不能给出融合结论；可查看已完成通道的结果。" if len(predictions) < 2 else
                       f"发现 {rgb} 个可见光候选、{thermal} 个热红外候选；请结合对应原图复核。" if rgb or thermal
                       else "两通道均未检出超过阈值的候选；这不等于组件无缺陷。"),
        "boundary": "图像配准与双通道空间证据融合；保留各模型类别和分数，不生成未经标定的联合置信度。普通热像 JPEG/PNG 不提供辐射温度。",
    }


def registered_thermal_preview(rgb_bytes, thermal_bytes, homography, max_side=1600, support_polygons=None):
    """Thermal RGBA overlay in RGB coordinates, with transparent non-overlap."""
    import cv2
    import numpy as np

    with Image.open(io.BytesIO(rgb_bytes)) as image:
        rw, rh = image.size
    with Image.open(io.BytesIO(thermal_bytes)) as image:
        image = image.convert("RGB")
        tw, th = image.size
        # Bound temporary arrays as well as the output; retain normalized mapping.
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        tw, th = image.size
        thermal = np.asarray(image)
    factor = min(1., max_side / max(rw, rh))
    ow, oh = max(1, round(rw * factor)), max(1, round(rh * factor))
    matrix = np.asarray(homography, dtype=np.float64).reshape(3, 3)
    if not np.isfinite(matrix).all() or np.linalg.cond(matrix) > 1e8:
        raise ValueError("无效配准映射")
    # Normalized RGB -> normalized thermal; invert for thermal -> display RGB.
    center_to_edge = np.array([[1., 0, .5], [0, 1., .5], [0, 0, 1.]])
    transform = np.linalg.inv(center_to_edge) @ np.diag([ow, oh, 1.]) @ np.linalg.inv(matrix) @ np.diag([1/tw, 1/th, 1.]) @ center_to_edge
    warped = cv2.warpPerspective(thermal, transform, (ow, oh), flags=cv2.INTER_LINEAR)
    def mask(size, polygon):
        width, height = size
        if polygon is None:
            return np.full((height, width), 255, np.uint8)
        points = np.asarray(polygon, dtype=np.float32)
        if points.ndim != 2 or points.shape[1] != 2 or len(points) < 3 or not np.isfinite(points).all():
            raise ValueError("无效配准支持区域")
        output = np.zeros((height, width), np.uint8)
        cv2.fillConvexPoly(output, np.round(points * size - .5).astype(np.int32), 255)
        return output
    support = support_polygons or {}
    alpha = cv2.warpPerspective(mask((tw, th), support.get("thermal")), transform, (ow, oh), flags=cv2.INTER_NEAREST)
    alpha = np.minimum(alpha, mask((ow, oh), support.get("rgb")))
    output = io.BytesIO()
    Image.fromarray(np.dstack([warped, alpha])).save(output, format="PNG")
    return output.getvalue()
