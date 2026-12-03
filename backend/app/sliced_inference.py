"""Bounded SAHI small-target candidate generation, not automatic model promotion."""
import hashlib
import json
from types import SimpleNamespace

POLICY = {"id": "thermal-hotspot-sahi-1.0", "sliceSize": 320, "overlap": .2,
          "mergeIoU": .5, "maxSlices": 64, "batchSize": 4,
          "maxDetections": 300, "extraClass": "hotspot", "standardPrediction": True}
POLICY_SHA256 = hashlib.sha256(json.dumps(POLICY, sort_keys=True).encode()).hexdigest()


class InferenceInterrupted(RuntimeError):
    pass


def sliced_predict(model, image, names, native_size, confidence, iou, cancel_check=None):
    import numpy as np
    import torch
    from sahi.slicing import get_slice_bboxes
    from sahi.prediction import ObjectPrediction
    from sahi.postprocess.combine import NMSPostprocess

    def check():
        if cancel_check and cancel_check():
            raise InferenceInterrupted("Inference cancelled or execution ownership lost")

    width, height = image.size
    settings = dict(slice_height=POLICY["sliceSize"], slice_width=POLICY["sliceSize"],
                    overlap_height_ratio=POLICY["overlap"], overlap_width_ratio=POLICY["overlap"])
    coordinates = get_slice_bboxes(height, width, **settings)
    if len(coordinates) > POLICY["maxSlices"]:
        raise ValueError("SLICING_LIMIT_EXCEEDED")
    if "hotspot" not in names:
        raise ValueError("Sliced policy requires a hotspot class")
    check()
    arguments = dict(imgsz=native_size, conf=confidence, iou=iou, device="cpu", verbose=False,
                     max_det=POLICY["maxDetections"], rect=False, augment=False)
    standard = model.predict(source=image, **arguments)[0]
    objects = []
    rejected = 0

    def collect(result, shift, extra_only):
        nonlocal rejected
        from .vision_geometry import serialize_detections
        detections, invalid = serialize_detections(result, names)
        rejected += invalid
        for item in detections:
            if extra_only and item["className"] != POLICY["extraClass"]:
                continue
            box = item["box"]
            objects.append(ObjectPrediction(bbox=[box[k] for k in ("x1", "y1", "x2", "y2")],
                category_id=item["classId"], category_name=item["className"], score=item["confidence"],
                shift_amount=shift, full_shape=[height, width]).get_shifted_object_prediction())

    collect(standard, [0, 0], False)
    check()
    if len(coordinates) > 1:
        for start in range(0, len(coordinates), POLICY["batchSize"]):
            check()
            windows = coordinates[start:start + POLICY["batchSize"]]
            # Materialize only this batch. Input tiles follow Ultralytics' BGR convention.
            batch = []
            for window in windows:
                with image.crop(tuple(window)) as tile:
                    batch.append(np.ascontiguousarray(np.asarray(tile)[:, :, ::-1]))
            results = model.predict(source=batch, **arguments)
            if len(results) != len(batch):
                raise ValueError("Invalid sliced model result count")
            for offset, result in enumerate(results):
                collect(result, list(windows[offset][:2]), True)
    check()
    hotspot = [p for p in objects if p.category.name == POLICY["extraClass"]]
    others = [p for p in objects if p.category.name != POLICY["extraClass"]]
    merge = NMSPostprocess(match_threshold=POLICY["mergeIoU"], match_metric="IOU", class_agnostic=False)
    # Preserve native candidates for non-target classes exactly; do not suppress nearby components of different types.
    merged_hotspot = merge(hotspot) if len(hotspot) > 1 else hotspot
    merged_hotspot.sort(key=lambda p: -p.score.value)
    remaining = max(0, POLICY["maxDetections"] - len(others))
    truncated = max(0, len(merged_hotspot) - remaining)
    merged = others + merged_hotspot[:remaining]
    merged.sort(key=lambda p: -p.score.value)
    result = SimpleNamespace(orig_shape=(height, width), boxes=SimpleNamespace(
        xyxy=torch.tensor([p.bbox.to_xyxy() for p in merged]).reshape(-1, 4),
        conf=torch.tensor([p.score.value for p in merged]),
        cls=torch.tensor([p.category.id for p in merged])))
    return result, {**POLICY, "policySha256": POLICY_SHA256, "slices": len(coordinates),
                    "rejectedDetections": rejected, "truncatedCandidates": truncated,
                    "fieldValidated": False}
