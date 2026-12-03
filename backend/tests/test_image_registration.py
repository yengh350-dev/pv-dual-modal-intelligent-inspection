"""Synthetic geometric evidence, not a claim of real RGB/thermal field accuracy."""
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import cv2
import numpy as np

from app.image_registration import (
    _geometry, _project, _residuals, evaluate_correspondences, register_pair,
)


TRANSFORM = np.array([[.90, .025, .03], [-.015, .92, .04], [.025, -.02, 1.]])
FIT = np.array([[.1, .1], [.5, .1], [.9, .1], [.9, .5],
                [.9, .9], [.5, .9], [.1, .9], [.1, .5]])
CHECK = np.array([[.30, .32], [.72, .68]])


def png(image):
    ok, encoded = cv2.imencode(".png", image)
    assert ok
    return encoded.tobytes()


def scene(seed=47, size=(640, 480)):
    rng = np.random.default_rng(seed)
    width, height = size
    result = np.full((height, width), 30, np.uint8)
    for _ in range(260):
        center = tuple(rng.integers([15, 15], [width - 15, height - 15]).tolist())
        radius = int(rng.integers(3, max(5, min(size) // 30)))
        value = int(rng.integers(60, 245))
        cv2.circle(result, center, radius, value, int(rng.choice([-1, 1, 2])), cv2.LINE_AA)
    for y in range(45, height - 30, 85):
        for x in range(30, width - 40, 100):
            text = str(int(rng.integers(100, 999)))
            cv2.putText(result, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, .45, 240, 1, cv2.LINE_AA)
    return result


def warp(image, matrix=TRANSFORM, size=(640, 480)):
    height, width = image.shape[:2]
    # API coordinates refer to edges; OpenCV warp coordinates refer to centers.
    to_edges = np.array([[1., 0, .5], [0, 1., .5], [0, 0, 1.]])
    to_centers = np.array([[1., 0, -.5], [0, 1., -.5], [0, 0, 1.]])
    pixel_matrix = (to_centers @ np.diag([*size, 1]) @ matrix
                    @ np.diag([1 / width, 1 / height, 1]) @ to_edges)
    return cv2.warpPerspective(image, pixel_matrix, size, borderValue=30)


def control_points(matrix=TRANSFORM, fit=FIT, checks=CHECK):
    result = []
    for role, points in (("fit", fit), ("check", checks)):
        for source, target in zip(points, _project(matrix, points)):
            result.append({"rgb": source.tolist(), "thermal": target.tolist(), "role": role})
    return result


class ImageRegistrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rgb = scene()
        cls.thermal = warp(cls.rgb)
        cls.rgb_png, cls.thermal_png = png(cls.rgb), png(cls.thermal)

    def setUp(self):
        from app.image_registration import _learned_matches
        self.native_learned_bridge = _learned_matches
        # Unit tests never load/download a model or depend on local optional weights.
        empty = np.empty((0, 2), dtype=np.float64)
        seam = patch("app.image_registration._learned_matches", return_value=(
            empty, empty, {"status": "unavailable", "reason": "TEST_ADAPTER_DISABLED"}))
        self.learned_stub = seam.start()
        self.addCleanup(seam.stop)

    def manual(self, points=None, rgb_size=(640, 480), thermal_size=(640, 480)):
        rgb = cv2.resize(self.rgb, rgb_size)
        thermal = warp(rgb, size=thermal_size)
        return register_pair(png(rgb), png(thermal), {
            "mode": "control_points", "points": control_points() if points is None else points})

    def assert_contract(self, result):
        self.assertEqual(set(result), {"version", "method", "state", "homography",
                                      "rmsePx", "reasons", "metrics", "boundary", "supportPolygons"})
        json.dumps(result, allow_nan=False)
        self.assertIn(result["state"], {"accepted", "needs_review", "rejected"})
        self.assertEqual(result["metrics"]["coveragePolicy"], "inlier_hull_only")
        if result["state"] == "rejected":
            self.assertIsNone(result["homography"])
            self.assertIsNone(result["supportPolygons"])
        else:
            self.assertEqual(len(result["homography"]), 9)
            self.assertEqual(set(result["supportPolygons"]), {"rgb", "thermal"})
            for hull in result["supportPolygons"].values():
                polygon = np.asarray(hull)
                self.assertGreaterEqual(len(polygon), 3)
                self.assertTrue(np.all((polygon >= 0) & (polygon <= 1)))
                self.assertTrue(cv2.isContourConvex(polygon.astype(np.float32)))
        self.assertIn("only within both fit-inlier support hulls", result["boundary"])
        if result["state"] == "accepted":
            self.assertLessEqual(result["rmsePx"], 3.)
        self.assertIn("Spatial candidate only", result["boundary"])
        self.assertIn("not independent physical proof", result["boundary"])

    def assert_mapping(self, result, expected=TRANSFORM, size=(640, 480), tolerance=1.5):
        self.assert_contract(result)
        self.assertEqual(result["state"], "accepted", result)
        recovered = np.asarray(result["homography"]).reshape(3, 3)
        points = np.concatenate((FIT, CHECK))
        error = np.linalg.norm((_project(recovered, points) - _project(expected, points)) * size, axis=1)
        self.assertLess(float(error.max()), tolerance, result)

    def test_auto_recovers_real_projective_warp(self):
        result = register_pair(self.rgb_png, self.thermal_png)
        self.assert_mapping(result)
        self.assertGreaterEqual(result["metrics"]["inlierCount"], 20)
        self.assertGreaterEqual(result["metrics"]["rgbSupport"]["hullFraction"], .2)
        self.assertGreaterEqual(result["metrics"]["thermalSupport"]["hullFraction"], .2)
        self.assertEqual(result["metrics"]["rmseBasis"], "auto_inliers")
        self.assertNotIn("qualityPercent", result)

    def test_auto_accepts_pydantic_empty_point_list(self):
        result = register_pair(self.rgb_png, self.thermal_png, {"mode": "auto", "points": []})
        self.assert_mapping(result)
        self.assertEqual(result, register_pair(self.rgb_png, self.thermal_png))

    def test_manual_small_blank_images_accept_supplied_landmarks(self):
        blank = png(np.zeros((48, 64), np.uint8))
        points = control_points(np.eye(3), fit=FIT[[0, 1, 2, 4, 5, 6]])
        result = register_pair(blank, blank, {"mode": "control_points", "points": points})
        self.assert_mapping(result, expected=np.eye(3), size=(64, 48), tolerance=.01)
        self.assertEqual(result["metrics"]["fitPointCount"], 6)
        self.assertEqual(result["metrics"]["checkPointCount"], 2)

    def band_points(self, matrix=TRANSFORM):
        fit = np.array([[.20, .39], [.51, .39], [.82, .39],
                        [.20, .65], [.51, .65], [.82, .65]])
        checks = np.array([[.27, .46], [.75, .59]])
        return control_points(matrix, fit=fit, checks=checks)

    def test_manual_panel_band_accepts_only_fit_inlier_hulls(self):
        points = self.band_points()
        result = self.manual(points)
        self.assert_mapping(result, tolerance=.01)
        self.assertEqual(result["metrics"]["inlierCount"], 6)
        self.assertLess(result["metrics"]["rgbSupport"]["hullFraction"], .20)
        self.assertLess(result["metrics"]["rgbSupport"]["span"][1], .45)
        for name in ("rgb", "thermal"):
            expected = cv2.convexHull(np.array([p[name] for p in points[:6]], np.float32))
            hull = np.asarray(result["supportPolygons"][name], np.float32)
            self.assertAlmostEqual(cv2.contourArea(hull), cv2.contourArea(expected), places=6)
            for vertex in result["supportPolygons"][name]:
                self.assertIn(vertex, [p[name] for p in points[:6]])
            # The image top/bottom and full-frame corners have no regional support.
            for outside in ((.5, .05), (.5, .95), (0., 0.), (1., 1.)):
                self.assertLess(cv2.pointPolygonTest(hull, outside, False), 0)
        checks = result["metrics"]["independentCheck"]
        self.assertEqual(checks["insideRgbFitHull"], [True, True])
        self.assertEqual(checks["insideThermalFitHull"], [True, True])
        self.assertFalse(checks["expandsSupport"])

    def test_manual_band_wrong_check_is_held_without_usable_roi(self):
        points = self.band_points()
        points[-1]["thermal"][0] += .06
        result = self.manual(points)
        self.assert_contract(result)
        self.assertEqual(result["state"], "rejected")
        self.assertIn("INDEPENDENT_CHECK_FAILED", result["reasons"])

    def test_manual_band_out_of_region_check_mismatch_rejects(self):
        points = self.band_points()
        points[-1]["thermal"][1] = .1
        result = self.manual(points)
        self.assert_contract(result)
        self.assertEqual(result["state"], "rejected")
        self.assertIn("INDEPENDENT_CHECK_FAILED", result["reasons"])
        self.assertFalse(result["metrics"]["independentCheck"]["insideThermalFitHull"][-1])

    def test_correct_outside_checks_never_expand_fit_support(self):
        points = self.band_points()
        baseline = self.manual(points)
        fit = np.array([p["rgb"] for p in points[:6]])
        points = control_points(fit=fit, checks=np.array([[.25, .18], [.75, .85]]))
        result = self.manual(points)
        self.assert_mapping(result, tolerance=.01)
        self.assertEqual(result["supportPolygons"], baseline["supportPolygons"])
        self.assertEqual(result["metrics"]["independentCheck"]["insideRgbFitHull"], [False, False])
        self.assertEqual(result["metrics"]["independentCheck"]["insideThermalFitHull"], [False, False])

    def test_manual_band_outlier_does_not_expand_roi(self):
        points = self.band_points()
        points.insert(6, {"role": "fit", "rgb": [.03, .03], "thermal": [.9, .15]})
        result = self.manual(points)
        self.assert_contract(result)
        self.assertEqual(result["state"], "needs_review", result)
        self.assertEqual(result["metrics"]["fitOutlierIndices"], [6])
        for name in ("rgb", "thermal"):
            self.assertNotIn(points[6][name], result["supportPolygons"][name])
            for vertex in result["supportPolygons"][name]:
                self.assertIn(vertex, [p[name] for p in points[:6]])

    def test_manual_thin_band_still_rejects(self):
        for height in (0., .02, .08):
            points = self.band_points()
            fit = np.array([p["rgb"] for p in points[:6]])
            fit[:, 1] = .5 + (fit[:, 1] - .5) * height
            points = control_points(fit=fit)
            result = self.manual(points)
            self.assert_contract(result)
            self.assertEqual(result["state"], "rejected", result)

    def test_manual_region_and_auto_keep_distinct_coverage_gates(self):
        from app.image_registration import _evaluate
        fit = np.array([(x, y) for x in np.linspace(.2, .82, 7)
                        for y in np.linspace(.39, .65, 4)])
        thermal = _project(TRANSFORM, fit)
        result = _evaluate(fit, thermal, (640, 480), (640, 480), "sift_grayscale",
                           {"coveragePolicy": "inlier_hull_only"})
        self.assert_contract(result)
        self.assertEqual(result["state"], "rejected")
        self.assertGreaterEqual(result["metrics"]["inlierCount"], 20)
        self.assertIn("LOW_SPATIAL_COVERAGE", result["reasons"])

    def test_point_limit_matches_pair_api(self):
        result = self.manual(control_points() * 5)
        self.assertEqual(result["state"], "rejected")

    def test_auto_gradient_handles_polarity_reversal(self):
        thermal = cv2.GaussianBlur(255 - self.thermal, (3, 3), .6)
        result = register_pair(self.rgb_png, png(thermal))
        self.assert_mapping(result, tolerance=2.)
        self.assertEqual(result["method"], "sift_gradient")

    def test_auto_blank_unrelated_and_repetitive_images_reject(self):
        repeated = np.full_like(self.rgb, 30)
        for y in range(20, 460, 30):
            for x in range(20, 620, 30):
                cv2.rectangle(repeated, (x, y), (x + 16, y + 16), 220, 2)
        cases = [
            (png(np.zeros_like(self.rgb)), self.thermal_png),
            (self.rgb_png, png(np.full_like(self.rgb, 150))),
            (self.rgb_png, png(scene(981))),
            (png(repeated), png(warp(repeated))),
        ]
        for first, second in cases:
            with self.subTest(case=cases.index((first, second))):
                result = register_pair(first, second)
                self.assert_contract(result)
                self.assertEqual(result["state"], "rejected", result)
                self.assertTrue(result["reasons"])

    def test_auto_shared_small_patch_is_not_whole_image_registration(self):
        rgb = np.full_like(self.rgb, 30)
        rgb[160:320, 220:420] = scene(26, (200, 160))
        result = register_pair(png(rgb), png(warp(rgb)))
        self.assertEqual(result["state"], "rejected", result)
        self.assertIn("LOW_SPATIAL_COVERAGE", result["reasons"])

    def test_auto_downsampling_and_unequal_sizes_preserve_normalized_mapping(self):
        rgb = scene(47, (1920, 1440))
        thermal_size = (960, 720)
        result = register_pair(png(rgb), png(warp(rgb, size=thermal_size)))
        self.assert_mapping(result, size=thermal_size, tolerance=2.)
        self.assertEqual(result["metrics"]["rgbSize"], [1920, 1440])
        self.assertEqual(result["metrics"]["rgbWorkingSize"], [1280, 960])
        self.assertEqual(result["metrics"]["thermalSize"], list(thermal_size))
        self.assertTrue(all(max(result["metrics"][key]) <= 1280
                            for key in ("rgbWorkingSize", "thermalWorkingSize")))

    def test_auto_deterministic_in_concurrent_calls(self):
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: register_pair(self.rgb_png, self.thermal_png), range(2)))
        self.assertEqual(results[0], results[1])
        self.assert_mapping(results[0])

    def test_manual_actual_projective_landmarks_and_independent_metrics(self):
        result = self.manual()
        self.assert_mapping(result, tolerance=.01)
        self.assertEqual(result["method"], "control_points")
        self.assertEqual(result["metrics"]["rmseBasis"], "independent_checks")
        self.assertEqual(result["metrics"]["independentCheck"]["count"], 2)
        self.assertEqual(result["rmsePx"], result["metrics"]["independentCheck"]["symmetricRmseThermalPx"])

    def test_manual_exact_minimum_six_fit_two_check(self):
        result = self.manual(control_points(fit=FIT[[0, 1, 2, 4, 5, 6]]))
        self.assert_mapping(result, tolerance=.01)

    def test_manual_wrong_independent_checks_reject(self):
        points = control_points()
        points[-1]["thermal"][0] += .06
        result = self.manual(points)
        self.assert_contract(result)
        self.assertEqual(result["state"], "rejected")
        self.assertIn("INDEPENDENT_CHECK_FAILED", result["reasons"])
        self.assertGreater(result["metrics"]["independentCheck"]["symmetricMaxThermalPx"], 30)
        self.assertLess(result["metrics"]["fit"]["symmetricRmseThermalPx"], .01)

    def test_manual_check_does_not_influence_fit(self):
        baseline = self.manual()
        points = control_points()
        for point in points[-2:]:
            point["thermal"][0] += 4 / 640
        result = self.manual(points)
        self.assertEqual(result["state"], "needs_review", result)
        self.assertIn("INDEPENDENT_CHECK_REQUIRES_REVIEW", result["reasons"])
        np.testing.assert_allclose(result["homography"], baseline["homography"], rtol=0, atol=1e-12)
        self.assertAlmostEqual(result["rmsePx"], 4., delta=.03)

    def test_manual_outliers_are_reported_and_require_review(self):
        points = control_points()
        points[1]["thermal"] = [.22, .7]
        points[5]["thermal"] = [.8, .3]
        result = self.manual(points)
        self.assert_contract(result)
        self.assertEqual(result["state"], "needs_review", result)
        self.assertEqual(result["metrics"]["excludedFitCount"], 2)
        self.assertEqual(result["metrics"]["fitOutlierIndices"], [1, 5])
        self.assertIn("FIT_OUTLIERS_REQUIRE_REVIEW", result["reasons"])
        self.assertLess(result["rmsePx"], .01)

    def test_manual_collinear_or_clustered_landmarks_reject(self):
        for fit in (np.array([[x, x] for x in np.linspace(.1, .9, 8)]),
                    FIT * .2 + .4):
            result = self.manual(control_points(fit=fit))
            self.assert_contract(result)
            self.assertEqual(result["state"], "rejected", result)

    def test_manual_checks_must_be_held_out_and_dispersed(self):
        cases = [
            control_points(checks=FIT[:2]),
            control_points(checks=np.array([[.31, .31], [.32, .34]])),
        ]
        for points, reason in zip(cases, ("CONTROL_POINTS_NOT_INDEPENDENT", "CHECK_POINTS_NOT_DISPERSED")):
            result = self.manual(points)
            self.assertEqual(result["state"], "rejected")
            self.assertIn(reason, result["reasons"])

    def test_errors_are_original_thermal_pixels_at_unequal_resolutions(self):
        points = control_points()
        for point in points[-2:]:
            point["thermal"][0] += 2 / 320
        result = self.manual(points, rgb_size=(1600, 1200), thermal_size=(320, 240))
        self.assert_mapping(result, size=(320, 240), tolerance=.01)
        check = result["metrics"]["independentCheck"]
        self.assertAlmostEqual(check["forwardRmseThermalPx"], 2., delta=.001)
        self.assertAlmostEqual(result["rmsePx"], 2., delta=.01)
        self.assertGreater(check["backwardRmseRgbPx"], 10)
        self.assertAlmostEqual(check["backwardRmseThermalPx"], 2., delta=.01)

    def test_normalized_mapping_is_invariant_to_image_resolution(self):
        first = self.manual(rgb_size=(640, 480), thermal_size=(320, 240))
        second = self.manual(rgb_size=(1280, 960), thermal_size=(640, 480))
        self.assert_mapping(first, size=(320, 240), tolerance=.01)
        self.assert_mapping(second, size=(640, 480), tolerance=.01)
        np.testing.assert_allclose(first["homography"], second["homography"], atol=1e-6)

    def test_symmetric_metric_transports_inverse_error_to_thermal_frame(self):
        matrix = np.array([[.7, .05, .1], [0, .8, .1], [0, 0, 1.]])
        target = _project(matrix, CHECK)
        target[:, 0] += 3 / 320
        values, metrics = _residuals(matrix, CHECK, target, (1600, 1200), (320, 240))
        np.testing.assert_allclose(values, 3., atol=1e-10)
        self.assertAlmostEqual(metrics["symmetricRmseThermalPx"], 3.)
        self.assertGreater(metrics["backwardRmseRgbPx"], 20)

    def test_homography_gate_detects_interior_boundary_and_inverse_poles(self):
        matrices = [
            np.array([[.3, 0, 0], [0, .3, 0], [-2., 0, 1.]]),
            np.array([[.3, 0, 0], [0, .3, 0], [-1., 0, 1.]]),
            np.array([[1., 0, 0], [0, 1., 0], [2., 0, 1.]]),
        ]
        for matrix in matrices:
            candidate, _, reasons = _geometry(matrix)
            self.assertIsNone(candidate)
            self.assertIn("HOMOGRAPHY_POLE", reasons)

    def test_homography_gate_rejects_near_pole_nonfinite_singular_reflection_and_no_overlap(self):
        matrices = [
            np.array([[.3, 0, 0], [0, .3, 0], [-.99, 0, 1.]]),
            np.full((3, 3), np.nan),
            np.zeros((3, 3)),
            np.array([[-1., 0, 1.], [0, 1., 0], [0, 0, 1.]]),
            np.array([[1., 0, 3.], [0, 1., 0], [0, 0, 1.]]),
            np.diag([.01, .01, 1.]),
        ]
        for matrix in matrices:
            candidate, metrics, reasons = _geometry(matrix)
            self.assertIsNone(candidate)
            self.assertTrue(reasons)
            json.dumps(metrics, allow_nan=False)

    def test_supplied_landmarks_cannot_authorize_pole_mapping(self):
        # Fit points can look locally plausible while an unsampled pole crosses the viewport.
        matrix = np.array([[.1, 0, .05], [0, .5, .05], [-1.2, 0, 1.]])
        points = control_points(matrix, fit=FIT * [.45, .75],
                                checks=np.array([[.12, .15], [.35, .75]]))
        result = self.manual(points)
        self.assertEqual(result["state"], "rejected")
        self.assertIsNone(result["homography"])
        self.assertIn("HOMOGRAPHY_POLE", result["reasons"])

    def test_clean_transform_predicts_points_excluded_from_each_fit(self):
        rgb, thermal = self.correspondence_grid()
        result = evaluate_correspondences(rgb, thermal, (960,720), (640,480))
        self.assertEqual(result["state"], "accepted", result["reasons"])
        hold = result["metrics"]["spatialHoldout"]
        self.assertEqual(hold["testedCount"], len(rgb))
        self.assertEqual(hold["testedSectors"], 4)
        for fold in hold["folds"]:
            self.assertEqual(fold["testCount"] + fold["trainCount"], len(rgb))
            self.assertLess(fold["medianThermalPx"], .01)

    def test_local_row_offset_fails_even_when_full_fit_residual_is_low(self):
        rgb, thermal = self.correspondence_grid()
        middle = np.median(rgb, axis=0)
        affected = (rgb[:, 0] >= middle[0]) & (rgb[:, 1] >= middle[1])
        thermal[affected, 0] += 12 / 640
        result = evaluate_correspondences(rgb, thermal, (640,480), (640,480))
        self.assertEqual(result["state"], "needs_review", result["reasons"])
        self.assertLess(result["rmsePx"], .1)
        self.assertIn("SPATIAL_HOLDOUT_REQUIRES_REVIEW", result["reasons"])
        fold = result["metrics"]["spatialHoldout"]["folds"][3]
        self.assertGreater(fold["medianThermalPx"], 11.9)

    def test_invalid_input_is_strict_json_without_identity_fallback(self):
        cases = [
            (b"not PNG", self.thermal_png, None),
            (self.rgb_png, self.thermal_png[:60], None),
            (self.rgb_png, self.thermal_png, {"mode": "guess"}),
            (self.rgb_png, self.thermal_png, {"mode": "auto", "points": control_points()}),
            (self.rgb_png, self.thermal_png, {"mode": "control_points", "points": []}),
            (self.rgb_png, self.thermal_png, {"threshold": 100}),
        ]
        for first, second, options in cases:
            result = register_pair(first, second, options)
            self.assert_contract(result)
            self.assertEqual(result["state"], "rejected")
            self.assertIsNone(result["rmsePx"])
        for value in (float("nan"), float("inf"), -.1, 1.1, True, "0.5"):
            points = control_points()
            points[0]["rgb"][0] = value
            result = self.manual(points)
            self.assert_contract(result)
            self.assertIn("CONTROL_POINTS_INVALID", result["reasons"])

    def test_minimum_point_counts_cannot_be_replaced_by_duplicates(self):
        points = control_points()
        points[1] = dict(points[0])
        result = self.manual(points)
        self.assertIn("CONTROL_POINTS_NOT_INDEPENDENT", result["reasons"])

    def test_uint16_png_is_decoded_without_saturating_features(self):
        result = register_pair(png(self.rgb.astype(np.uint16) * 257),
                               png(self.thermal.astype(np.uint16) * 257))
        self.assert_mapping(result)

    def test_unestimated_inlier_count_is_null_not_measured_zero(self):
        with patch("app.image_registration._matches", return_value=(
                np.empty((0, 2)), np.empty((0, 2)), [100, 100])):
            result = register_pair(self.rgb_png, self.thermal_png)
        self.assertEqual(result["state"], "rejected")
        for attempt in result["metrics"]["attempts"]:
            self.assertIsNone(attempt["inlierCount"])
        self.assertIsNone(result["rmsePx"])

    def correspondence_grid(self):
        rgb = np.array([(x, y) for y in np.linspace(.08, .92, 7)
                        for x in np.linspace(.08, .92, 8)])
        return rgb, _project(TRANSFORM, rgb)

    def test_public_correspondences_recover_geometry_with_outliers(self):
        rgb, thermal = self.correspondence_grid()
        thermal += np.random.default_rng(12).normal(0, .3, thermal.shape) / (640, 480)
        thermal[:8] = thermal[:8][::-1]
        result = evaluate_correspondences(rgb, thermal, (1280, 960), (640, 480), method="loftr_test")
        self.assert_mapping(result, tolerance=1.)
        self.assertEqual(result["method"], "loftr_test")
        self.assertEqual(result["metrics"]["rmseBasis"], "auto_inliers")
        self.assertEqual(result["metrics"]["inputMatchCount"], 56)
        self.assertGreaterEqual(result["metrics"]["excludedFitCount"], 8)
        self.assertEqual(result, evaluate_correspondences(
            rgb, thermal, (1280, 960), (640, 480), method="loftr_test"))

    def test_public_correspondences_reject_bad_shapes_values_and_sizes(self):
        rgb, thermal = self.correspondence_grid()
        invalid = [rgb * 640, np.full_like(rgb, np.nan), np.full_like(rgb, np.inf),
                   np.full_like(rgb, True, dtype=bool), rgb.astype(str), rgb[:, :1],
                   np.zeros((2001, 2)), [[0., .5], [.2]], np.array(1.), None]
        for points in invalid:
            result = evaluate_correspondences(points, thermal, (640, 480), (640, 480))
            self.assert_contract(result)
            self.assertEqual(result["state"], "rejected")
        for size in ((0, 480), (640., 480.), (True, True), (10000, 10000), (640,), None):
            result = evaluate_correspondences(rgb, thermal, size, (640, 480))
            self.assertEqual(result["state"], "rejected")
        result = evaluate_correspondences(rgb, thermal[:-1], (640, 480), (640, 480))
        self.assertIn("CORRESPONDENCE_LENGTH_MISMATCH", result["reasons"])
        result = evaluate_correspondences([], [], (640, 480), (640, 480))
        self.assertIn("INSUFFICIENT_GEOMETRY_SUPPORT", result["reasons"])

    def test_public_correspondences_duplicates_cannot_inflate_support(self):
        rgb, thermal = self.correspondence_grid()
        result = evaluate_correspondences(np.repeat(rgb[:8], 10, axis=0),
                                           np.repeat(thermal[:8], 10, axis=0),
                                           (640, 480), (640, 480))
        self.assert_contract(result)
        self.assertEqual(result["state"], "rejected")
        self.assertEqual(result["metrics"]["discardedDuplicateCount"], 72)
        self.assertEqual(result["metrics"]["matchCount"], 8)

    def test_public_correspondences_keep_strict_automatic_coverage(self):
        rgb, _ = self.correspondence_grid()
        rgb[:, 1] = .39 + rgb[:, 1] * .26
        result = evaluate_correspondences(rgb, _project(TRANSFORM, rgb), (640, 480), (640, 480))
        self.assert_contract(result)
        self.assertEqual(result["state"], "rejected")
        self.assertIn("LOW_SPATIAL_COVERAGE", result["reasons"])

    def test_public_correspondences_use_original_thermal_pixel_errors(self):
        rgb, thermal = self.correspondence_grid()
        thermal += np.random.default_rng(32).normal(0, .4, thermal.shape) / (640, 480)
        result = evaluate_correspondences(rgb, thermal, (3840, 2880), (640, 480))
        self.assert_mapping(result, tolerance=1.)
        self.assertEqual(result["metrics"]["rgbWorkingSize"], [1280, 960])
        self.assertEqual(result["metrics"]["errorFrame"], "thermal_original_pixels")
        self.assertLess(result["rmsePx"], 1.)
        self.assertGreater(result["metrics"]["fit"]["backwardRmseRgbPx"], 2.)

    def test_public_correspondences_cannot_bypass_full_view_pole_gate(self):
        rgb = np.array([(x, y) for y in np.linspace(.08, .7, 6)
                        for x in np.linspace(.05, .4, 6)])
        pole = np.array([[.1, 0, .05], [0, .5, .05], [-1.2, 0, 1.]])
        result = evaluate_correspondences(rgb, _project(pole, rgb), (640, 480), (640, 480))
        self.assert_contract(result)
        self.assertEqual(result["state"], "rejected")
        self.assertIn("HOMOGRAPHY_POLE", result["reasons"])

    def learned_payload(self, points=None, thermal=None):
        if points is None:
            points, thermal = self.correspondence_grid()
        return points, thermal, {"status": "available", "method": "loftr_outdoor_cpu",
                                 "weightsSha256": "a" * 64, "scoreIsProbability": False}

    def test_learned_fallback_uses_public_gate_and_records_artifact_identity(self):
        from app import image_registration as module
        self.learned_stub.return_value = self.learned_payload()
        with patch("app.image_registration._matches", return_value=(
                np.empty((0, 2)), np.empty((0, 2)), [100, 100])), patch(
                    "app.image_registration.evaluate_correspondences",
                    wraps=module.evaluate_correspondences) as gate:
            result = register_pair(self.rgb_png, self.thermal_png)
        self.assert_mapping(result, tolerance=.01)
        self.assertEqual(result["method"], "loftr_outdoor_cpu")
        self.assertEqual(result["metrics"]["learned"]["weightsSha256"], "a" * 64)
        gate.assert_called_once()
        self.learned_stub.assert_called_once()

    def test_learned_unavailable_preserves_classical_and_disable_skips_adapter(self):
        result = register_pair(self.rgb_png, self.thermal_png)
        self.assert_mapping(result)
        self.assertFalse(result["metrics"]["learned"]["selected"])
        self.learned_stub.assert_called_once()
        self.learned_stub.reset_mock()
        with patch("app.image_registration._matches", return_value=(
                np.empty((0, 2)), np.empty((0, 2)), [100, 100])):
            result = register_pair(self.rgb_png, self.thermal_png, learned_enabled=False)
        self.assertEqual(result["state"], "rejected")
        self.assertEqual(result["metrics"]["learned"]["status"], "disabled")
        self.learned_stub.assert_not_called()

    def test_manual_blank_invalid_never_invoke_learned(self):
        self.assert_mapping(self.manual(), tolerance=.01)
        blank = png(np.zeros_like(self.rgb))
        self.assertEqual(register_pair(blank, blank)["state"], "rejected")
        self.assertEqual(register_pair(b"bad", self.thermal_png)["state"], "rejected")
        self.assertEqual(register_pair(self.rgb_png, self.thermal_png,
                                       learned_enabled="yes")["state"], "rejected")
        self.learned_stub.assert_not_called()

    def test_learned_failure_is_reported_without_exposing_exception(self):
        self.learned_stub.side_effect = RuntimeError("private-path-must-not-escape")
        with patch("app.image_registration._matches", return_value=(
                np.empty((0, 2)), np.empty((0, 2)), [100, 100])):
            result = register_pair(self.rgb_png, self.thermal_png)
        self.assert_contract(result)
        self.assertEqual(result["state"], "rejected")
        self.assertEqual(result["metrics"]["learned"]["reason"], "LEARNED_RUNTIME_FAILURE")
        self.assertNotIn("private-path", json.dumps(result))

    def test_learned_confidence_does_not_bypass_geometry(self):
        rgb, _ = self.correspondence_grid()
        rgb[:, 1] = .39 + rgb[:, 1] * .26
        self.learned_stub.return_value = self.learned_payload(rgb, _project(TRANSFORM, rgb))
        with patch("app.image_registration._matches", return_value=(
                np.empty((0, 2)), np.empty((0, 2)), [100, 100])):
            result = register_pair(self.rgb_png, self.thermal_png)
        self.assert_contract(result)
        self.assertEqual(result["state"], "rejected")
        self.assertIn("LOW_SPATIAL_COVERAGE", result["reasons"])

    def test_learned_correspondences_are_bounded_before_public_gate(self):
        from app import image_registration as module
        rgb, thermal = self.correspondence_grid()
        self.learned_stub.return_value = self.learned_payload(
            np.tile(rgb, (40, 1)), np.tile(thermal, (40, 1)))
        with patch("app.image_registration._matches", return_value=(
                np.empty((0, 2)), np.empty((0, 2)), [100, 100])), patch(
                    "app.image_registration.evaluate_correspondences",
                    wraps=module.evaluate_correspondences) as gate:
            result = register_pair(self.rgb_png, self.thermal_png)
        self.assert_mapping(result, tolerance=.01)
        self.assertEqual(len(gate.call_args.args[0]), 2000)
        self.assertEqual(result["metrics"]["learned"]["truncatedCorrespondenceCount"], 240)
        self.assertEqual(result["metrics"]["inlierCount"], 56)

    def test_learned_rejection_preserves_accepted_classical_candidate(self):
        rgb, _ = self.correspondence_grid()
        rgb[:, 1] = .39 + rgb[:, 1] * .26
        self.learned_stub.return_value = self.learned_payload(rgb, _project(TRANSFORM, rgb))
        result = register_pair(self.rgb_png, self.thermal_png)
        self.assert_mapping(result)
        self.assertTrue(result["method"].startswith("sift_"))
        self.assertEqual(result["metrics"]["learned"]["candidateState"], "rejected")
        self.assertFalse(result["metrics"]["learned"]["selected"])

    def test_learned_available_candidate_compared_even_when_classical_passes(self):
        rgb, _ = self.correspondence_grid()
        shifted = TRANSFORM.copy()
        shifted[0, 2] += .04
        self.learned_stub.return_value = self.learned_payload(rgb, _project(shifted, rgb))
        result = register_pair(self.rgb_png, self.thermal_png)
        self.assert_contract(result)
        self.assertEqual(result["state"], "needs_review")
        self.assertIn("AUTOMATIC_CANDIDATES_DISAGREE", result["reasons"])
        self.assertGreater(result["metrics"]["automaticCandidateDisagreementThermalPx"], 8.)
        self.learned_stub.assert_called_once()

    def test_latest_adapter_unavailable_exception_keeps_stable_reason(self):
        from app.learned_registration import LearnedRegistrationUnavailable
        for reason in ("LEARNED_WEIGHTS_MISSING", "LEARNED_DEPENDENCY_UNAVAILABLE",
                       "LEARNED_MODEL_CHANGED", "LEARNED_RUNTIME_FAILURE"):
            with patch("app.image_registration._learned_matches", side_effect=self.native_learned_bridge), patch(
                    "app.learned_registration.learned_matches",
                    side_effect=LearnedRegistrationUnavailable(reason)):
                result = register_pair(self.rgb_png, self.thermal_png)
            self.assert_mapping(result)
            self.assertEqual(result["metrics"]["learned"]["status"], "unavailable")
            self.assertEqual(result["metrics"]["learned"]["reason"], reason)
            self.assertFalse(result["metrics"]["learned"]["selected"])
            attempt = result["metrics"]["attempts"][-1]
            self.assertEqual(attempt["method"], "loftr_outdoor_cpu")
            self.assertEqual(attempt["reasons"], [reason])

    def test_latest_adapter_exception_cannot_leak_unrecognized_text(self):
        from app.learned_registration import LearnedRegistrationUnavailable
        with patch("app.image_registration._learned_matches", side_effect=self.native_learned_bridge), patch(
                "app.learned_registration.learned_matches",
                side_effect=LearnedRegistrationUnavailable("private-path-or-credential")):
            result = register_pair(self.rgb_png, self.thermal_png)
        self.assert_mapping(result)
        self.assertEqual(result["metrics"]["learned"]["reason"], "LEARNED_RUNTIME_FAILURE")
        self.assertNotIn("private-path-or-credential", json.dumps(result))

    def test_learned_unknown_none_and_missing_identity_preserve_classical(self):
        rgb, thermal = self.correspondence_grid()
        for payload in (None, (None, None, None), (rgb, thermal, {"status": "available"}),
                        (None, None, {"status": "unavailable", "reason": "LEARNED_WEIGHTS_MISSING"})):
            self.learned_stub.return_value = payload
            result = register_pair(self.rgb_png, self.thermal_png)
            self.assert_mapping(result)
            self.assertEqual(result["metrics"]["learned"]["status"], "unavailable")
            self.assertFalse(result["metrics"]["learned"]["selected"])

    def test_candidate_quality_prefers_residual_over_dense_match_count(self):
        from copy import deepcopy
        from app.image_registration import _select_candidates
        rgb, thermal = self.correspondence_grid()
        baseline = evaluate_correspondences(rgb, thermal, (640, 480), (640, 480), method="sift_grayscale")
        dense = deepcopy(baseline)
        baseline["rmsePx"] = .5
        dense["method"], dense["rmsePx"] = "loftr_outdoor_cpu", 2.
        dense["metrics"]["inlierCount"] = 1000
        result = _select_candidates([dense, baseline], (640, 480))
        self.assertEqual(result["method"], "sift_grayscale")
        self.assertEqual(result["state"], "accepted")

    def test_learned_cannot_overrule_classical_disagreement(self):
        from app import image_registration as module
        evaluate = module._evaluate
        self.learned_stub.return_value = self.learned_payload()

        def conflicting(*args, **kwargs):
            result = evaluate(*args, **kwargs)
            if result["method"] == "sift_gradient" and result["homography"] is not None:
                result["homography"][2] += .05
            return result

        with patch("app.image_registration._evaluate", side_effect=conflicting):
            result = register_pair(self.rgb_png, self.thermal_png)
        self.assert_contract(result)
        self.assertEqual(result["state"], "needs_review")
        self.assertIn("AUTOMATIC_CANDIDATES_DISAGREE", result["reasons"])
        self.assertEqual(len(result["metrics"]["attempts"]), 3)
        self.learned_stub.assert_called_once()

    def test_automatic_candidate_disagreement_requires_review(self):
        # Exercise arbitration independently of feature extraction: repeated panels
        # can support incompatible, individually plausible transforms.
        from app import image_registration as module
        evaluate = module._evaluate

        def conflicting(*args, **kwargs):
            result = evaluate(*args, **kwargs)
            if result["method"] == "sift_gradient" and result["homography"] is not None:
                result["homography"][2] += .05
            return result

        with patch("app.image_registration._evaluate", side_effect=conflicting):
            result = register_pair(self.rgb_png, self.thermal_png)
        self.assertEqual(result["state"], "needs_review", result)
        self.assertIn("AUTOMATIC_CANDIDATES_DISAGREE", result["reasons"])
        self.assertGreater(result["metrics"]["automaticCandidateDisagreementThermalPx"], 8)


if __name__ == "__main__":
    unittest.main()

