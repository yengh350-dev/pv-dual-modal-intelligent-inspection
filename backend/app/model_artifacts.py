"""Fingerprint deployed artifacts without rehashing unchanged weights per frame."""
import hashlib
import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=32)
def _digest(path: str, size: int, mtime: int, ctime: int) -> str:
    with Path(path).open("rb") as handle:
        digest = hashlib.sha256()
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
        value = digest.hexdigest()
    stat = Path(path).stat()
    if (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns) != (size, mtime, ctime):
        raise ValueError("MODEL_ARTIFACT_CHANGED")
    return value


def artifact_sha256(path: Path) -> str:
    resolved = path.resolve()
    stat = resolved.stat()
    try:
        return _digest(str(resolved), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    except ValueError:
        # Opening an evicted cloud file can change ctime while hydrating it.
        # Only retry the same inode, length and mtime, then require a stable read.
        hydrated = resolved.stat()
        if ((stat.st_ino, stat.st_size, stat.st_mtime_ns) !=
                (hydrated.st_ino, hydrated.st_size, hydrated.st_mtime_ns)
                or stat.st_ctime_ns == hydrated.st_ctime_ns):
            raise
        return _digest(str(resolved), hydrated.st_size, hydrated.st_mtime_ns, hydrated.st_ctime_ns)


def detector_artifact(directory: Path, model_id: str) -> dict:
    card_path = directory / "model_card.json"
    card_hash = artifact_sha256(card_path)
    card = json.loads(card_path.read_text(encoding="utf-8"))
    if not isinstance(card, dict) or artifact_sha256(card_path) != card_hash or card.get("model_id") != model_id:
        raise ValueError("MODEL_CARD_INVALID")
    image_size = card.get("image_size")
    if not isinstance(image_size, int) or isinstance(image_size, bool) or not 32 <= image_size <= 4096:
        raise ValueError("MODEL_IMAGE_SIZE_INVALID")
    weights_hash = artifact_sha256(directory / "best.pt")
    if card.get("weights_sha256") and card["weights_sha256"] != weights_hash:
        raise ValueError("MODEL_WEIGHTS_MISMATCH")
    return {"modelId": model_id, "weightsSha256": weights_hash, "modelCardSha256": card_hash,
            "imageSize": image_size}
