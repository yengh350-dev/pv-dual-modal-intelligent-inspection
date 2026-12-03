"""Optional, local-only LoFTR correspondence provider; never accepts geometry.

learned_matches(gray0, gray1) returns (rgb_points, thermal_points, metrics).
Inputs are 2D uint8 canonical images. Points are float64 (N, 2), normalized
to image edges: (working pixel center + .5) / working width or height.
The caller MUST apply its unchanged geometry/coverage/residual/disagreement
gates. LoFTR scores are uncalibrated matching scores, not confidence that a
pair is registered. MegaDepth RGB training does not establish thermal validity.

No download, URL, CUDA/MPS device, global Torch thread change or fit is used.
Missing dependencies/weights and inference failures raise the public
LearnedRegistrationUnavailable with a stable reason. No failure is cached.
learned_identity() reads local metadata/hashes only and returns JSON or None.
"""
from __future__ import annotations

from functools import lru_cache
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import threading
import time

import cv2
import numpy as np

_ASSETS = Path(__file__).resolve().parents[1] / 'models' / 'registration_loftr_outdoor'
_SHA256 = '21f5bec5968178e8bc8b7633441836fe5de4f47d861dd2cd7dc38e271b0479ec'
_KORNIA_VERSION = '0.7.3'
_MODEL_ID = 'loftr_outdoor_kornia_0.7.3'
_IMPLEMENTATION_VERSION = 'loftr-cpu-1.1.0'
_MAX_SIDE = 640
_SCORE_THRESHOLD = .5
_LOCK = threading.Lock()


class LearnedRegistrationUnavailable(RuntimeError):
    """Optional provider unavailable; reason is a stable non-secret code."""
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def _verified_identity():
    """No model import/load, no URL; verify current files, even with cached model."""
    checkpoint = _ASSETS / 'loftr_outdoor.ckpt'
    manifest_path = _ASSETS / 'manifest.json'
    if not checkpoint.is_file() or not manifest_path.is_file():
        raise LearnedRegistrationUnavailable('LEARNED_WEIGHTS_MISSING')
    try:
        manifest_bytes = manifest_path.read_bytes()
        manifest = json.loads(manifest_bytes)
        if manifest['sha256'] != _SHA256 or manifest['filename'] != checkpoint.name:
            raise LearnedRegistrationUnavailable('LEARNED_MANIFEST_INVALID')
        if checkpoint.stat().st_size != manifest['sizeBytes']:
            raise LearnedRegistrationUnavailable('LEARNED_WEIGHTS_HASH_MISMATCH')
        digest = hashlib.sha256()
        with checkpoint.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(block)
        if digest.hexdigest() != _SHA256:
            raise LearnedRegistrationUnavailable('LEARNED_WEIGHTS_HASH_MISMATCH')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise LearnedRegistrationUnavailable('LEARNED_MANIFEST_INVALID') from None
    try:
        kornia_version, rs_version, torch_version = (version(p) for p in ('kornia', 'kornia-rs', 'torch'))
    except PackageNotFoundError:
        raise LearnedRegistrationUnavailable('LEARNED_DEPENDENCY_UNAVAILABLE') from None
    if (kornia_version != _KORNIA_VERSION or rs_version != '0.1.9'
            or torch_version.split('+')[0] != '2.7.1'):
        raise LearnedRegistrationUnavailable('LEARNED_DEPENDENCY_VERSION_UNSUPPORTED')
    return {
        'modelId': _MODEL_ID, 'weightsSha256': _SHA256,
        'implementationVersion': _IMPLEMENTATION_VERSION,
        'korniaVersion': kornia_version, 'torchVersion': torch_version,
        'maxFeatureSide': _MAX_SIDE, 'scoreThreshold': _SCORE_THRESHOLD,
        'manifestSha256': hashlib.sha256(manifest_bytes).hexdigest(),
    }


def learned_identity():
    """Eligible local model snapshot or None; never imports models or raises.

    Compare the complete dictionary at queue/worker boundaries. A None snapshot
    means learned matching must stay disabled for that queued request, even if
    a model becomes available later. Metadata eligibility is not inference proof.
    """
    try:
        return _verified_identity()
    except Exception:
        return None


@lru_cache(maxsize=1)
def _load_model():
    _verified_identity()
    try:
        import torch
        import kornia
        from kornia.feature import LoFTR
    except ImportError as exc:
        raise LearnedRegistrationUnavailable('LEARNED_DEPENDENCY_UNAVAILABLE') from None
    if kornia.__version__ != _KORNIA_VERSION:
        raise LearnedRegistrationUnavailable('LEARNED_DEPENDENCY_VERSION_UNSUPPORTED')
    # pretrained=None is essential: Kornia's named pretrained constructor downloads.
    model = LoFTR(pretrained=None).cpu().eval()
    state = torch.load(_ASSETS / 'loftr_outdoor.ckpt', map_location='cpu', weights_only=True)
    model.load_state_dict(state['state_dict'], strict=True)
    return model, torch


def _resize(image):
    height, width = image.shape
    scale = min(1., _MAX_SIDE / max(height, width))
    working = (int(width * scale) // 8 * 8, int(height * scale) // 8 * 8)
    if min(working) < 32:
        raise LearnedRegistrationUnavailable('LEARNED_IMAGE_ASPECT_OR_SIZE_UNSUPPORTED')
    return cv2.resize(image, working, interpolation=cv2.INTER_AREA)


def learned_matches(gray0: np.ndarray, gray1: np.ndarray):
    """Return candidates or raise LearnedRegistrationUnavailable on failure.

    status='available' can contain zero matches; it never means registration
    succeeded. Fixed .5 score filtering was evaluated with .2/.8 sensitivity,
    true pairs and negative controls. This is not field-calibrated probability.
    """
    metrics = {
        'method': 'loftr_outdoor_cpu', 'status': 'available', 'device': 'cpu',
        'weightsSha256': _SHA256, 'korniaVersion': _KORNIA_VERSION,
        'maxFeatureSide': _MAX_SIDE, 'scoreThreshold': _SCORE_THRESHOLD,
        'scoreIsProbability': False,
        'coordinateConvention': 'image_edges_x_over_width_y_over_height',
        'trainingDomain': 'MegaDepth RGB; not thermal or PV specific',
        'boundary': 'Candidate correspondences only; caller must evaluate geometry and disagreement. Thermal-domain accuracy and thresholds are not field validated.',
    }
    for image in (gray0, gray1):
        if (not isinstance(image, np.ndarray) or image.ndim != 2
                or image.dtype != np.uint8 or min(image.shape) < 32
                or image.size > 16_000_000):
            raise LearnedRegistrationUnavailable('LEARNED_INPUT_INVALID')
    start = time.perf_counter()
    try:
        images = [_resize(image) for image in (gray0, gray1)]
        metrics['workingSizes'] = [list(image.shape[::-1]) for image in images]
        # Serializes first load and inference to bound simultaneous CPU memory.
        with _LOCK:
            before = _verified_identity()
            metrics['learnedModelIdentity'] = before
            if any(float(image.std()) < 2. for image in (gray0, gray1)):
                if _verified_identity() != before:
                    raise LearnedRegistrationUnavailable('LEARNED_MODEL_CHANGED')
                metrics.update(rawMatchCount=0, matchCount=0, reason='BLANK_OR_LOW_TEXTURE_IMAGE')
                return np.empty((0, 2), np.float64), np.empty((0, 2), np.float64), metrics
            model, torch = _load_model()
            tensors = [torch.from_numpy(image.copy()).float()[None, None] / 255.
                       for image in images]
            with torch.inference_mode():
                result = model({'image0': tensors[0], 'image1': tensors[1]})
            points = [(result['keypoints' + str(i)].cpu().numpy().astype(np.float64) + .5)
                      / np.asarray(image.shape[::-1]) for i, image in enumerate(images)]
            scores = result['confidence'].cpu().numpy()
            if _verified_identity() != before:
                raise LearnedRegistrationUnavailable('LEARNED_MODEL_CHANGED')
        metrics['rawMatchCount'] = int(len(scores))
        valid = np.isfinite(scores) & (scores >= _SCORE_THRESHOLD)
        for points_in_image in points:
            valid &= (np.isfinite(points_in_image).all(axis=1)
                      & (points_in_image >= 0).all(axis=1)
                      & (points_in_image <= 1).all(axis=1))
        used0, used1, indices = set(), set(), []
        for index in np.argsort(-scores, kind='stable'):
            if not valid[index]:
                continue
            # Deduplicate both images; nearby samples cannot inflate support.
            cell0 = tuple(np.floor(points[0][index] * gray0.shape[::-1] / 4).astype(int))
            cell1 = tuple(np.floor(points[1][index] * gray1.shape[::-1] / 4).astype(int))
            if cell0 not in used0 and cell1 not in used1:
                used0.add(cell0); used1.add(cell1); indices.append(index)
                if len(indices) == 6400:
                    break
        metrics.update(matchCount=len(indices), elapsedSeconds=time.perf_counter() - start)
        if indices:
            metrics['scoreRange'] = [float(scores[indices].min()), float(scores[indices].max())]
        return points[0][indices], points[1][indices], metrics
    except LearnedRegistrationUnavailable:
        raise
    except Exception:
        # The optional path must not break manual/classical registration.
        raise LearnedRegistrationUnavailable('LEARNED_RUNTIME_FAILURE') from None
