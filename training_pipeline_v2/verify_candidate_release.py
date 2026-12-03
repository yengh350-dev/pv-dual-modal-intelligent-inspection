"""Separate canonical-pixel release audit; no activation or test-driven selection."""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.model_runtime import MODEL_DIR, model_identity
from train_precision_candidate import operating_point, accepted, GATE
from benchmark_thermal_inference import evaluate, snapshot_dataset, digest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--training-output", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    training = json.loads((args.training_output / "comparison.json").read_text())
    candidate = args.training_output / "candidate.pt"
    baseline = MODEL_DIR / "best.pt"
    data = args.training_output / "prepared/dataset.yaml"
    if (digest(candidate) != training["candidateWeightsSha256"] or
            digest(baseline) != training["sourceWeightsSha256"] or snapshot_dataset(data) != training["dataset"]):
        raise ValueError("Model or dataset no longer matches frozen training record")
    identity = model_identity()
    configurations = [{"id": "canonical_native", "imageSize": identity["imageSize"], "augment": False, "iou": .7},
                      {"id": "canonical_candidate640", "imageSize": 640, "augment": False, "iou": .7}]
    report = {"createdAt": datetime.now(timezone.utc).isoformat(), "sourceArtifact": identity,
        "candidateWeightsSha256": digest(candidate), "gate": GATE, "validation": training["validation"],
        "confidence": .4, "operatingPointPixels": "PIL decoded RGB; same pixels as canonical PNG worker input",
        "testUsedForSelection": False, "defaultRuntimeChanged": False, "deploymentEligible": False,
        "fieldValidated": False, "latencyBoundary": "Warm model-call P95, not network or whole API latency."}
    report["validationOperatingPoint"] = [operating_point(weights, data, config["imageSize"])
        for weights, config in zip((baseline, candidate), configurations)]
    report["validationEligible"] = accepted(*report["validation"], *report["validationOperatingPoint"])
    path = args.output / "release-audit.json"
    def save():
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    save()
    if report["validationEligible"]:
        report["test"] = [evaluate(weights, data, args.output, "test", config)
                          for weights, config in zip((baseline, candidate), configurations)]
        report["testOperatingPoint"] = [operating_point(weights, data, config["imageSize"], "test")
                          for weights, config in zip((baseline, candidate), configurations)]
        report["deploymentEligible"] = accepted(*report["test"], *report["testOperatingPoint"])
        save()
    if model_identity() != identity or digest(candidate) != report["candidateWeightsSha256"] or snapshot_dataset(data) != training["dataset"]:
        raise ValueError("Model or dataset changed during release verification")
    print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
