"""One frozen complementarity experiment; rejected checkpoints are not promoted."""
import argparse
import hashlib
import json
import sys
from pathlib import Path
from time import perf_counter

import numpy as np
import yaml
from PIL import Image
from sahi.prediction import ObjectPrediction
from sahi.postprocess.combine import NMSPostprocess
from ultralytics import YOLO

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.analysis_worker import canonical_image
from app.model_runtime import predict_image, model_identity
from app.vision_geometry import serialize_detections
from verify_detection_pipeline import read_labels, operating_counts, summarize
from benchmark_sliced_detection import eligible, GATE


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    spec = yaml.safe_load(args.data.read_text())
    names = [spec["names"][i] for i in range(len(spec["names"]))]
    model = YOLO(str(args.candidate))
    if [model.names[i] for i in range(len(names))] != names:
        raise ValueError("Class mappings do not match")
    report = {"primary": model_identity(), "secondaryWeightsSha256": hashlib.sha256(args.candidate.read_bytes()).hexdigest(),
        "policy": {"confidence": .4, "primarySize": model_identity()["imageSize"], "secondarySize": 640, "extraClass": "hotspot",
                   "mergeIoU": .5, "maxDetections": 300, "scoreAveraging": False},
        "gate": GATE, "defaultRuntimeChanged": False, "fieldValidated": False, "deploymentEligible": False}
    report["policySha256"] = hashlib.sha256(json.dumps(report["policy"], sort_keys=True).encode()).hexdigest()
    path = args.output / "comparison.json"
    def save():
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    save()
    def evaluate(split):
        totals = {profile: {name: {"tp": 0, "fp": 0, "fn": 0} for name in names}
                  for profile in ("precision", "hotspot_ensemble")}
        latencies = {key: [] for key in totals}
        fingerprints = []
        paths = sorted(p for p in args.data.parent.joinpath(spec[split]).iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
        for index, image_path in enumerate(paths):
            raw = image_path.read_bytes()
            content, width, height = canonical_image(raw)
            label = image_path.parent.parent / "labels" / (image_path.stem + ".txt")
            labels = read_labels(label, names, width, height)
            fingerprints.append([image_path.name, hashlib.sha256(raw).hexdigest(), hashlib.sha256(label.read_bytes()).hexdigest()])
            started = perf_counter()
            primary = predict_image(content, ".png", .4, .7, profile="precision")
            native_ms = (perf_counter() - started) * 1000
            with Image.open(image_path) as image:
                if image.getexif().get(274, 1) != 1:
                    raise ValueError("EXIF-rotated labels require transformation")
                secondary = model.predict(image.convert("RGB"), imgsz=640, rect=False, augment=False,
                    conf=.4, iou=.7, max_det=300, device="cpu", verbose=False)[0]
            extras, invalid = serialize_detections(secondary, names)
            if invalid:
                raise ValueError("Invalid secondary candidates")
            others = [p for p in primary["detections"] if p["className"] != "hotspot"]
            hotspot = []
            for item in primary["detections"] + extras:
                if item["className"] != "hotspot":
                    continue
                hotspot.append(ObjectPrediction(bbox=[item["box"][key] for key in ("x1", "y1", "x2", "y2")],
                    category_id=item["classId"], category_name="hotspot", score=item["confidence"]))
            merged = NMSPostprocess(match_threshold=.5, match_metric="IOU", class_agnostic=False)(hotspot) if len(hotspot) > 1 else hotspot
            merged.sort(key=lambda p: -p.score.value)
            detections = others + [{"className": "hotspot", "confidence": p.score.value,
                "box": dict(zip(("x1", "y1", "x2", "y2"), p.bbox.to_xyxy()))} for p in merged[:300 - len(others)]]
            if index:
                latencies["precision"].append(native_ms)
                latencies["hotspot_ensemble"].append((perf_counter() - started) * 1000)
            for profile, prediction in (("precision", primary), ("hotspot_ensemble", {"detections": detections})):
                for name, row in operating_counts(prediction, labels, names).items():
                    for key in row:
                        totals[profile][name][key] += row[key]
        return {"images": len(paths), "fingerprint": hashlib.sha256(json.dumps(fingerprints).encode()).hexdigest(),
            "profiles": {profile: {"counts": summarize(counts), "p95Ms": float(np.percentile(latencies[profile], 95))}
                         for profile, counts in totals.items()}}
    report["validation"] = evaluate("val")
    report["validationEligible"] = eligible(report["validation"]["profiles"], "hotspot_ensemble")
    save()
    if report["validationEligible"]:
        report["test"] = evaluate("test")
        report["deploymentEligible"] = eligible(report["test"]["profiles"], "hotspot_ensemble")
        save()
    if model_identity() != report["primary"] or hashlib.sha256(args.candidate.read_bytes()).hexdigest() != report["secondaryWeightsSha256"]:
        raise ValueError("Model artifacts changed during comparison")
    print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
