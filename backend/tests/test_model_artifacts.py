import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import model_artifacts
from app.model_artifacts import detector_artifact
from app.inference_profiles import inference_profile


class ArtifactTests(unittest.TestCase):
    def test_malformed_card_and_invalid_native_size_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "best.pt").write_bytes(b"weights")
            for value in ([], None, {"model_id": "test", "image_size": -1}, {"model_id": "test", "image_size": True}):
                (root / "model_card.json").write_text(json.dumps(value))
                with self.assertRaises(ValueError):
                    detector_artifact(root, "test")

    def test_hydration_retries_stable_content_but_not_changed_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "weights"
            path.write_bytes(b"deployed")
            digest = model_artifacts._digest
            for content_change in (False, True):
                calls = []
                def interrupted_read(*args):
                    calls.append(args)
                    if len(calls) == 1:
                        if content_change:
                            path.write_bytes(b"different size")
                        else:
                            os.chmod(path, 0o600)
                        raise ValueError("MODEL_ARTIFACT_CHANGED")
                    return digest(*args)
                with patch.object(model_artifacts, "_digest", side_effect=interrupted_read):
                    if content_change:
                        with self.assertRaisesRegex(ValueError, "MODEL_ARTIFACT_CHANGED"):
                            model_artifacts.artifact_sha256(path)
                        self.assertEqual(len(calls), 1)
                    else:
                        self.assertEqual(model_artifacts.artifact_sha256(path), hashlib.sha256(b"deployed").hexdigest())
                        self.assertEqual(len(calls), 2)

    def test_actual_hash_is_required_even_when_card_has_no_hash(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "best.pt").write_bytes(b"first")
            card = {"model_id": "test", "image_size": 416}
            (root / "model_card.json").write_text(json.dumps(card))
            first = detector_artifact(root, "test")
            self.assertEqual(first["weightsSha256"], hashlib.sha256(b"first").hexdigest())
            (root / "best.pt").write_bytes(b"other")
            self.assertNotEqual(detector_artifact(root, "test")["weightsSha256"], first["weightsSha256"])
            card["weights_sha256"] = first["weightsSha256"]
            (root / "model_card.json").write_text(json.dumps(card))
            with self.assertRaisesRegex(ValueError, "MODEL_WEIGHTS_MISMATCH"):
                detector_artifact(root, "test")

    def test_precision_uses_accepted_square_padding_and_preview_is_smaller(self):
        policy = inference_profile("precision", 416)
        self.assertFalse(policy["rect"])
        self.assertFalse(policy["augment"])
        self.assertEqual(policy["imgsz"], 416)
        self.assertEqual(inference_profile("preview", 416)["imgsz"], 320)
