"""Quality-gated spatial evidence association, not a learned fusion classifier."""
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

ASSOCIATION_VERSION = "spatial-association-3.2"

FILE_CLOCK_POLICY = "exif-relative-time-1"
MAX_CAPTURE_SKEW_MS = 120

timestamp_adapter = TypeAdapter(datetime)


def capture_datetime(value):
    return timestamp_adapter.validate_python(value)


class FrameMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)
    source_kind: Literal["recording", "hls", "upload"] = "upload"
    source_name: str = Field(default="上传原图", min_length=1, max_length=120)
    captured_at: Optional[datetime] = None
    timestamp_kind: Literal["device_capture", "browser_sample", "unknown"] = "unknown"
    clock_id: Optional[str] = Field(default=None, min_length=1, max_length=80)
    media_time: float = Field(default=0, ge=0)

    @model_validator(mode="after")
    def timezone_required(self):
        if self.captured_at is not None and self.captured_at.tzinfo is None:
            raise ValueError("采样时间必须包含时区")
        if self.timestamp_kind != "unknown" and self.captured_at is None:
            raise ValueError("请提供采样时间")
        if self.timestamp_kind == "device_capture" and not self.clock_id:
            raise ValueError("设备时间必须声明时钟标识")
        return self


class Registration(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)
    homography: Optional[list[float]] = Field(default=None, min_length=9, max_length=9)
    reference: Optional[str] = Field(default=None, min_length=3, max_length=160)
    rmse_px: Optional[float] = Field(default=None, ge=0, le=1000)


def measured_shift_scale(registration):
    """Observed residuals for sensitivity analysis, in original thermal pixels."""
    metrics = registration.get("metrics", {})
    scales = [registration["rmsePx"]]
    for group, name in (("fit", "symmetricP95ThermalPx"), ("independentCheck", "symmetricMaxThermalPx")):
        value = metrics.get(group, {}).get(name)
        if value is not None:
            scales.append(value)
    scales.extend(f["medianThermalPx"] for f in metrics.get("spatialHoldout", {}).get("folds", [])
                  if f.get("medianThermalPx") is not None)
    return max(scales)


def compare_file_clocks(times, declared_delta_ms):
    # Compare signed differences so a common clock correction cancels. File
    # timestamp digits describe representation, not measured sensor accuracy.
    if not times or not all(times.get(k) and times[k].get("utcOffset") for k in ("RGB", "THERMAL")):
        return None
    stamps, units = {}, []
    for channel in ("RGB", "THERMAL"):
        local = times[channel]["localTime"]
        stamps[channel] = capture_datetime(local + times[channel]["utcOffset"])
        digits = min(6, len(local.partition(".")[2]))
        units.append(1000 * 10 ** -digits)
    delta = (stamps["RGB"] - stamps["THERMAL"]).total_seconds() * 1000
    # Allow one full reported unit per file for rounding/truncation, plus the
    # existing pair tolerance. No synchronization claim follows from agreement.
    allowance = MAX_CAPTURE_SKEW_MS + sum(units)
    conflict = declared_delta_ms is not None and abs(delta - declared_delta_ms) > allowance + 1e-6
    return {"version":FILE_CLOCK_POLICY, "fileRgbMinusThermalMs":round(delta,3),
            "declaredRgbMinusThermalMs":declared_delta_ms, "comparisonToleranceMs":round(allowance,3),
            "status":"conflict" if conflict else "consistent" if declared_delta_ms is not None else "file_only"}


def time_conflict(fusion):
    return (fusion.get("temporalStatus") in {"outside_tolerance", "source_conflict"} or
            any(reason in {"CAPTURE_SKEW_EXCEEDED", "CAPTURE_SOURCE_CONFLICT"} for reason in fusion.get("reasons", [])))


def rectangle_shift_iou(bounds, targets, shift):
    """Exact IoU extrema of two axis-aligned rectangles under independent x/y shifts.

    Per-axis intersection length decreases monotonically with centre distance.
    Both the closest and furthest centre positions are attainable in the shift box.
    All coordinates are normalized original-image coordinates.
    """
    import numpy as np
    bounds = np.asarray(bounds, dtype=np.float64)
    targets = np.asarray(targets, dtype=np.float64)
    size = bounds[2:] - bounds[:2]
    sizes = targets[:, 2:] - targets[:, :2]
    distance = np.abs((targets[:, :2] - bounds[:2]) + (sizes - size) / 2)
    half_sum = (size + sizes) / 2
    shorter = np.minimum(size, sizes)
    total_area = size.prod() + sizes.prod(axis=1)

    def iou(separation):
        intersection = np.clip(half_sum - separation, 0, shorter).prod(axis=1)
        return intersection / (total_area - intersection)

    nominal = iou(distance)
    if not np.any(shift):
        return nominal, nominal, nominal
    return nominal, iou(distance + shift), iou(np.maximum(0, distance - shift))


def associate_evidence(rgb: dict, thermal: dict, rgb_meta: dict, thermal_meta: dict, registration: dict, *, spatial_only=False, support_polygons=None, shift_scale_px=None, file_times=None, association_version=ASSOCIATION_VERSION) -> dict:
    import cv2
    import numpy as np
    from .pair_analysis import inside_support

    reasons, warnings = [], []
    try:
        rgb_meta = FrameMetadata.model_validate(rgb_meta).model_dump(mode="json")
        thermal_meta = FrameMetadata.model_validate(thermal_meta).model_dump(mode="json")
    except ValueError:
        reasons.append("FRAME_METADATA_INVALID")
        rgb_meta, thermal_meta = {}, {}
    try:
        registration = Registration.model_validate(registration).model_dump()
    except ValueError:
        reasons.append("REGISTRATION_INVALID")
        registration = {}
    skew = signed_skew = None
    if (rgb_meta.get("timestamp_kind") != "device_capture" or
            thermal_meta.get("timestamp_kind") != "device_capture" or
            not rgb_meta.get("clock_id") or rgb_meta.get("clock_id") != thermal_meta.get("clock_id")):
        (warnings if spatial_only else reasons).append("CAPTURE_CLOCK_UNVERIFIED")
    else:
        signed_skew = (capture_datetime(rgb_meta["captured_at"]) -
                       capture_datetime(thermal_meta["captured_at"])).total_seconds() * 1000
        skew = abs(signed_skew)
        if skew > MAX_CAPTURE_SKEW_MS:
            reasons.append("CAPTURE_SKEW_EXCEEDED")
    comparison = compare_file_clocks(file_times, signed_skew)
    if comparison and comparison["status"] == "conflict":
        reasons.append("CAPTURE_SOURCE_CONFLICT")
    if not registration.get("reference") or registration.get("rmse_px") is None:
        reasons.append("REGISTRATION_UNVERIFIED")
    elif registration["rmse_px"] > 3:
        reasons.append("REGISTRATION_ERROR_EXCEEDED")
    matrix = registration.get("homography")
    if matrix is None:
        reasons.append("MAPPING_MISSING")
    else:
        matrix = np.asarray(matrix, dtype=np.float64).reshape(3, 3)
        scale = np.max(np.abs(matrix))
        if not np.isfinite(matrix).all() or scale == 0:
            reasons.append("MAPPING_DEGENERATE")
        else:
            matrix = matrix / scale
            if np.linalg.cond(matrix) > 1e8:
                reasons.append("MAPPING_DEGENERATE")
            # Check the whole normalized source plane; a pole inside it is invalid.
            corners = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], dtype=np.float64)
            denominator = corners @ matrix[2, :2] + matrix[2, 2]
            if denominator.min() <= 1e-8 and denominator.max() >= -1e-8:
                reasons.append("MAPPING_POLE")
    policy = {"minimumIoU": .2, "ambiguityMargin": .05, "minimumVisibleFraction": .5,
              "minimumTargetSideToRmse": 2, "thresholdsFieldValidated": False,
              "sensitivityModel": "translation_per_axis_measured_residual_scale"}
    base = {"version": association_version, "captureSkewMs": skew, "policy": policy,
            "warnings": warnings, "temporalStatus": "unverified" if skew is None else "outside_tolerance" if skew > MAX_CAPTURE_SKEW_MS else "declared_within_tolerance",
            "registrationRmsePx": registration.get("rmse_px"), "matches": [],
            "reviewRequired": True, "boundary": "仅关联空间位置；不同类别与置信度不合并，不确认故障、温度或地理位置。",
            "registrationSource": "平台计算的静态图像配准，非相机标定" if spatial_only else "用户声明的标定，非平台独立验证",
            "registrationErrorFrame": "thermal_original_pixels"}
    if comparison:
        base["fileClockCheck"] = comparison
        if comparison["status"] == "conflict":
            base["temporalStatus"] = "source_conflict"
    rd, td = rgb.get("detections", []), thermal.get("detections", [])
    if len(rd) > 300 or len(td) > 300:
        reasons.append("DETECTION_LIMIT_EXCEEDED")
    if reasons:
        return {**base, "state": "held", "reasons": reasons,
                "unmatchedRgb": list(range(len(rd))), "unmatchedThermal": list(range(len(td)))}

    def rectangle(item):
        try:
            b = item["boxNormalized"]
            x, y, w, h = [float(b[key]) for key in ("x", "y", "width", "height")]
            if (not np.isfinite([x, y, w, h]).all() or min(x, y) < 0 or min(w, h) <= 0 or
                    max(x + w, y + h) > 1 + 2e-6):
                return None
            left, top, right, bottom = np.asarray(
                [x, y, min(1., x + w), min(1., y + h)], dtype=np.float32)
            if right <= left or bottom <= top:
                return None
            return np.array([[left, top], [right, top], [right, bottom], [left, bottom]],
                            dtype=np.float32)
        except (KeyError, TypeError, ValueError):
            return None

    # Bound intersection under a translation of the visible projected polygon.
    # Eroding the target rectangle gives an inner bound, dilating it an outer
    # bound. Areas in the IoU denominator stay fixed. Residuals set a sensitivity
    # scale, not a statistical confidence interval or bound on field error.
    def overlap_iou(poly, target, poly_area, target_area):
        intersection, _ = cv2.intersectConvexConvex(poly, target)
        intersection = max(0., min(float(intersection), poly_area, target_area))
        union = poly_area + target_area - intersection
        return intersection / union if union > 1e-12 else 0.

    scores = np.zeros((len(rd), len(td)), dtype=np.float64)
    lower, upper = np.zeros_like(scores), np.zeros_like(scores)
    small = np.zeros(scores.shape, dtype=bool)
    rejected, clipped = [], []
    targets = [rectangle(item) for item in td]
    support = support_polygons or {}
    unsupported_rgb = []
    unsupported_thermal = [j for j, target in enumerate(targets) if target is not None and not inside_support(target, support.get("thermal"))]
    viewport = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], dtype=np.float32)
    thermal_size = thermal.get("image", {})
    pixel_scale = np.array([thermal_size.get("width", 0), thermal_size.get("height", 0)], dtype=np.float32)
    if not np.isfinite(pixel_scale).all() or min(pixel_scale) <= 0:
        return {**base, "state": "held", "reasons": ["THERMAL_DIMENSIONS_UNKNOWN"],
                "unmatchedRgb": list(range(len(rd))), "unmatchedThermal": list(range(len(td)))}
    radius = max(registration["rmse_px"], shift_scale_px or 0.)
    base["sensitivityRadiusPx"] = float(radius)
    delta = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]], dtype=np.float32) * (radius / pixel_scale)
    valid_targets = []
    for j, target in enumerate(targets):
        if target is None or j in unsupported_thermal:
            continue
        target_area = abs(cv2.contourArea(target))
        side = float(np.min((target[2] - target[0]) * pixel_scale))
        inner = target - delta if side > 2 * radius else None
        valid_targets.append((j, target, target_area, side, inner, target + delta))
    # Screen all thermal boxes at once. Use their expanded bounds so a nearby
    # competitor still participates even when nominal footprints do not touch.
    outer_bounds = np.array([(outer[0, 0], outer[0, 1], outer[2, 0], outer[2, 1])
                             for *_, outer in valid_targets], dtype=np.float32).reshape(-1, 4)
    target_bounds = np.array([(*target[0], *target[2]) for _, target, *_ in valid_targets],
                             dtype=np.float64).reshape(-1, 4)
    target_indices = np.array([entry[0] for entry in valid_targets], dtype=np.intp)
    target_sides = np.array([entry[3] for entry in valid_targets])
    shift = radius / pixel_scale.astype(np.float64)
    # Four cells cover every possible shift. For each cell the eroded and
    # dilated target enclose all intersections, with the original areas fixed.
    # Spend the extra polygon intersections only on decision-relevant pairs.
    fine_targets = {}
    refined_pairs = 0
    max_fine_pairs = 256
    offsets = delta * .5
    for i, item in enumerate(rd):
        source = rectangle(item)
        if source is None:
            rejected.append(i)
            continue
        if not inside_support(source, support.get("rgb")):
            unsupported_rgb.append(i)
            continue
        polygon = cv2.perspectiveTransform(source[None].astype(np.float64), matrix)[0].astype(np.float32)
        if not np.isfinite(polygon).all() or not cv2.isContourConvex(polygon):
            rejected.append(i)
            continue
        original_area = abs(cv2.contourArea(polygon))
        area, intersection = cv2.intersectConvexConvex(polygon, viewport)
        if original_area <= 1e-12 or area / original_area < policy["minimumVisibleFraction"] or intersection is None:
            rejected.append(i)
            continue
        if area / original_area < 1 - 1e-6:
            clipped.append(i)
        polygon = intersection.reshape(-1, 2)
        if not inside_support(polygon, support.get("thermal")):
            unsupported_rgb.append(i)
            continue
        projected_short_side = min(cv2.minAreaRect(polygon * pixel_scale)[1])
        left, top = polygon.min(axis=0)
        right, bottom = polygon.max(axis=0)
        nearby = ((outer_bounds[:, 0] < right) & (outer_bounds[:, 1] < bottom)
                  & (outer_bounds[:, 2] > left) & (outer_bounds[:, 3] > top))
        candidates = np.flatnonzero(nearby)
        if not len(candidates):
            continue
        # Only use the rectangular kernel when every vertex is an actual corner.
        # Oblique/projective footprints retain convex-polygon intersection.
        if (len(polygon) == 4 and len(np.unique(polygon, axis=0)) == 4
                and np.all((polygon[:, 0] == left) | (polygon[:, 0] == right))
                and np.all((polygon[:, 1] == top) | (polygon[:, 1] == bottom))):
            indices = target_indices[candidates]
            scores[i, indices], lower[i, indices], upper[i, indices] = rectangle_shift_iou(
                (left, top, right, bottom), target_bounds[candidates], shift)
            small[i, indices] = np.minimum(projected_short_side, target_sides[candidates]) < policy["minimumTargetSideToRmse"] * radius
            continue
        for k in candidates:
            j, target, target_area, side, inner, outer = valid_targets[k]
            nominal = overlap_iou(polygon, target, area, target_area)
            scores[i, j] = nominal
            if radius == 0:
                lower[i, j] = upper[i, j] = nominal
            else:
                if inner is not None:
                    lower[i, j] = min(nominal, overlap_iou(polygon, inner, area, target_area))
                upper[i, j] = max(nominal, overlap_iou(polygon, outer, area, target_area))
                if (association_version == ASSOCIATION_VERSION and len(rd) * len(valid_targets) <= max_fine_pairs and
                        upper[i, j] >= policy["minimumIoU"] - policy["ambiguityMargin"] and
                        upper[i, j] - lower[i, j] > 1e-6):
                    if j not in fine_targets:
                        fine_targets[j] = [(target + off - offsets if side > radius else None,
                                            target + off + offsets) for off in offsets]
                    cell_bounds = fine_targets[j]
                    cell_low = min(overlap_iou(polygon, lo, area, target_area) if lo is not None else 0.
                                   for lo, _ in cell_bounds)
                    cell_high = max(overlap_iou(polygon, hi, area, target_area) for _, hi in cell_bounds)
                    lower[i, j] = max(lower[i, j], min(nominal, cell_low))
                    upper[i, j] = min(upper[i, j], max(nominal, cell_high))
                    refined_pairs += 1
            small[i, j] = min(projected_short_side, side) < policy["minimumTargetSideToRmse"] * radius

    # Best competing upper bound in each row and column, including neighbors
    # just below the nominal threshold. Padding also handles empty channels.
    def best_other(rows):
        padded = np.pad(rows, ((0, 0), (0, 2)))
        top_two = np.partition(padded, -2, axis=1)[:, -2:]
        return np.where(rows == top_two[:, 1, None], top_two[:, 0, None], top_two[:, 1, None])

    competitor = np.maximum(best_other(upper), best_other(upper.T).T)
    eligible = scores >= policy["minimumIoU"]
    borderline = ~eligible & (upper >= policy["minimumIoU"])
    uncertain = eligible & small
    unstable = eligible & ~small & (lower < policy["minimumIoU"])
    ambiguous = eligible & ~small & (lower - competitor < policy["ambiguityMargin"]) & (competitor > 0)
    # A strictly positive margin over all rivals makes approved edges unique
    # in both directions, without forcing either channel into an assignment.
    accepted = eligible & ~(uncertain | unstable | ambiguous)
    matches, stability = [], []
    for i, j in zip(*np.where(accepted)):
        pair = {"rgbIndex": int(i), "thermalIndex": int(j)}
        matches.append({**pair, "spatialIoU": round(float(scores[i, j]), 6)})
        stability.append({**pair, "lowerIoU": round(float(lower[i, j]), 6),
                          "upperIoU": round(float(upper[i, j]), 6),
                          "competitorUpperIoU": round(float(competitor[i, j]), 6)})

    def examples(mask):
        ii, jj = np.nonzero(mask)
        return [{"rgbIndex": int(i), "thermalIndex": int(j)} for i, j in zip(ii[:300], jj[:300])]

    diagnostics, review = [], {"RGB": {}, "THERMAL": {}}
    for code, mask in (("ASSOCIATION_AMBIGUOUS", ambiguous), ("TARGET_BELOW_REGISTRATION_RESOLUTION", uncertain),
                       ("ASSOCIATION_SHIFT_SENSITIVE", unstable), ("ASSOCIATION_NEAR_THRESHOLD", borderline)):
        if mask.any():
            diagnostics.append(code)
            for channel, axis in (("RGB", 1), ("THERMAL", 0)):
                for index in np.flatnonzero(mask.any(axis=axis) & ~accepted.any(axis=axis)):
                    review[channel].setdefault(str(index), []).append(code)
    if rejected or any(target is None for target in targets):
        diagnostics.append("INVALID_OR_OUTSIDE_GEOMETRY")
    for channel, outside, invalid in (("RGB", unsupported_rgb, rejected),
                                      ("THERMAL", unsupported_thermal, [j for j, t in enumerate(targets) if t is None])):
        for code, indices in (("OUTSIDE_REGISTRATION_SUPPORT", outside), ("INVALID_OR_OUTSIDE_GEOMETRY", invalid)):
            for index in indices:
                review[channel].setdefault(str(index), []).append(code)
    if unsupported_rgb or unsupported_thermal:
        diagnostics.append("OUTSIDE_REGISTRATION_SUPPORT")
    return {**base, "state": "associated", "reasons": diagnostics, "matches": matches,
            "refinedObliquePairs": refined_pairs, "refinementMatrixLimit": max_fine_pairs,
            "rejectedMappingRgb": rejected,
            "clippedMappingRgb": clipped, "ambiguousCandidates": examples(ambiguous), "uncertainCandidates": examples(uncertain),
            "diagnosticPairLimit": 300, "ambiguousPairCount": int(ambiguous.sum()), "uncertainPairCount": int(uncertain.sum()),
            "shiftSensitivePairCount": int(unstable.sum()), "candidateReview": review, "matchStability": stability,
            "outsideSupportRgb": unsupported_rgb, "outsideSupportThermal": unsupported_thermal,
            "rejectedGeometryThermal": [i for i, target in enumerate(targets) if target is None],
            "unmatchedRgb": np.flatnonzero(~accepted.any(axis=1)).tolist(),
            "unmatchedThermal": np.flatnonzero(~accepted.any(axis=0)).tolist()}
