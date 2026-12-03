import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import torch
from PIL import Image

from app.sliced_inference import sliced_predict, POLICY, InferenceInterrupted
from app.vision_geometry import serialize_detections


def boxes(values, shape=(320, 320)):
    return SimpleNamespace(orig_shape=shape, boxes=SimpleNamespace(
        xyxy=torch.tensor([row[:4] for row in values]).reshape(-1, 4),
        conf=torch.tensor([row[4] for row in values]), cls=torch.tensor([row[5] for row in values])))


class SlicedTests(unittest.TestCase):
    names = ["GB", "hotspot", "PID", "diode", "zhedang"]

    def test_original_coordinates_deduplication_bgr_and_other_classes(self):
        image = Image.new("RGB", (640, 640), "red")
        def predict(source, **kwargs):
            self.assertFalse(kwargs["rect"])
            if isinstance(source, Image.Image):
                return [boxes([[250, 100, 270, 120, .8, 1], [10, 10, 80, 80, .6, 2]], (640, 640))]
            self.assertEqual(source[0][0, 0].tolist(), [0, 0, 255])
            return [boxes([[50, 100, 70, 120, .7, 1], [0, 0, 20, 20, .9, 2]]),
                    boxes([[290, 290, 319, 319, .85, 1]])]
        with patch("sahi.slicing.get_slice_bboxes", return_value=[[200, 0, 520, 320], [300, 320, 620, 640]]):
            result, info = sliced_predict(SimpleNamespace(predict=predict), image, self.names, 416, .4, .7)
        detections, rejected = serialize_detections(result, self.names)
        self.assertEqual(rejected, 0)
        self.assertEqual(len(detections), 3)
        self.assertEqual(sum(d["className"] == "PID" for d in detections), 1)
        hotspot = [d for d in detections if d["className"] == "hotspot"]
        self.assertEqual(hotspot[0]["box"], {"x1": 590., "y1": 610., "x2": 619., "y2": 639.})
        self.assertEqual(info["slices"], 2)

    def test_single_candidate_and_empty_result_are_supported(self):
        for values in ([], [[10, 10, 20, 20, .8, 1]]):
            model = SimpleNamespace(predict=lambda **kwargs: [boxes(values)])
            result, info = sliced_predict(model, Image.new("RGB", (320, 320)), self.names, 416, .4, .7)
            self.assertEqual(len(serialize_detections(result, self.names)[0]), len(values))
            self.assertEqual(info["slices"], 1)

    def test_slice_limit_is_checked_before_allocating_or_inference(self):
        with patch("sahi.slicing.get_slice_bboxes", return_value=[None] * 65), patch("sahi.slicing.slice_image") as slicer:
            with self.assertRaisesRegex(ValueError, "SLICING_LIMIT_EXCEEDED"):
                sliced_predict(None, Image.new("RGB", (640, 640)), self.names, 416, .4, .7)
            slicer.assert_not_called()

    def test_cancellation_before_model_and_between_batches(self):
        model = SimpleNamespace(predict=lambda **kwargs: [boxes([])])
        with self.assertRaises(InferenceInterrupted):
            sliced_predict(model, Image.new("RGB", (640, 640)), self.names, 416, .4, .7, lambda: True)
        checks = iter([False, True])
        with self.assertRaises(InferenceInterrupted):
            sliced_predict(model, Image.new("RGB", (640, 640)), self.names, 416, .4, .7, lambda: next(checks))

    def test_validation_gate_rejects_recall_gain_with_precision_regression(self):
        source = Path(__file__).resolve().parents[2] / "training_pipeline_v2/benchmark_sliced_detection.py"
        spec = importlib.util.spec_from_file_location("sliced_benchmark", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        baseline = {"counts": {"hotspot": {"precision": .8, "recall": .5}}, "p95Ms": 10}
        candidate = {"counts": {"hotspot": {"precision": .6, "recall": .8}}, "p95Ms": 50}
        self.assertFalse(module.eligible({"precision": baseline, "precision_sliced": candidate}))
        candidate["counts"]["hotspot"]["precision"] = .8
        self.assertTrue(module.eligible({"precision": baseline, "precision_sliced": candidate}))


if __name__ == "__main__":
    unittest.main()
