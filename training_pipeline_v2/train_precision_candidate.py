"""Native-resolution retraining with immutable source, split audit and validation gate."""
import argparse
import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

import numpy as np
import yaml
from PIL import Image
from ultralytics import YOLO

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.model_runtime import MODEL_DIR
from benchmark_thermal_inference import evaluate, snapshot_dataset, digest
from verify_detection_pipeline import operating_counts, read_labels, summarize

GATE = {"minimumMap95Gain": .005, "minimumHotspotRecallGain": .05,
        "maximumHotspotPrecisionLoss": .02, "maximumOtherClassLoss": .05,
        "maximumLatencyRatio": 5.}


def operating_point(weights, data, size, split="val"):
    spec = yaml.safe_load(data.read_text())
    names = [spec["names"][i] for i in range(len(spec["names"]))]
    paths = sorted(p for p in Path(spec["path"]).joinpath(spec[split]).iterdir()
                   if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
    if len(paths) < 2:
        raise ValueError("At least two labelled images are required for a warm latency summary")
    model = YOLO(str(weights))
    totals = {name: {"tp": 0, "fp": 0, "fn": 0} for name in names}
    latency = []
    for path in paths:
        with Image.open(path) as source:
            if source.getexif().get(274, 1) != 1:
                raise ValueError("EXIF-rotated labels require transformation")
            width, height = source.size
            pixels = source.convert("RGB")
        label = path.parent.parent / "labels" / (path.stem + ".txt")
        labels = read_labels(label, names, width, height)
        started = perf_counter()
        prediction = model.predict(pixels, imgsz=size, rect=False, augment=False, conf=.4,
                                   iou=.7, max_det=300, device="cpu", verbose=False)[0]
        from app.vision_geometry import serialize_detections
        detections, rejected = serialize_detections(prediction, names)
        if rejected:
            raise ValueError("Invalid model candidates")
        latency.append((perf_counter() - started) * 1000 if path != paths[0] else None)
        for name, values in operating_counts({"detections": detections}, labels, names).items():
            for key in values:
                totals[name][key] += values[key]
    return {"images": len(paths), "confidence": .4, "counts": summarize(totals),
            "p95Ms": float(np.percentile([v for v in latency if v is not None], 95))}


def accepted(baseline, candidate, before, after):
    old, new = before["counts"]["hotspot"], after["counts"]["hotspot"]
    if any(row[k] is None for row in (old, new) for k in ("recall", "precision")):
        return False
    return (candidate["map50_95"] >= baseline["map50_95"] + GATE["minimumMap95Gain"] and
        candidate["map50"] >= baseline["map50"] and
        new["recall"] >= old["recall"] + GATE["minimumHotspotRecallGain"] and
        new["precision"] >= old["precision"] - GATE["maximumHotspotPrecisionLoss"] and
        after["p95Ms"] <= before["p95Ms"] * GATE["maximumLatencyRatio"] and
        all(after["counts"][name][key] is not None and after["counts"][name][key] >= values[key] - GATE["maximumOtherClassLoss"]
            for name, values in before["counts"].items() if name != "hotspot"
            for key in ("precision", "recall") if values[key] is not None))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--epochs", type=int, default=8)
    args = parser.parse_args()
    if not 1 <= args.epochs <= 30:
        parser.error("epochs must be 1..30")
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    spec = yaml.safe_load(args.data.read_text())
    prepared = args.output / "prepared"
    for split in ("train", "val", "test"):
        source = args.data.parent / spec[split]
        for folder in ("images", "labels"):
            destination = prepared / split / folder
            destination.mkdir(parents=True)
            directory = source if folder == "images" else source.parent / "labels"
            for path in directory.iterdir():
                if path.suffix.lower() in ({".jpg", ".jpeg", ".png"} if folder == "images" else {".txt"}):
                    destination.joinpath(path.name).symlink_to(path.resolve(strict=True))
    spec["path"] = str(prepared)
    local_data = prepared / "dataset.yaml"
    local_data.write_text(yaml.safe_dump(spec, allow_unicode=True))
    source_weights = MODEL_DIR / "best.pt"
    source_card = json.loads((MODEL_DIR / "model_card.json").read_text())
    if source_card["class_names"] != [spec["names"][i] for i in range(len(spec["names"]))]:
        raise ValueError("Dataset classes must match the deployed model exactly")
    report = {"createdAt": datetime.now(timezone.utc).isoformat(), "sourceModelId": source_card["model_id"],
        "sourceWeightsSha256": digest(source_weights), "sourceModelCardSha256": digest(MODEL_DIR / "model_card.json"),
        "sourceDataYamlSha256": digest(args.data),
        "dataset": snapshot_dataset(local_data), "gate": GATE, "epochs": args.epochs,
        "settings": {"imgsz": 640, "lr0": .0001, "seed": 20261011, "freeze": 0,
                     "mosaic": 0, "hsv_h": 0, "hsv_s": 0},
        "defaultRuntimeChanged": False, "fieldValidated": False, "deploymentEligible": False,
        "policy": "Best epoch from validation. Freeze one candidate before test. Reject deployment if fixed acceptance gate fails. Preserve source and every rejected candidate."}
    path = args.output / "comparison.json"
    def save():
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    save()
    model = YOLO(str(source_weights))
    model.train(data=str(local_data), epochs=args.epochs, imgsz=640, batch=16, device="cpu", workers=0,
        optimizer="AdamW", lr0=.0001, lrf=.1, warmup_epochs=1, warmup_bias_lr=.0001,
        cos_lr=True, mosaic=0, mixup=0, hsv_h=0, hsv_s=0, hsv_v=.1, degrees=0,
        scale=.1, translate=.05, fliplr=.5, flipud=0, freeze=0, seed=20261011,
        deterministic=True, patience=8, project=str(args.output), name="train_640", plots=False)
    candidate = args.output / "candidate.pt"
    shutil.copy2(model.trainer.best, candidate)
    if (digest(source_weights) != report["sourceWeightsSha256"] or
            digest(MODEL_DIR / "model_card.json") != report["sourceModelCardSha256"] or
            snapshot_dataset(local_data) != report["dataset"]):
        raise ValueError("Source model or dataset changed during training")
    report["candidateWeightsSha256"] = digest(candidate)
    configurations = [{"id": "deployed_native", "imageSize": source_card["image_size"], "augment": False, "iou": .7},
                      {"id": "trained_native640", "imageSize": 640, "augment": False, "iou": .7}]
    report["validation"] = [evaluate(weights, local_data, args.output, "val", config)
        for weights, config in zip((source_weights, candidate), configurations)]
    report["validationOperatingPoint"] = [operating_point(weights, local_data, config["imageSize"])
        for weights, config in zip((source_weights, candidate), configurations)]
    report["validationEligible"] = accepted(*report["validation"], *report["validationOperatingPoint"])
    save()
    if report["validationEligible"]:
        report["test"] = [evaluate(weights, local_data, args.output, "test", config)
            for weights, config in zip((source_weights, candidate), configurations)]
        # Test is an acceptance veto only; it never selects another epoch or threshold.
        before, after = report["test"]
        report["deploymentEligible"] = (after["map50_95"] > before["map50_95"] and
            after["map50"] >= before["map50"] and after["perClass"]["hotspot"]["map50_95"] >= before["perClass"]["hotspot"]["map50_95"])
        save()
    print(json.dumps({k: report[k] for k in ("validationEligible", "deploymentEligible", "validation", "validationOperatingPoint")}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
