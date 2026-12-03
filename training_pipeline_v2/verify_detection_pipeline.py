"""Exercise real upload -> worker -> observation -> export on labelled originals.

No weights or thresholds are selected here. Results are operating-point counts,
not mAP, calibrated fault probabilities, or independent field acceptance.
"""
import argparse
import hashlib
import json
import math
import platform
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

import numpy as np
import yaml
from PIL import Image, ImageDraw
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.analysis_worker import AnalysisWorker, canonical_image
from app.database import Base, get_db
from app.main import app
from app.models import Mission, User
from app.model_runtime import predict_image
from app.multimodel_runtime import predict_visible_defect
from app.security import current_user


def digest(content):
    return hashlib.sha256(content).hexdigest()


def box_iou(a, b):
    intersection = max(0., min(a[2], b[2]) - max(a[0], b[0])) * max(0., min(a[3], b[3]) - max(a[1], b[1]))
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - intersection
    return intersection / union if union > 0 else 0.


def operating_counts(prediction, labels, names, match_iou=.5):
    counts = {name: {"tp": 0, "fp": 0, "fn": 0} for name in names}
    unmatched = set(range(len(labels)))
    for item in sorted(prediction["detections"], key=lambda d: -d["confidence"]):
        box = item["box"]
        candidates = [(box_iou([box[k] for k in ("x1", "y1", "x2", "y2")], labels[i][1]), i)
                      for i in unmatched if labels[i][0] == item["className"]]
        best = max(candidates, default=(0., -1))
        if best[0] >= match_iou:
            counts[item["className"]]["tp"] += 1
            unmatched.remove(best[1])
        else:
            counts[item["className"]]["fp"] += 1
    for i in unmatched:
        counts[labels[i][0]]["fn"] += 1
    return counts


def read_labels(path, names, width, height):
    labels = []
    for line in path.read_text().splitlines():
        values = [float(value) for value in line.split()]
        if len(values) != 5 or not all(math.isfinite(value) for value in values):
            raise ValueError(f"Invalid label: {path.name}")
        cls, x, y, w, h = values
        if cls != int(cls) or not 0 <= cls < len(names) or min(w, h) <= 0:
            raise ValueError(f"Invalid class or extent: {path.name}")
        bounds = [(x - w / 2) * width, (y - h / 2) * height, (x + w / 2) * width, (y + h / 2) * height]
        if min(bounds) < -1e-4 or bounds[2] > width + 1e-4 or bounds[3] > height + 1e-4:
            raise ValueError(f"Out-of-bounds label: {path.name}")
        labels.append((names[int(cls)], bounds))
    return labels


def summarize(counts):
    rows = {}
    for name, values in counts.items():
        tp, fp, fn = (values[k] for k in ("tp", "fp", "fn"))
        rows[name] = {**values, "precision": tp / (tp + fp) if tp + fp else None,
                      "recall": tp / (tp + fn) if tp + fn else None}
    return rows


def verify_dataset(client, worker, data, modality, confidence, limit, output):
    spec = yaml.safe_load(data.read_text())
    names = spec["names"]
    if isinstance(names, dict):
        names = [names[i] for i in range(len(names))]
    directory = data.parent if (data.parent / spec["test"]).is_dir() else Path(spec["path"])
    images = sorted(p for p in (directory / spec["test"]).iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
    if not images:
        raise ValueError("Empty test split")
    selected = images if not limit or limit >= len(images) else [images[i] for i in np.linspace(0, len(images) - 1, limit, dtype=int)]
    label_parts = list(Path(spec["test"]).parts)
    label_parts[label_parts.index("images")] = "labels"
    label_directory = directory.joinpath(*label_parts)
    totals = {profile: {name: {"tp": 0, "fp": 0, "fn": 0} for name in names} for profile in ("previous_runtime", "formal_precision")}
    rows, fingerprints, latency = [], [], []
    predictor = predict_image if modality == "THERMAL" else predict_visible_defect
    artifact = None
    for index, path in enumerate(selected):
        content = path.read_bytes()
        label_path = label_directory / (path.stem + ".txt")
        label_content = label_path.read_bytes()
        with Image.open(path) as image:
            if image.getexif().get(274, 1) != 1:
                raise ValueError("Labels must be transformed for EXIF-rotated images")
        canonical, width, height = canonical_image(content)
        labels = read_labels(label_path, names, width, height)
        fingerprints.append([path.name, digest(content), digest(label_content)])
        before = predictor(canonical, ".png", confidence, .7, profile="baseline")
        started = perf_counter()
        submitted = client.post("/api/v1/analysis/tasks", data={"mission_id": "ACCEPTANCE",
            "modality": modality, "confidence": str(confidence), "idempotency_key": f"{modality}-{index:06}",
            "metadata": json.dumps({"source_name": path.name})}, files={"image": (path.name, content, "image/jpeg" if path.suffix.lower() != ".png" else "image/png")})
        if submitted.status_code != 202:
            raise RuntimeError(f"Submission failed: {submitted.status_code}")
        task_id = submitted.json()["data"]["id"]
        if not worker.run_one():
            raise RuntimeError("Worker did not claim task")
        finished = client.get("/api/v1/analysis/tasks/" + task_id).json()["data"]
        exported = client.get("/api/v1/analysis/tasks/" + task_id + "/export")
        if finished["state"] != "succeeded" or exported.status_code != 200 or finished["result"]["failures"]:
            raise RuntimeError(f"Execution failed: {finished['error']}; {finished.get('result')}")
        prediction = finished["result"]["predictions"][modality]
        if (prediction["image"] != {"width": width, "height": height} or
                finished["result"]["lineage"][0]["sha256"] != digest(content) or
                exported.json()["result"] != finished["result"]):
            raise RuntimeError("Coordinate, provenance or export contract mismatch")
        artifact = finished["config"]["modelSnapshots"][modality]
        latency.append((perf_counter() - started) * 1000)
        counts = {profile: operating_counts(result, labels, names) for profile, result in
                  (("previous_runtime", before), ("formal_precision", prediction))}
        for profile, values in counts.items():
            for name in names:
                for metric in ("tp", "fp", "fn"):
                    totals[profile][name][metric] += values[name][metric]
        rows.append({"image": path.name, "sourceSha256": digest(content), "taskId": task_id,
            "state": finished["state"], "outcome": finished["result"]["outcome"],
            "labelBoxes": len(labels), "candidateBoxes": prediction["count"], "counts": counts})
        if index == 0:
            (output / f"{modality.lower()}-example.json").write_text(exported.text, encoding="utf-8")
            with Image.open(path) as source:
                image = source.convert("RGB")
                draw = ImageDraw.Draw(image)
                for name, box in labels:
                    draw.rectangle(box, outline="#40d5ff", width=2)
                for item in prediction["detections"]:
                    box = item["box"]
                    draw.rectangle([box[k] for k in ("x1", "y1", "x2", "y2")], outline="#ff445b", width=2)
                image.save(output / f"{modality.lower()}-example.png")
        if (index + 1) % 25 == 0:
            print(f"{modality}: {index + 1}/{len(selected)} real tasks verified", flush=True)
    return {"model": artifact, "availableTestImages": len(images), "evaluatedImages": len(selected),
        "testFingerprint": digest(json.dumps(fingerprints).encode()), "yamlSha256": digest(data.read_bytes()),
        "profiles": {profile: summarize(counts) for profile, counts in totals.items()},
        "pipelineLatencyMs": {"p50": float(np.percentile(latency, 50)), "p95": float(np.percentile(latency, 95)),
                              "includesColdStart": False, "prewarmedByComparison": True,
                              "includesUploadPersistenceExport": True},
        "cases": rows}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--thermal-data", required=True, type=Path)
    parser.add_argument("--rgb-data", type=Path, default=ROOT / "training_pipeline_v2/prepared/defect/dataset.yaml")
    parser.add_argument("--thermal-limit", type=int, default=0)
    parser.add_argument("--rgb-limit", type=int, default=20)
    parser.add_argument("--confidence", type=float, default=.4)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not .05 <= args.confidence <= .95 or min(args.thermal_limit, args.rgb_limit) < 0:
        parser.error("Invalid operating point or limit")
    args.output.mkdir(parents=True, exist_ok=False)
    report = {"createdAt": datetime.now(timezone.utc).isoformat(), "confidence": args.confidence,
        "nmsIoU": .7, "matchIoU": .5, "matching": "confidence-descending, class-aware, one-to-one, greedy maximum IoU",
        "python": platform.python_version(), "mockedInference": False, "automaticDispatch": False,
        "boundary": "Existing research test split, no parameter selection. RGB may be subsampled. Counts are not mAP or field acceptance. No paired capture or radiometric temperature evidence.",
        "exampleLegend": "Cyan: dataset labels; red: model candidates. Source pixels are not replaced.",
        "datasets": {}}
    with tempfile.TemporaryDirectory() as temporary:
        engine = create_engine("sqlite:///" + temporary + "/acceptance.db", connect_args={"check_same_thread": False})
        Base.metadata.create_all(engine)
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        with factory() as db:
            user = User(id="acceptance-user", name="Acceptance", email="acceptance@example.invalid", password_hash="unused", role="admin")
            db.add(user)
            db.add(Mission(id="ACCEPTANCE", name="Original-image acceptance", site="Research data", aircraft="Not connected", payload="RGB/THERMAL", status="进行中"))
            db.commit()
        def database():
            with factory() as session:
                yield session
        app.dependency_overrides[get_db] = database
        app.dependency_overrides[current_user] = lambda: user
        client = TestClient(app)
        try:
            worker = AnalysisWorker(factory)
            for modality, data, limit in (("THERMAL", args.thermal_data, args.thermal_limit), ("RGB", args.rgb_data, args.rgb_limit)):
                report["datasets"][modality] = verify_dataset(client, worker, data, modality, args.confidence, limit, args.output)
                (args.output / "verification.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        finally:
            client.close()
            app.dependency_overrides.clear()
            engine.dispose()
    print(json.dumps({modality: {key: value for key, value in result.items() if key != "cases"}
                      for modality, result in report["datasets"].items()}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
