"""Xuất 02_cleaned_json/ theo 20 task + manifest.csv (ghi file local)."""
from __future__ import annotations

import csv
import hashlib
import json
import os
from pathlib import Path

from .normalize import TASKS_20


def export_cleaned(rows: list, refs: list, out_dir: str | Path) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    by_task: dict[str, list] = {t: [] for t in TASKS_20}
    for r in rows:
        by_task[r["task"]].append(r)
    files, disputed_total = [], 0
    for task, items in by_task.items():
        if not items:
            continue
        p = out / f"{task}.json"
        p.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
        files.append(str(p))
        disputed_total += sum(1 for i in items if i.get("disputed"))
    if refs:
        rp = out / "parallel_reference.json"
        rp.write_text(json.dumps(refs, ensure_ascii=False, indent=1), encoding="utf-8")
        files.append(str(rp))
    manifest = out / "manifest.csv"
    with open(manifest, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "task", "so_dong", "sha256", "nguon", "disputed"])
        for task, items in by_task.items():
            if not items:
                continue
            raw = json.dumps(items, ensure_ascii=False).encode()
            w.writerow([f"{task}.json", task, len(items),
                        hashlib.sha256(raw).hexdigest()[:16],
                        ";".join(sorted({s for i in items for s in i["sources"]}))[:120],
                        sum(1 for i in items if i.get("disputed"))])
    return {"files": files, "manifest": str(manifest), "tasks": sum(1 for v in by_task.values() if v),
            "rows": len(rows), "refs": len(refs), "disputed": disputed_total}


def out_default(corpus: Path) -> Path:
    return corpus / "02_cleaned_json"
