"""Conservative image-pair registration; no calibration or capture-time validation.

Contract: register_pair(canonical_rgb_png, canonical_thermal_png, options) returns
strict JSON. Normalized coordinates use image edges: (x / width, y / height),
not width-1/height-1. The row-major 9-value homography maps RGB to thermal.
OpenCV keypoint pixel centers are converted to this edge convention.

rmsePx is symmetric transfer RMSE in ORIGINAL thermal pixels: forward thermal
residual plus inverse RGB residual transported through the local RGB->thermal
Jacobian. Native backward RGB-pixel error is also reported. Manual rmsePx uses
only independent check landmarks; auto uses geometric inliers (not holdout).
Rejected results NEVER expose a usable homography. needs_review retains a
geometrically supported candidate but must not be automatically consumed.
supportPolygons contains the RGB and thermal convex hulls of fit inliers only,
with normalized, ordered vertices and no repeated closing vertex. Even an
accepted candidate is usable ONLY inside BOTH hulls: clip a thermal overlay to
intersection(H(rgb hull), thermal hull), and gate native detections in each
frame. Check landmarks never expand this domain. Full-view pole/shape checks
still apply. Thresholds are engineering policy, not field-validated accuracy.
"""
from __future__ import annotations

import io
import json

import cv2
import numpy as np
from PIL import Image, PngImagePlugin


from .registration_runtime import VERSION
BOUNDARY = (
    "Spatial candidate only; accepted is valid only within both fit-inlier support hulls, "
    "not for full-frame extrapolation. Consumers must restrict overlays and associations "
    "to their common mapped support. This does not establish camera calibration, "
    "capture-time synchronization, temperature, physical correspondence, or a fault. "
    "Cross-modal appearance, repeated panels, parallax and lens distortion can "
    "invalidate a homography. Human overlay review is required; thresholds are "
    "not field validated. Manual fit/check landmarks are user supplied; held-out checks are not independent physical proof."
)
_MAX_SIDE = 1280
_MAX_FEATURES = 2000
_MAX_CORRESPONDENCES = 2000
_LEARNED_UNAVAILABLE_REASONS = {
    "LEARNED_WEIGHTS_MISSING", "LEARNED_MANIFEST_INVALID", "LEARNED_WEIGHTS_HASH_MISMATCH",
    "LEARNED_DEPENDENCY_UNAVAILABLE", "LEARNED_DEPENDENCY_VERSION_UNSUPPORTED",
    "LEARNED_IMAGE_ASPECT_OR_SIZE_UNSUPPORTED", "LEARNED_INPUT_INVALID",
    "LEARNED_MODEL_CHANGED", "LEARNED_RUNTIME_FAILURE", "LEARNED_IDENTITY_INVALID",
}
_AUTO_SUPPORT = {"minimumHullFraction": .20, "minimumAxisSpan": .45,
                 "minimumAxisRatio": .08, "minimumGridCells": 8}
_MANUAL_SUPPORT = {"minimumHullFraction": .10, "minimumAxisSpan": .20,
                   "minimumAxisRatio": .03, "minimumGridCells": 4}
_CORNERS = np.array([[0., 0.], [1., 0.], [1., 1.], [0., 1.]])
_GRID = np.array([(x, y) for y in (0., .5, 1.) for x in (0., .5, 1.)])


def _result(method, metrics, reasons, state="rejected", homography=None, rmse=None, support=None):
    return {
        "version": VERSION, "method": method, "state": state,
        "homography": None if state == "rejected" else homography.reshape(-1).tolist(),
        "supportPolygons": None if state == "rejected" else support,
        "rmsePx": rmse, "reasons": reasons, "metrics": metrics, "boundary": BOUNDARY,
    }


def _read_png(content):
    if (not isinstance(content, bytes) or not content.startswith(b"\x89PNG\r\n\x1a\n")
            or len(content) > 32 * 1024 * 1024):
        raise ValueError("invalid PNG")
    # Explicit codec: avoid model-runtime monkeypatches of Image.open.
    with PngImagePlugin.PngImageFile(io.BytesIO(content)) as image:
        width, height = image.size
        if min(width, height) < 16 or width * height > 16_000_000:
            raise ValueError("unsupported dimensions")
        if getattr(image, "n_frames", 1) != 1:
            raise ValueError("animated PNG")
        image.load()
        if image.mode in ("I", "I;16", "I;16B", "I;16L", "F"):
            gray = np.asarray(image, dtype=np.float32)
        else:
            gray = np.asarray(image.convert("L"), dtype=np.float32)
    # Bound BOTH the feature image and the amount of SIFT work.
    scale = min(1., _MAX_SIDE / max(width, height))
    work = (max(1, round(width * scale)), max(1, round(height * scale)))
    if work != (width, height):
        gray = cv2.resize(gray, work, interpolation=cv2.INTER_AREA)
    return _uint8(gray), (width, height)


def _uint8(values):
    low, high = np.percentile(values, [1, 99])
    if high <= low:
        low, high = float(values.min()), float(values.max())
    if high <= low:
        return np.zeros(values.shape, dtype=np.uint8)
    return np.clip((values - low) * (255. / (high - low)), 0, 255).astype(np.uint8)


def _project(matrix, points):
    homogeneous = np.column_stack((points, np.ones(len(points)))) @ matrix.T
    return homogeneous[:, :2] / homogeneous[:, 2, None]


def _jacobian(matrix, points):
    mapped = _project(matrix, points)
    denominator = points @ matrix[2, :2] + matrix[2, 2]
    return (matrix[:2, :2][None] -
            mapped[:, :, None] * matrix[2, :2][None, None]) / denominator[:, None, None]


def _spread(points):
    if len(points) < 3:
        return {"hullFraction": 0., "span": [0., 0.], "axisRatio": 0., "gridCells": 0}
    eigenvalues = np.linalg.eigvalsh(np.cov(points.T))
    cells = np.clip((points * 4).astype(int), 0, 3)
    return {
        "hullFraction": float(abs(cv2.contourArea(cv2.convexHull(points.astype(np.float32))))),
        "span": np.ptp(points, axis=0).tolist(),
        "axisRatio": float(max(0., eigenvalues[0]) / max(eigenvalues[1], 1e-12)),
        "gridCells": int(len(np.unique(cells, axis=0))),
    }


def _dispersed(spread, manual):
    policy = _MANUAL_SUPPORT if manual else _AUTO_SUPPORT
    return (spread["hullFraction"] >= policy["minimumHullFraction"]
            and min(spread["span"]) >= policy["minimumAxisSpan"]
            and spread["axisRatio"] >= policy["minimumAxisRatio"]
            and spread["gridCells"] >= policy["minimumGridCells"])


def _support_hull(points):
    # Return original coordinates, not float32-rounded or expanded boundaries.
    indices = cv2.convexHull(points.astype(np.float32), returnPoints=False).reshape(-1)
    return points[indices].tolist()


def _inside_support(points, hull):
    contour = np.asarray(hull, dtype=np.float32)
    return [bool(cv2.pointPolygonTest(contour, tuple(map(float, point)), True) >= -1e-7)
            for point in points]


def _geometry(matrix):
    """Reject poles anywhere in either full viewport, not just at fitted points."""
    metrics = {}
    if matrix is None or matrix.shape != (3, 3) or not np.isfinite(matrix).all():
        return None, metrics, ["HOMOGRAPHY_INVALID"]
    scale = float(np.max(np.abs(matrix)))
    if scale == 0:
        return None, metrics, ["HOMOGRAPHY_DEGENERATE"]
    matrix = matrix / scale
    condition = float(np.linalg.cond(matrix))
    if not np.isfinite(condition) or condition > 1e4:
        return None, metrics, ["HOMOGRAPHY_DEGENERATE"]
    inverse = np.linalg.inv(matrix)
    metrics["conditionNumberNormalized"] = condition
    for name, transform in (("rgb", matrix), ("thermal", inverse)):
        denominators = _CORNERS @ transform[2, :2] + transform[2, 2]
        if denominators.min() <= 0 <= denominators.max():
            return None, metrics, ["HOMOGRAPHY_POLE"]
        margin = float(np.min(np.abs(denominators)) / np.max(np.abs(denominators)))
        metrics[name + "PoleMargin"] = margin
        if margin < .05:
            return None, metrics, ["HOMOGRAPHY_NEAR_POLE"]
    matrix = matrix / matrix[2, 2]
    warped = _project(matrix, _CORNERS).astype(np.float32)
    if not np.isfinite(warped).all() or not cv2.isContourConvex(warped):
        return None, metrics, ["HOMOGRAPHY_INVALID"]
    jacobians = _jacobian(matrix, _GRID)
    singular_values = np.linalg.svd(jacobians, compute_uv=False)
    metrics["localScaleRangeNormalized"] = [float(singular_values.min()), float(singular_values.max())]
    metrics["maximumLocalAnisotropy"] = float(np.max(singular_values[:, 0] / singular_values[:, 1]))
    if (np.any(np.linalg.det(jacobians) <= 0) or singular_values.min() < .2
            or singular_values.max() > 5 or metrics["maximumLocalAnisotropy"] > 6):
        return None, metrics, ["HOMOGRAPHY_IMPLAUSIBLE"]
    area = float(abs(cv2.contourArea(warped)))
    intersection, _ = cv2.intersectConvexConvex(warped, _CORNERS.astype(np.float32))
    metrics["thermalOverlapFraction"] = float(max(0., intersection))
    metrics["projectedRgbOverlapFraction"] = float(max(0., intersection) / max(area, 1e-12))
    if not .1 <= area <= 10 or min(metrics["thermalOverlapFraction"],
                                   metrics["projectedRgbOverlapFraction"]) < .25:
        return None, metrics, ["INSUFFICIENT_IMAGE_OVERLAP"]
    return matrix, metrics, []


def _residuals(matrix, rgb, thermal, rgb_size, thermal_size):
    """Never mix pixel frames by averaging raw RGB and thermal distances."""
    forward_vectors = (_project(matrix, rgb) - thermal) * thermal_size
    backward_vectors = (_project(np.linalg.inv(matrix), thermal) - rgb) * rgb_size
    # J_pixel = D_thermal * J_normalized * inverse(D_rgb).
    jacobians = _jacobian(matrix, rgb) * np.asarray(thermal_size)[None, :, None]
    jacobians = jacobians / np.asarray(rgb_size)[None, None, :]
    backward_thermal = np.einsum("nij,nj->ni", jacobians, backward_vectors)
    forward = np.linalg.norm(forward_vectors, axis=1)
    backward = np.linalg.norm(backward_vectors, axis=1)
    converted = np.linalg.norm(backward_thermal, axis=1)
    symmetric = np.sqrt((forward ** 2 + converted ** 2) / 2)
    return symmetric, {
        "count": int(len(rgb)),
        "forwardRmseThermalPx": float(np.sqrt(np.mean(forward ** 2))),
        "backwardRmseRgbPx": float(np.sqrt(np.mean(backward ** 2))),
        "backwardRmseThermalPx": float(np.sqrt(np.mean(converted ** 2))),
        "symmetricRmseThermalPx": float(np.sqrt(np.mean(symmetric ** 2))),
        "symmetricP95ThermalPx": float(np.percentile(symmetric, 95)),
        "symmetricMaxThermalPx": float(symmetric.max()),
    }


def _estimate(rgb, thermal, rgb_size, thermal_size, threshold):
    source, target = rgb * rgb_size, thermal * thermal_size
    if hasattr(cv2, "UsacParams"):
        params = cv2.UsacParams()
        params.randomGeneratorState = 0
        params.isParallel = False
        params.maxIterations = 5000
        params.confidence = .999
        params.threshold = threshold
        params.score = cv2.SCORE_METHOD_MAGSAC
        params.loMethod = cv2.LOCAL_OPTIM_SIGMA
        matrix, mask = cv2.findHomography(source, target, params)
        estimator = "MAGSAC"
    else:
        # OpenCV's nonparallel legacy RANSAC uses a local fixed RNG seed.
        matrix, mask = cv2.findHomography(
            source, target, cv2.RANSAC, threshold, maxIters=5000, confidence=.999)
        estimator = "RANSAC"
    if matrix is not None:
        matrix = np.diag([1 / thermal_size[0], 1 / thermal_size[1], 1]) @ matrix
        matrix = matrix @ np.diag([*rgb_size, 1])
    return matrix, mask, estimator


def _spatial_holdout(rgb, thermal, rgb_size, thermal_size, threshold):
    """Fit on three RGB sectors, predict the fourth using raw correspondences.

    Split solely by RGB positions before fitting each fold. Includes outliers
    in the held-out sector, without access to the full fit or its inlier mask.
    These checks share the scene and matcher; they are not surveyed landmarks.
    """
    middle = np.median(rgb, axis=0)
    sector = (rgb[:, 0] >= middle[0]).astype(int) + 2 * (rgb[:, 1] >= middle[1])
    folds = []
    for k in range(4):
        test = sector == k
        n = int(test.sum())
        fold = {"sector": k, "testCount": n, "trainCount": len(rgb) - n,
                "status": "insufficient", "medianThermalPx": None, "within6px": 0}
        folds.append(fold)
        if n < 4 or len(rgb) - n < 8:
            continue
        try:
            fitted, _, _ = _estimate(rgb[~test], thermal[~test], rgb_size, thermal_size, threshold)
            fitted, _, reasons = _geometry(fitted)
            if reasons:
                fold["status"] = "unstable"
                continue
            errors, _ = _residuals(fitted, rgb[test], thermal[test], rgb_size, thermal_size)
            if not np.isfinite(errors).all():
                fold["status"] = "unstable"
                continue
            median = float(np.median(errors))
            good = int(np.count_nonzero(errors <= 6))
            fold.update(medianThermalPx=median, within6px=good,
                        status="passed" if median <= 5 and good / n >= .55 else "unstable")
        except (cv2.error, np.linalg.LinAlgError, FloatingPointError):
            fold["status"] = "unstable"
    checked = [f for f in folds if f["status"] != "insufficient"]
    count = sum(f["testCount"] for f in checked)
    passed = len(checked) >= 3 and count >= .8 * len(rgb) and all(f["status"] == "passed" for f in checked)
    return {"status": "passed" if passed else "needs_review", "testedCount": count,
            "totalCount": len(rgb), "testedSectors": len(checked), "folds": folds,
            "method": "leave_one_rgb_sector_out", "rgbSplitNormalized": middle.tolist(), "fieldGroundTruth": False}


def _evaluate(rgb, thermal, rgb_size, thermal_size, method, base, check=None):
    metrics = dict(base)
    metrics["matchCount"] = int(len(rgb))
    manual = check is not None
    required = 6 if manual else 20
    if len(rgb) < required:
        return _result(method, metrics, ["INSUFFICIENT_GEOMETRY_SUPPORT"])
    # Robust fitting threshold is in ORIGINAL thermal pixels, even after resizing.
    threshold = 3. if manual else max(3., 3. * max(thermal_size) / _MAX_SIDE)
    matrix, mask, estimator = _estimate(rgb, thermal, rgb_size, thermal_size, threshold)
    metrics["estimator"] = estimator
    metrics["estimatorThresholdThermalPx"] = threshold
    matrix, geometry, reasons = _geometry(matrix)
    metrics["geometry"] = geometry
    if reasons:
        return _result(method, metrics, reasons)
    if mask is None:
        return _result(method, metrics, ["INSUFFICIENT_GEOMETRY_SUPPORT"])
    errors, _ = _residuals(matrix, rgb, thermal, rgb_size, thermal_size)
    inliers = mask.reshape(-1).astype(bool) & np.isfinite(errors) & (errors <= 6.)
    count = int(inliers.sum())
    metrics.update(inlierCount=count, inlierRatio=float(count / len(rgb)),
                   excludedFitCount=int(len(rgb) - count))
    if manual:
        metrics["fitInlierIndices"] = np.flatnonzero(inliers).tolist()
        metrics["fitOutlierIndices"] = np.flatnonzero(~inliers).tolist()
    if count < required or count / len(rgb) < (.7 if manual else .55):
        return _result(method, metrics, ["INSUFFICIENT_GEOMETRY_SUPPORT"])
    metrics["rgbSupport"] = _spread(rgb[inliers])
    metrics["thermalSupport"] = _spread(thermal[inliers])
    if not all(_dispersed(metrics[key], manual)
               for key in ("rgbSupport", "thermalSupport")):
        return _result(method, metrics, ["LOW_SPATIAL_COVERAGE"])
    support = {"rgb": _support_hull(rgb[inliers]), "thermal": _support_hull(thermal[inliers])}
    _, fit_metrics = _residuals(matrix, rgb[inliers], thermal[inliers], rgb_size, thermal_size)
    metrics["fit"] = fit_metrics
    reasons = []
    rmse = fit_metrics["symmetricRmseThermalPx"]
    if rmse > 5 or fit_metrics["symmetricP95ThermalPx"] > 8:
        return _result(method, metrics, ["FIT_RESIDUAL_EXCEEDED"], rmse=rmse)
    if rmse > 3 or fit_metrics["symmetricP95ThermalPx"] > 5:
        reasons.append("FIT_RESIDUAL_REQUIRES_REVIEW")
    if manual:
        check_errors, check_metrics = _residuals(matrix, *check, rgb_size, thermal_size)
        metrics["independentCheck"] = check_metrics
        metrics["independentCheck"]["symmetricErrorsThermalPx"] = check_errors.tolist()
        # Outside checks may falsify the model, but cannot enlarge its supported ROI.
        metrics["independentCheck"]["insideRgbFitHull"] = _inside_support(check[0], support["rgb"])
        metrics["independentCheck"]["insideThermalFitHull"] = _inside_support(check[1], support["thermal"])
        metrics["independentCheck"]["expandsSupport"] = False
        rmse = check_metrics["symmetricRmseThermalPx"]
        if rmse > 5 or check_metrics["symmetricMaxThermalPx"] > 8:
            return _result(method, metrics, ["INDEPENDENT_CHECK_FAILED"], rmse=rmse)
        if rmse > 3 or check_metrics["symmetricMaxThermalPx"] > 5:
            reasons.append("INDEPENDENT_CHECK_REQUIRES_REVIEW")
        if not inliers.all():
            reasons.append("FIT_OUTLIERS_REQUIRE_REVIEW")
    else:
        holdout = _spatial_holdout(rgb, thermal, rgb_size, thermal_size, threshold)
        metrics["spatialHoldout"] = holdout
        if holdout["status"] != "passed":
            reasons.append("SPATIAL_HOLDOUT_REQUIRES_REVIEW")
    return _result(method, metrics, reasons, "needs_review" if reasons else "accepted",
                   matrix, rmse, support)


def _manual_points(points):
    if not isinstance(points, list) or not 8 <= len(points) <= 40:
        raise ValueError("CONTROL_POINTS_REQUIRE_6_FIT_2_CHECK")
    groups = {"fit": [], "check": []}
    for point in points:
        if not isinstance(point, dict) or set(point) != {"rgb", "thermal", "role"}:
            raise ValueError("CONTROL_POINTS_INVALID")
        role = point["role"]
        if not isinstance(role, str) or role not in groups:
            raise ValueError("CONTROL_POINTS_INVALID")
        for name in ("rgb", "thermal"):
            pair = point[name]
            if (not isinstance(pair, (list, tuple)) or len(pair) != 2
                    or any(isinstance(v, bool) or not isinstance(v, (int, float))
                           or not 0 <= v <= 1 or not np.isfinite(v) for v in pair)):
                raise ValueError("CONTROL_POINTS_INVALID")
        groups[role].append([point["rgb"], point["thermal"]])
    if len(groups["fit"]) < 6 or len(groups["check"]) < 2:
        raise ValueError("CONTROL_POINTS_REQUIRE_6_FIT_2_CHECK")
    fit, check = np.asarray(groups["fit"]), np.asarray(groups["check"])
    for image_index in (0, 1):
        all_points = np.concatenate((fit[:, image_index], check[:, image_index]))
        distances = np.linalg.norm(all_points[:, None] - all_points[None, :], axis=2)
        np.fill_diagonal(distances, np.inf)
        if distances.min() < .005:
            raise ValueError("CONTROL_POINTS_NOT_INDEPENDENT")
        check_distance = np.linalg.norm(
            check[:, None, image_index] - check[None, :, image_index], axis=2)
        if check_distance.max() < .35:
            raise ValueError("CHECK_POINTS_NOT_DISPERSED")
    return fit[:, 0], fit[:, 1], (check[:, 0], check[:, 1])


def _features(image):
    sift = cv2.SIFT_create(nfeatures=_MAX_FEATURES, contrastThreshold=.025, edgeThreshold=10)
    keypoints, descriptors = sift.detectAndCompute(image, None)
    if descriptors is None:
        return np.empty((0, 2)), None
    # Stable ordering also bounds ties above nfeatures on repeated patterns.
    order = sorted(range(len(keypoints)), key=lambda i: (
        -keypoints[i].response, *keypoints[i].pt, keypoints[i].size, keypoints[i].angle))[:_MAX_FEATURES]
    # Edge-normalized positions undo resize pixel-center offsets exactly.
    points = np.array([keypoints[i].pt for i in order], dtype=np.float64) + .5
    points /= (image.shape[1], image.shape[0])
    return points, descriptors[order]


def _matches(first, second):
    rgb, rd = _features(first)
    thermal, td = _features(second)
    if rd is None or td is None or min(len(rd), len(td)) < 2:
        return np.empty((0, 2)), np.empty((0, 2)), [len(rgb), len(thermal)]
    matcher = cv2.BFMatcher(cv2.NORM_L2)

    def ratios(a, b):
        return {pair[0].queryIdx: pair[0] for pair in matcher.knnMatch(a, b, k=2)
                if len(pair) == 2 and pair[0].distance < .70 * pair[1].distance}

    forward, backward = ratios(rd, td), ratios(td, rd)
    matches = sorted((m for i, m in forward.items() if m.trainIdx in backward
                      and backward[m.trainIdx].trainIdx == i),
                     key=lambda m: (m.distance, m.queryIdx, m.trainIdx))
    # Multiple SIFT orientations at one location must not inflate geometric support.
    used_rgb, used_thermal, pairs = set(), set(), []
    for match in matches:
        a, b = rgb[match.queryIdx], thermal[match.trainIdx]
        cell_a = tuple(np.floor(a * (first.shape[1], first.shape[0]) / 4).astype(int))
        cell_b = tuple(np.floor(b * (second.shape[1], second.shape[0]) / 4).astype(int))
        if cell_a not in used_rgb and cell_b not in used_thermal:
            pairs.append((a, b))
            used_rgb.add(cell_a)
            used_thermal.add(cell_b)
    if not pairs:
        return np.empty((0, 2)), np.empty((0, 2)), [len(rgb), len(thermal)]
    pairs = np.asarray(pairs)
    return pairs[:, 0], pairs[:, 1], [len(rgb), len(thermal)]


def _gradient(image):
    smooth = cv2.GaussianBlur(image, (3, 3), 0).astype(np.float32)
    dx = cv2.Sobel(smooth, cv2.CV_32F, 1, 0)
    dy = cv2.Sobel(smooth, cv2.CV_32F, 0, 1)
    return _uint8(cv2.magnitude(dx, dy))


def _base_metrics():
    return {
        "coordinateConvention": "image_edges_x_over_width_y_over_height",
        "errorFrame": "thermal_original_pixels",
        "rmseBasis": "auto_inliers",
        "thresholdsFieldValidated": False,
        "coveragePolicy": "inlier_hull_only",
        "policy": {"maxFeatureSide": _MAX_SIDE, "maxFeaturesPerImage": _MAX_FEATURES,
                   "maxCorrespondences": _MAX_CORRESPONDENCES,
                   "maxEstimatorIterations": 5000, "ratioThreshold": .70,
                   "minimumAutoInliers": 20, "minimumFitInliers": 6,
                   "minimumIndependentChecks": 2, "maximumControlPoints": 40,
                   "supportGates": {"auto": dict(_AUTO_SUPPORT), "control_points": dict(_MANUAL_SUPPORT)},
                   "acceptedRmseThermalPx": 3., "acceptedMaxCheckErrorThermalPx": 5.,
                   "maximumCheckErrorThermalPx": 8.},
    }


def _correspondence_points(value):
    if not isinstance(value, (list, tuple, np.ndarray)):
        raise ValueError("CORRESPONDENCES_INVALID")
    if len(value) > _MAX_CORRESPONDENCES:
        raise ValueError("CORRESPONDENCE_LIMIT_EXCEEDED")
    if isinstance(value, (list, tuple)) and not value:
        return np.empty((0, 2), dtype=np.float64)
    points = np.asarray(value)
    if (points.ndim != 2 or points.shape[1] != 2 or points.dtype.kind not in "fiu"
            or not np.isfinite(points).all() or np.any(points < 0) or np.any(points > 1)):
        raise ValueError("CORRESPONDENCES_INVALID")
    return points.astype(np.float64, copy=True)


def _original_size(value):
    if not isinstance(value, (list, tuple, np.ndarray)):
        raise ValueError("IMAGE_SIZE_INVALID")
    size = np.asarray(value)
    if (size.shape != (2,) or size.dtype.kind not in "iu" or np.any(size < 16)
            or int(size[0]) * int(size[1]) > 16_000_000):
        raise ValueError("IMAGE_SIZE_INVALID")
    return int(size[0]), int(size[1])


def evaluate_correspondences(rgb_points, thermal_points, rgb_size, thermal_size, *,
                             method="learned_correspondences") -> dict:
    """Public AUTOMATIC geometry gate for optional correspondence adapters.

    Inputs: two equally sized N x 2 numeric arrays/lists in normalized image-edge
    coordinates [0,1]; ORIGINAL image sizes (width,height). Adapters must undo any
    resize/padding and pixel-center convention themselves. No pixels, confidence
    scores, manual check points, thresholds, or caller-supplied homography here.
    At most 2000 pairs; nonfinite/out-of-range/malformed data is rejected. First
    pair wins per 4-pixel cell in either bounded (<=1280) matching image, preventing
    repeated/dense matches from inflating independent geometric support. Adapters
    may order pairs by confidence before calling this deterministic gate.

    Returns the register_pair JSON contract, including fit-inlier support hulls.
    All original AUTOMATIC MAGSAC, full-view geometry, support and error gates
    apply. A matching model's confidence never establishes registration accuracy.
    This function loads no models and reads no files. Artifact identity belongs
    to the adapter/parent's pinned provenance, not a caller-overridable metric.
    """
    metrics = _base_metrics()
    if (not isinstance(method, str) or not 1 <= len(method) <= 80
            or not all(c.isalnum() or c in "._-" for c in method)):
        return _result("none", metrics, ["CORRESPONDENCE_METHOD_INVALID"])
    try:
        rgb, thermal = _correspondence_points(rgb_points), _correspondence_points(thermal_points)
        rgb_size, thermal_size = _original_size(rgb_size), _original_size(thermal_size)
        if len(rgb) != len(thermal):
            raise ValueError("CORRESPONDENCE_LENGTH_MISMATCH")
    except ValueError as exc:
        # No raw input or exception content is exposed from numpy conversion.
        reason = str(exc)
        if reason not in {"CORRESPONDENCES_INVALID", "CORRESPONDENCE_LIMIT_EXCEEDED",
                          "IMAGE_SIZE_INVALID", "CORRESPONDENCE_LENGTH_MISMATCH"}:
            reason = "CORRESPONDENCES_INVALID"
        return _result(method, metrics, [reason])
    except (TypeError, OverflowError):
        return _result(method, metrics, ["CORRESPONDENCES_INVALID"])
    metrics.update(rgbSize=list(rgb_size), thermalSize=list(thermal_size),
                   inputMatchCount=int(len(rgb)), correspondenceInput="normalized_image_edges")
    work_sizes = []
    for name, size in (("rgb", rgb_size), ("thermal", thermal_size)):
        scale = min(1., _MAX_SIDE / max(size))
        work_size = tuple(max(1, round(n * scale)) for n in size)
        metrics[name + "WorkingSize"] = list(work_size)
        work_sizes.append(work_size)
    keep, seen_rgb, seen_thermal = [], set(), set()
    for index, (a, b) in enumerate(zip(rgb, thermal)):
        cell_a = tuple(np.floor(a * work_sizes[0] / 4).astype(int))
        cell_b = tuple(np.floor(b * work_sizes[1] / 4).astype(int))
        if cell_a not in seen_rgb and cell_b not in seen_thermal:
            keep.append(index)
            seen_rgb.add(cell_a)
            seen_thermal.add(cell_b)
    metrics["discardedDuplicateCount"] = int(len(rgb) - len(keep))
    try:
        return _evaluate(rgb[keep], thermal[keep], rgb_size, thermal_size, method, metrics)
    except (cv2.error, np.linalg.LinAlgError, FloatingPointError):
        return _result(method, metrics, ["REGISTRATION_NUMERICAL_FAILURE"])


def _learned_matches(first, second):
    # Lazy import keeps the optional model entirely off the manual/classical path.
    # This narrow seam is patchable in tests; the adapter owns its model/runtime.
    from .learned_registration import LearnedRegistrationUnavailable, learned_matches
    try:
        return learned_matches(first, second)
    except LearnedRegistrationUnavailable as exc:
        # Latest adapter contract raises a typed exception. Normalize only here;
        # preserve its documented stable code, never arbitrary exception text.
        reason = getattr(exc, "reason", None)
        if not isinstance(reason, str) or reason not in _LEARNED_UNAVAILABLE_REASONS:
            reason = "LEARNED_RUNTIME_FAILURE"
        empty = np.empty((0, 2), dtype=np.float64)
        return empty, empty, {"status": "unavailable", "reason": reason}


def _learned_candidate(images, sizes):
    metrics = _base_metrics()
    method = "loftr_outdoor_cpu"
    try:
        rgb, thermal, metadata = _learned_matches(*images)
        if not isinstance(metadata, dict):
            raise ValueError("invalid adapter metadata")
        # Adapter metrics must also satisfy strict JSON, without numpy objects/NaNs.
        json.dumps(metadata, allow_nan=False)
        metrics["learned"] = dict(metadata)
        if metadata.get("status") != "available":
            reason = metadata.get("reason")
            if not isinstance(reason, str) or reason not in _LEARNED_UNAVAILABLE_REASONS:
                reason = "LEARNED_UNAVAILABLE"
            return _result(method, metrics, [reason])
        digest = metadata.get("weightsSha256")
        if (not isinstance(digest, str) or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)):
            metrics["learned"] = {**metadata, "status": "unavailable", "reason": "LEARNED_IDENTITY_INVALID"}
            return _result(method, metrics, ["LEARNED_UNAVAILABLE"])
        if len(rgb) != len(thermal):
            return _result(method, metrics, ["CORRESPONDENCE_LENGTH_MISMATCH"])
        # The provider orders matches by descending score. Cap before MAGSAC,
        # without treating matching scores as spatial confidence or quality.
        count = min(len(rgb), _MAX_CORRESPONDENCES)
        result = evaluate_correspondences(rgb[:count], thermal[:count], *sizes, method=method)
        result["metrics"]["learned"] = {**metadata, "retainedCorrespondenceCount": count,
                                         "truncatedCorrespondenceCount": len(rgb) - count}
        return result
    except ImportError:
        metrics["learned"] = {"status": "unavailable", "reason": "LEARNED_DEPENDENCY_UNAVAILABLE"}
    except Exception:
        # Optional inference cannot replace a classical candidate with a failure.
        # Never expose raw adapter exceptions (paths, image contents or secrets).
        metrics["learned"] = {"status": "unavailable", "reason": "LEARNED_RUNTIME_FAILURE"}
    return _result(method, metrics, [metrics["learned"]["reason"]])


def _select_candidates(attempts, thermal_size):
    rank = {"accepted": 2, "needs_review": 1, "rejected": 0}
    def quality(candidate):
        metrics = candidate["metrics"]
        if candidate["state"] == "rejected":
            return (0, 0., 0., 0., metrics.get("inlierCount", 0), metrics.get("matchCount", 0))
        coverage = min(metrics.get(key, {}).get("hullFraction", 0.)
                       for key in ("rgbSupport", "thermalSupport"))
        return (rank[candidate["state"]], -candidate["rmsePx"], coverage,
                metrics.get("inlierRatio", 0.), metrics.get("inlierCount", 0),
                metrics.get("matchCount", 0))

    selected = max(attempts, key=quality)
    # Arbitration must not rewrite an individual branch's measured verdict.
    best = {**selected, "metrics": dict(selected["metrics"]), "reasons": list(selected["reasons"])}
    best["metrics"]["candidateSelectionPolicy"] = "state_then_residual_then_coverage_then_support"
    supported = [r for r in attempts if r["homography"] is not None]
    if len(supported) >= 2:
        mappings = [_project(np.asarray(r["homography"]).reshape(3, 3), _GRID) for r in supported]
        disagreement = max(float(np.linalg.norm((a - b) * thermal_size, axis=1).max())
                           for i, a in enumerate(mappings) for b in mappings[i + 1:])
        best["metrics"]["automaticCandidateDisagreementThermalPx"] = disagreement
        if disagreement > 8:
            best["state"] = "needs_review"
            best["reasons"].append("AUTOMATIC_CANDIDATES_DISAGREE")
    best["metrics"]["attempts"] = [
        {"method": r["method"], "state": r["state"], "reasons": list(r["reasons"]),
         "matchCount": r["metrics"].get("matchCount", 0),
         "inlierCount": r["metrics"].get("inlierCount")}
        for r in attempts]
    return best


def register_pair(rgb_bytes: bytes, thermal_bytes: bytes, options: dict | None = None, *,
                  learned_enabled: bool = True) -> dict:
    """Register canonical PNGs. Options: mode=auto|control_points, points=[...].

    Point roles are explicit fit/check; each rgb/thermal pair is finite in [0,1].
    Invalid inputs and unsupported geometry return rejected, not an identity.
    No caller override of quality gates or external files/models is accepted.
    learned_enabled adds an optional automatic candidate; manual/invalid/blank
    inputs never invoke it. Optional local matches must pass the same public automatic
    gate. Parent jobs must pin VERSION plus adapter artifact identity and verify
    returned metrics.learned.weightsSha256 before consuming learned results.
    """
    metrics = _base_metrics()
    if options is None:
        options = {}
    if (not isinstance(options, dict) or set(options) - {"mode", "points"}
            or not isinstance(learned_enabled, bool)):
        return _result("none", metrics, ["OPTIONS_INVALID"])
    mode = options.get("mode", "auto")
    if mode not in ("auto", "control_points") or (mode == "auto" and options.get("points", []) != []):
        return _result("none", metrics, ["OPTIONS_INVALID"])
    method = "control_points" if mode == "control_points" else "sift"
    if mode == "control_points":
        metrics["rmseBasis"] = "independent_checks"
    images, sizes = [], []
    for name, content in (("rgb", rgb_bytes), ("thermal", thermal_bytes)):
        try:
            image, size = _read_png(content)
        except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
            return _result(method, metrics, ["INVALID_" + name.upper() + "_PNG"])
        images.append(image)
        sizes.append(size)
        metrics[name + "Size"] = list(size)
        metrics[name + "WorkingSize"] = [image.shape[1], image.shape[0]]
    rgb_size, thermal_size = sizes
    try:
        if mode == "control_points":
            try:
                rgb, thermal, check = _manual_points(options.get("points"))
            except ValueError as exc:
                return _result(method, metrics, [str(exc)])
            metrics["fitPointCount"], metrics["checkPointCount"] = len(rgb), len(check[0])
            return _evaluate(rgb, thermal, rgb_size, thermal_size, method, metrics, check)
        if any(float(image.std()) < 2. for image in images):
            return _result(method, metrics, ["BLANK_OR_LOW_TEXTURE_IMAGE"])
        attempts = []
        for representation in ("grayscale", "gradient"):
            first, second = images if representation == "grayscale" else [_gradient(i) for i in images]
            rgb, thermal, counts = _matches(first, second)
            base = {**metrics, "keypointCounts": counts}
            attempts.append(_evaluate(rgb, thermal, rgb_size, thermal_size,
                                      "sift_" + representation, base))
        learned = _learned_candidate(images, sizes) if learned_enabled else None
        if learned is not None:
            attempts.append(learned)
        best = _select_candidates(attempts, thermal_size)
        best["metrics"]["learned"] = ({**learned["metrics"]["learned"],
            "candidateState": learned["state"], "candidateReasons": list(learned["reasons"]),
            "selected": best["method"] == learned["method"] and best["homography"] is not None,
            "adapterInput": "percentile_grayscale_max_side_1280"}
            if learned is not None else {"status": "disabled", "selected": False})
        return best
    except (cv2.error, np.linalg.LinAlgError, FloatingPointError):
        return _result(method, metrics, ["REGISTRATION_NUMERICAL_FAILURE"])

