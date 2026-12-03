"""Freeze one SAHI candidate before validation; never tune using test results."""
import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.analysis_worker import canonical_image
from app.model_runtime import predict_image, model_identity
from app.sliced_inference import POLICY, POLICY_SHA256
from verify_detection_pipeline import read_labels, operating_counts, summarize

GATE = {"minimumHotspotRecallGain": .05, "maximumHotspotPrecisionLoss": .02,
        "minimumHotspotPrecision": .70, "maximumLatencyRatio": 12., "otherClassesMustNotRegress": True}


def eligible(rows, candidate_profile="precision_sliced"):
    baseline, candidate = rows["precision"], rows[candidate_profile]
    old, new = baseline["counts"]["hotspot"], candidate["counts"]["hotspot"]
    if any(row[k] is None for row in (old, new) for k in ("recall", "precision")):
        return False
    return (new["recall"] - old["recall"] >= GATE["minimumHotspotRecallGain"] and
            new["precision"] >= max(GATE["minimumHotspotPrecision"], old["precision"] - GATE["maximumHotspotPrecisionLoss"]) and
            candidate["p95Ms"] <= baseline["p95Ms"] * GATE["maximumLatencyRatio"] and
            all(candidate["counts"][name][k] is not None and candidate["counts"][name][k] >= values[k] for name, values in baseline["counts"].items()
                if name != "hotspot" for k in ("recall", "precision") if values[k] is not None))


def evaluate(data, split, output):
    spec = yaml.safe_load(data.read_text())
    names = [spec["names"][i] for i in range(len(spec["names"]))]
    base = data.parent
    paths = sorted(p for p in (base / spec[split]).iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
    if not paths:
        raise ValueError("Empty split")
    totals = {profile: {name: {"tp": 0, "fp": 0, "fn": 0} for name in names}
              for profile in ("precision", "precision_sliced")}
    durations = {profile: [] for profile in totals}
    fingerprints, cases = [], []
    # Cold start is measured separately; steady-state latency does not hide it in a percentile.
    cold_start = perf_counter()
    first = canonical_image(paths[0].read_bytes())[0]
    predict_image(first, ".png", .4, .7, profile="precision_sliced")
    cold_ms = (perf_counter() - cold_start) * 1000
    for index, path in enumerate(paths):
        content = path.read_bytes()
        canonical, width, height = canonical_image(content)
        label_path = path.parent.parent / "labels" / (path.stem + ".txt")
        labels = read_labels(label_path, names, width, height)
        fingerprints.append([path.name, hashlib.sha256(content).hexdigest(), hashlib.sha256(label_path.read_bytes()).hexdigest()])
        case = {"image": path.name, "profiles": {}}
        for profile in totals:
            started = perf_counter()
            prediction = predict_image(canonical, ".png", .4, .7, profile=profile)
            durations[profile].append((perf_counter() - started) * 1000)
            counts = operating_counts(prediction, labels, names)
            for name in names:
                for k in ("tp", "fp", "fn"):
                    totals[profile][name][k] += counts[name][k]
            case["profiles"][profile] = {"counts": counts, "candidateBoxes": prediction["count"]}
        cases.append(case)
        if (index + 1) % 25 == 0:
            print(f"{split}: {index + 1}/{len(paths)}", flush=True)
    result = {"images": len(paths), "fingerprint": hashlib.sha256(json.dumps(fingerprints).encode()).hexdigest(),
              "warmupMs": cold_ms, "profiles": {profile: {"counts": summarize(counts),
              "p50Ms": float(np.percentile(durations[profile], 50)), "p95Ms": float(np.percentile(durations[profile], 95))}
              for profile, counts in totals.items()}, "cases": cases}
    (output / (split + ".json")).write_text(json.dumps(result, ensure_ascii=False, indent=2))
    return {key: value for key, value in result.items() if key != "cases"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    report = {"createdAt": datetime.now(timezone.utc).isoformat(), "model": model_identity(),
              "policy": POLICY, "policySha256": POLICY_SHA256, "gate": GATE,
              "confidence": .4, "nmsIoU": .7, "matchIoU": .5, "newWeightsTrained": False,
              "fieldValidated": False, "defaultRuntimeChanged": False}
    destination = args.output / "comparison.json"
    def save():
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    save()
    report["validation"] = evaluate(args.data, "val", args.output)
    report["validationEligible"] = eligible(report["validation"]["profiles"])
    report["deploymentEligible"] = False
    save()
    if report["validationEligible"]:
        report["test"] = evaluate(args.data, "test", args.output)
        report["deploymentEligible"] = eligible(report["test"]["profiles"])
        save()
    print(json.dumps({k: v for k, v in report.items() if k not in {"policy", "gate"}}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
