import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def module_at(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


verification = module_at("verification", ROOT / "training_pipeline_v2/verify_detection_pipeline.py")
repair = module_at("repair", ROOT / "scripts/repair-dataset-links.py")


class VerificationTests(unittest.TestCase):
    def test_matching_is_class_aware_and_does_not_count_duplicates_twice(self):
        box = {"x1": 0, "y1": 0, "x2": 10, "y2": 10}
        prediction = {"detections": [{"className": "hotspot", "confidence": score, "box": box}
                                    for score in (.9, .8)] + [{"className": "PID", "confidence": .7, "box": box}]}
        counts = verification.operating_counts(prediction, [("hotspot", [0, 0, 10, 10])], ["hotspot", "PID"])
        self.assertEqual(counts["hotspot"], {"tp": 1, "fp": 1, "fn": 0})
        self.assertEqual(counts["PID"], {"tp": 0, "fp": 1, "fn": 0})

    def test_empty_output_counts_missed_labels_without_dividing_by_zero(self):
        counts = verification.operating_counts({"detections": []}, [("hotspot", [0, 0, 10, 10])], ["hotspot"])
        summary = verification.summarize(counts)["hotspot"]
        self.assertEqual(summary["fn"], 1)
        self.assertIsNone(summary["precision"])
        self.assertEqual(summary["recall"], 0)

    def test_bad_annotation_is_not_silently_clipped(self):
        with tempfile.TemporaryDirectory() as temporary:
            label = Path(temporary) / "image.txt"
            for text in ("0 .9 .9 .4 .4", "0 .5 .5 nan .2", "4 .5 .5 .2 .2"):
                label.write_text(text)
                with self.assertRaises(ValueError):
                    verification.read_labels(label, ["hotspot"], 100, 100)

    def test_rebase_preserves_valid_links_regular_files_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            old, new, prepared = root / "old", root / "new", root / "prepared"
            new.mkdir()
            prepared.mkdir()
            (new / "frame.jpg").write_bytes(b"source")
            link = prepared / "frame.jpg"
            link.symlink_to(old / "frame.jpg")
            (prepared / "regular.jpg").write_bytes(b"keep")
            valid = prepared / "valid.jpg"
            valid.symlink_to(new / "frame.jpg")
            self.assertEqual(repair.repair_links(prepared, old, new)["repairable"], 1)
            self.assertEqual(link.readlink(), old / "frame.jpg")
            self.assertEqual(repair.repair_links(prepared, old, new, True)["repaired"], 1)
            self.assertEqual(link.read_bytes(), b"source")
            self.assertEqual(valid.readlink(), new / "frame.jpg")
            self.assertEqual((prepared / "regular.jpg").read_bytes(), b"keep")
            self.assertEqual(repair.repair_links(prepared, old, new, True)["repaired"], 0)
