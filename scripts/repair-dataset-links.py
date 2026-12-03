"""Rebase dangling dataset symlinks; preserve valid links and regular files."""
import argparse
import json
from pathlib import Path
from uuid import uuid4


def repair_links(directory, old_root, new_root, apply=False):
    records, unresolved = [], []
    for link in sorted(directory.rglob("*")):
        if not link.is_symlink() or link.exists():
            continue
        previous = link.readlink()
        if not previous.is_absolute():
            previous = link.parent / previous
        try:
            relative = previous.relative_to(old_root)
        except ValueError:
            continue
        target = new_root / relative
        if not target.is_file():
            unresolved.append(str(link.relative_to(directory)))
            continue
        if apply:
            temporary = link.with_name("." + link.name + ".rebase-" + uuid4().hex)
            try:
                temporary.symlink_to(target)
                temporary.replace(link)
            finally:
                temporary.unlink(missing_ok=True)
        records.append({"link": str(link.relative_to(directory)), "previous": str(previous), "target": str(target)})
    return {"applied": apply, "repaired": len(records) if apply else 0,
            "repairable": len(records), "unresolved": unresolved, "records": records}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset-dir", required=True, type=Path)
    parser.add_argument("--old-root", required=True, type=Path)
    parser.add_argument("--new-root", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if not args.dataset_dir.is_dir() or not args.new_root.is_dir():
        parser.error("Dataset and new source directory must exist")
    report = repair_links(args.dataset_dir.resolve(), args.old_root.absolute(), args.new_root.resolve(), args.apply)
    if args.report:
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "records"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
