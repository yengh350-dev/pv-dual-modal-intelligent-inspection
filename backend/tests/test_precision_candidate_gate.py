import importlib.util
import unittest
from copy import deepcopy
from pathlib import Path

source = Path(__file__).resolve().parents[2] / "training_pipeline_v2/train_precision_candidate.py"
spec = importlib.util.spec_from_file_location("precision_candidate", source)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class CandidateGateTests(unittest.TestCase):
    def setUp(self):
        self.before = {"counts": {"hotspot": {"recall": .5, "precision": .8}, "PID": {"recall": .6, "precision": .8}}, "p95Ms": 10}
        self.after = deepcopy(self.before)
        self.after["counts"]["hotspot"]["recall"] = .6
        self.after["p95Ms"] = 30
        self.baseline, self.candidate = {"map50_95": .3, "map50": .6}, {"map50_95": .32, "map50": .61}

    def accept(self):
        return module.accepted(self.baseline, self.candidate, self.before, self.after)

    def test_real_gains_can_pass_but_any_safeguard_can_veto(self):
        self.assertTrue(self.accept())
        for key, value in (("map50", .59), ("map50_95", .302)):
            original = self.candidate[key]
            self.candidate[key] = value
            self.assertFalse(self.accept())
            self.candidate[key] = original
        self.after["p95Ms"] = 51
        self.assertFalse(self.accept())

    def test_recall_cannot_hide_false_positives_or_other_class_regression(self):
        self.after["counts"]["hotspot"]["precision"] = .75
        self.assertFalse(self.accept())
        self.after["counts"]["hotspot"]["precision"] = .8
        self.after["counts"]["PID"]["recall"] = .4
        self.assertFalse(self.accept())

    def test_empty_candidate_does_not_crash_or_pass(self):
        self.after["counts"]["hotspot"]["precision"] = None
        self.assertFalse(self.accept())
        self.after["counts"]["hotspot"]["precision"] = .8
        self.after["counts"]["PID"]["precision"] = None
        self.assertFalse(self.accept())
