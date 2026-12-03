"""Offline provider contracts: tiny local weights, fake Torch/Kornia, no downloads."""
from contextlib import ExitStack, nullcontext
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

import numpy as np

from app import learned_registration as provider


class ArrayTensor(np.ndarray):
    """Only the array operations needed at the provider's inference boundary."""
    def __new__(cls, values):
        return np.asarray(values).view(cls)

    def float(self):
        return self.astype(np.float32)

    def cpu(self):
        return self

    def numpy(self):
        return np.asarray(self)


class LearnedRegistrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.assets = Path(temporary.name)
        self.checkpoint = self.assets / "loftr_outdoor.ckpt"
        self.checkpoint.write_bytes(b"tiny-offline-weight-fixture")
        self.manifest = self.assets / "manifest.json"
        self.digest = hashlib.sha256(self.checkpoint.read_bytes()).hexdigest()
        self.manifest.write_text(json.dumps({
            "filename": self.checkpoint.name, "sha256": self.digest,
            "sizeBytes": self.checkpoint.stat().st_size,
        }))
        self.gray = np.tile(np.arange(80, dtype=np.uint8) * 3, (64, 1))
        self.points = np.array([[4., 8.], [20., 24.], [50., 40.]])
        self.output = self.result(self.points, self.points, [.9, .8, .7])
        self.model = MagicMock(return_value=self.output)
        self.model.cpu.return_value = self.model
        self.model.eval.return_value = self.model
        self.factory = Mock(return_value=self.model)
        self.torch = ModuleType("torch")
        self.torch.from_numpy = ArrayTensor
        self.torch.inference_mode = nullcontext
        self.torch.load = Mock(return_value={"state_dict": {"fixture": 1}})
        self.torch.set_num_threads = Mock()
        self.torch.hub = SimpleNamespace(load_state_dict_from_url=Mock(
            side_effect=AssertionError("download forbidden")))
        kornia = ModuleType("kornia")
        kornia.__version__ = "0.7.3"
        features = ModuleType("kornia.feature")
        features.LoFTR = self.factory
        versions = {"kornia": "0.7.3", "kornia-rs": "0.1.9", "torch": "2.7.1"}

        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(provider, "_ASSETS", self.assets))
        stack.enter_context(patch.object(provider, "_SHA256", self.digest))
        self.versions = stack.enter_context(patch.object(
            provider, "version", side_effect=versions.__getitem__))
        stack.enter_context(patch.dict(sys.modules, {
            "torch": self.torch, "kornia": kornia, "kornia.feature": features,
        }))
        self.urlopen = stack.enter_context(patch(
            "urllib.request.urlopen", side_effect=AssertionError("network forbidden")))
        self.connect = stack.enter_context(patch(
            "socket.socket.connect", side_effect=AssertionError("network forbidden")))
        provider._load_model.cache_clear()
        self.addCleanup(provider._load_model.cache_clear)

    @staticmethod
    def result(first, second, scores):
        return {"keypoints0": ArrayTensor(first), "keypoints1": ArrayTensor(second),
                "confidence": ArrayTensor(scores)}

    def matches(self):
        return provider.learned_matches(self.gray, self.gray)

    def assert_unavailable(self, reason):
        with self.assertRaises(provider.LearnedRegistrationUnavailable) as raised:
            self.matches()
        self.assertEqual(raised.exception.reason, reason)
        self.assertEqual(str(raised.exception), reason)

    def corrupt_checkpoint(self):
        data = bytearray(self.checkpoint.read_bytes())
        data[0] ^= 1  # Same length: the digest, not a size check, must reject it.
        self.checkpoint.write_bytes(data)

    def test_identity_is_json_and_does_not_import_or_load_models(self):
        import builtins
        original_import = builtins.__import__

        def guarded_import(name, *args, **kwargs):
            if name.split(".")[0] in ("torch", "kornia"):
                raise AssertionError("identity must not import model dependencies")
            return original_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=guarded_import):
            identity = provider.learned_identity()
        self.assertEqual(identity["weightsSha256"], self.digest)
        self.assertEqual(identity["scoreThreshold"], .5)
        self.assertEqual(identity["maxFeatureSide"], 640)
        self.assertEqual(identity["manifestSha256"],
                         hashlib.sha256(self.manifest.read_bytes()).hexdigest())
        json.dumps(identity, allow_nan=False)
        self.factory.assert_not_called()
        self.torch.load.assert_not_called()

    def test_identity_swallows_local_access_failure(self):
        with patch.object(Path, "read_bytes", side_effect=PermissionError("private path")):
            self.assertIsNone(provider.learned_identity())

    def test_missing_manifest_rejects_even_with_cached_model(self):
        self.matches()
        calls = self.model.call_count
        self.manifest.unlink()
        self.assertIsNone(provider.learned_identity())
        self.assert_unavailable("LEARNED_WEIGHTS_MISSING")
        self.assertEqual(self.model.call_count, calls)

    def test_malformed_manifest_is_unavailable(self):
        for content in ("not JSON", "{}", '{"sha256": "wrong", "filename": "wrong"}'):
            with self.subTest(content=content):
                self.manifest.write_text(content)
                self.assertIsNone(provider.learned_identity())
                self.assert_unavailable("LEARNED_MANIFEST_INVALID")

    def test_cached_model_does_not_hide_same_size_weight_tampering(self):
        self.matches()
        calls = self.model.call_count
        self.corrupt_checkpoint()
        self.assertIsNone(provider.learned_identity())
        self.assert_unavailable("LEARNED_WEIGHTS_HASH_MISMATCH")
        self.assertEqual(self.model.call_count, calls)

    def test_cached_model_does_not_hide_missing_weights(self):
        self.matches()
        self.checkpoint.unlink()
        self.assertIsNone(provider.learned_identity())
        self.assert_unavailable("LEARNED_WEIGHTS_MISSING")
        self.assertEqual(self.model.call_count, 1)

    def test_weight_tampering_during_inference_discards_output(self):
        self.matches()  # Exercise post-checking on a cached model.
        self.model.side_effect = lambda data: (self.corrupt_checkpoint(), self.output)[1]
        self.assert_unavailable("LEARNED_WEIGHTS_HASH_MISMATCH")
        self.factory.assert_called_once_with(pretrained=None)

    def test_manifest_removal_during_inference_discards_output(self):
        self.matches()
        self.model.side_effect = lambda data: (self.manifest.unlink(), self.output)[1]
        self.assert_unavailable("LEARNED_WEIGHTS_MISSING")

    def test_manifest_change_during_inference_discards_output(self):
        self.matches()
        def changed_manifest(data):
            self.manifest.write_text(self.manifest.read_text() + "\n")
            return self.output
        self.model.side_effect = changed_manifest
        self.assert_unavailable("LEARNED_MODEL_CHANGED")

    def test_missing_dependency_metadata_is_unavailable(self):
        self.versions.side_effect = provider.PackageNotFoundError("kornia")
        self.assertIsNone(provider.learned_identity())
        self.assert_unavailable("LEARNED_DEPENDENCY_UNAVAILABLE")

    def test_dependency_import_failure_has_stable_reason(self):
        with patch.dict(sys.modules, {"kornia": None}):
            self.assert_unavailable("LEARNED_DEPENDENCY_UNAVAILABLE")

    def test_incompatible_dependency_version_is_unavailable(self):
        self.versions.side_effect = lambda name: "999.0"
        self.assertIsNone(provider.learned_identity())
        self.assert_unavailable("LEARNED_DEPENDENCY_VERSION_UNSUPPORTED")

    def test_local_cpu_load_is_cached_without_download_or_thread_changes(self):
        self.matches()
        self.matches()
        self.factory.assert_called_once_with(pretrained=None)
        self.torch.load.assert_called_once_with(
            self.checkpoint, map_location="cpu", weights_only=True)
        self.model.cpu.assert_called_once_with()
        self.model.eval.assert_called_once_with()
        self.model.load_state_dict.assert_called_once_with({"fixture": 1}, strict=True)
        self.torch.hub.load_state_dict_from_url.assert_not_called()
        self.torch.set_num_threads.assert_not_called()
        self.urlopen.assert_not_called()
        self.connect.assert_not_called()

    def test_normalized_pixel_centers_and_unequal_sizes(self):
        larger = np.tile(self.gray, (2, 2))
        self.gray.setflags(write=False)
        first, second, metrics = provider.learned_matches(self.gray, larger)
        np.testing.assert_allclose(first, (self.points + .5) / [80, 64])
        np.testing.assert_allclose(second, (self.points + .5) / [160, 128])
        self.assertEqual(first.dtype, np.float64)
        self.assertEqual(second.dtype, np.float64)
        self.assertEqual(metrics["learnedModelIdentity"], provider.learned_identity())
        self.assertFalse(metrics["scoreIsProbability"])
        json.dumps(metrics, allow_nan=False)

    def test_scores_invalid_points_and_duplicates_do_not_inflate_support(self):
        first = [[4, 8], [4.5, 8.5], [20, 24], [36, 36], [50, 40],
                 [np.nan, 10], [-1, 15], [10, 500], [60, 40]]
        second = [list(point) for point in first]
        second[3] = [20.1, 24.1]  # Different RGB point, duplicate thermal cell.
        self.model.return_value = self.result(
            first, second, [.9, .85, .8, .7, .49, .99, .99, .99, np.nan])
        a, b, metrics = self.matches()
        np.testing.assert_allclose(a, (np.array(first[:3:2]) + .5) / [80, 64])
        np.testing.assert_allclose(a, b)
        self.assertEqual(metrics["matchCount"], 2)
        self.assertEqual(metrics["rawMatchCount"], 9)

    def test_no_valid_matches_is_successful_empty_result(self):
        self.model.return_value = self.result(self.points, self.points, [.1, .2, .3])
        a, b, metrics = self.matches()
        self.assertEqual(a.shape, (0, 2))
        self.assertEqual(b.shape, (0, 2))
        self.assertEqual(a.dtype, np.float64)
        self.assertEqual(metrics["status"], "available")

    def test_blank_images_do_not_load_model(self):
        a, b, metrics = provider.learned_matches(np.zeros_like(self.gray), self.gray)
        self.assertEqual(len(a), 0)
        self.assertEqual(len(b), 0)
        self.assertEqual(metrics["reason"], "BLANK_OR_LOW_TEXTURE_IMAGE")
        self.factory.assert_not_called()

    def test_invalid_inputs_fail_with_stable_code(self):
        for image in (self.gray.astype(float), self.gray[..., None], self.gray[:10]):
            with self.subTest(shape=image.shape, dtype=image.dtype):
                with self.assertRaises(provider.LearnedRegistrationUnavailable) as raised:
                    provider.learned_matches(image, self.gray)
                self.assertEqual(raised.exception.reason, "LEARNED_INPUT_INVALID")
        self.factory.assert_not_called()

    def test_inference_failure_does_not_expose_private_exception(self):
        self.model.side_effect = RuntimeError("secret path and diagnostic")
        self.assert_unavailable("LEARNED_RUNTIME_FAILURE")

    def test_failed_load_is_not_permanently_cached(self):
        self.torch.load.side_effect = [RuntimeError("private load error"), {"state_dict": {}}]
        self.assert_unavailable("LEARNED_RUNTIME_FAILURE")
        a, _, metrics = self.matches()
        self.assertEqual(len(a), 3)
        self.assertEqual(metrics["status"], "available")
        self.assertEqual(self.factory.call_count, 2)

    def test_correspondences_are_bounded_at_6400(self):
        indices = np.arange(6401)
        points = np.column_stack((indices % 160 * 4, indices // 160 * 4))
        self.model.return_value = self.result(points, points, np.ones(len(points)))
        image = np.tile(np.arange(640, dtype=np.uint8), (640, 1))
        a, b, metrics = provider.learned_matches(image, image)
        self.assertEqual(a.shape, (6400, 2))
        self.assertEqual(b.shape, (6400, 2))
        self.assertEqual(metrics["matchCount"], 6400)


if __name__ == "__main__":
    unittest.main()
