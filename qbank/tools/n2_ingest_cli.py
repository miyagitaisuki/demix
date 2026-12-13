#!/usr/bin/env python3
"""PR-N1: ingest N2 từ nguồn Trung Quốc (local only).

Mặc định **dry-run**: không ghi DB, chỉ in + ``n2_ingest_report.md`` +
``needs_review_n2.csv``. ``--apply``: backup DB mẫu R1.5 rồi insert các
dòng qua ``validation.clean_question`` (P0#2), status ``nhap``.

Ví dụ:
  python tools/n2_ingest_cli.py --chapter-id 12                      # dry-run
  python tools/n2_ingest_cli.py --chapter-id 12 --apply               # backup + nạp
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import shutil
import sqlite3
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
SYS_TOOLS = os.path.join(BASE, "tools")
if SYS_TOOLS not in sys.path:
    sys.path.insert(0, SYS_TOOLS)

from n2_ingest import sources, normalize  # noqa: E402

DEFAULT_DB = os.path.join(BASE, "data", "qbank.db")
BACKUP_DIR = os.path.join(BASE, "data", "backup")
REPORT_NAME = "n2_ingest_report.md"
REVIEW_NAME = "needs_review_n2.csv"
REF_NAME = "parallel_reference.json"


def resolve_db(explicit: str | None = None) -> str:
    return explicit or os.environ.get("QBANK_DB") or DEFAULT_DB


def backup_db(db_path: str, backup_dir: str = BACKUP_DIR) -> str:
    if not os.path.isfile(db_path):
        raise FileNotFoundError(f"không thấy CSDL: {db_path}")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    target = os.path.join(backup_dir, f"pre_n2_ingest_{stamp}.db")
    shutil.copy2(db_path, target)
    if os.path.getsize(target) != os.path.getsize(db_path):
        raise RuntimeError(f"backup không khớp kích thước: {target}")
    return target


def chapter_exists(db_path: str, chapter_id: int) -> bool:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return bool(conn.execute("SELECT 1 FROM chapters WHERE id=?", (chapter_id,)).fetchone())
    finally:
        conn.close()


def run(db_path: str, corpus: str | None, out_dir: str, chapter_id: int,
        *, apply: bool = False, backup_dir: str = BACKUP_DIR) -> dict:
    import db
    import runtime
    import tasks
    import validation

    runtime.DB_PATH = db_path
    if not chapter_exists(db_path, chapter_id):
        raise ValueError(f"chapter_id không tồn tại: {chapter_id}")
    corpus_path = sources.resolve_corpus(corpus)
    files = sources.discover(corpus_path)
    os.makedirs(out_dir, exist_ok=True)

    cand_rows, review, refs, skipped = [], [], [], []
    for f in files:
        rel = os.path.relpath(f["path"], corpus_path)
        try:
            if f["path"].suffix.lower() == ".json":
                text = f["path"].read_text(encoding="utf-8-sig").lstrip()
                if '"ja"' in text[:2000] and '"question"' not in text[:2000]:
                    pairs, _ = normalize.load_parallel(f["path"])
                    refs.extend(pairs)
                    continue
                rows, rev = normalize.load_mcq_json(f["path"])
            elif f["path"].suffix.lower() == ".csv":
                pairs, _ = normalize.load_parallel(f["path"])
                refs.extend(pairs)
                continue
            else:
                skipped.append({"file": rel, "reason": "scan (pdf/ảnh): cần OCR, chưa chạy"})
                continue
        except (OSError, ValueError, json.JSONDecodeError) as e:
            review.append({"file": rel, "index": "", "reason": f"đọc lỗi: {e}"})
            continue
        for r in rows:
            r["_file"] = rel
            cand_rows.append(r)
        for r in rev:
            review.append({"file": rel, "index": r.get("index", ""), "reason": r.get("reason", "")})

    ok_rows,needs = [], review
    for r in cand_rows:
        src = r.pop("_source", r.pop("_file", ""))
        data = {"chapter_id": chapter_id, "content": r["Nội dung"], "qtype": "TN",
                "bloom": int(r["Mức"] or 2),
                "options": [c.split(". ", 1)[-1] for c in r["Nội dung"].split("\n")[1:5]],
                "answer": r["Đáp án"], "solution": r["Lời giải"], "passage": r["Đoạn văn"],
                "translation": r["Dịch"], "tags": ((r["Thẻ"] + ",") if r["Thẻ"] else "")
                + f"nguon-{os.path.basename(src).split('#')[0]}",
                "task": r["Dạng bài"], "jlpt_level": "N2", "section": "",
                "status": "nhap"}
        try:
            import jlpt_axis
            task = tasks.resolve_task(data["task"])
            if task:
                data["task"] = task
                data["section"] = jlpt_axis.task_to_part(task)
        except Exception:
            pass
        try:
            payload = validation.clean_question(data)
            ok_rows.append({"payload": payload, "file": src})
        except ValueError as e:
            needs.append({"file": src, "index": "", "reason": str(e)})

    backup, inserted = None, 0
    if apply and ok_rows:
        backup = backup_db(db_path, backup_dir)
        import app as _app
        for r in ok_rows:
            _app.insert_q(r["payload"])
            inserted += 1

    report = os.path.join(out_dir, REPORT_NAME)
    _write_report(report, "apply" if apply else "dry-run", files, ok_rows, needs,
                  refs, skipped, backup, inserted)
    with open(os.path.join(out_dir, REVIEW_NAME), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=["file", "index", "reason"])
        w.writeheader()
        w.writerows(needs)
    with open(os.path.join(out_dir, REF_NAME), "w", encoding="utf-8") as fh:
        json.dump(refs, fh, ensure_ascii=False, indent=1)
    return {"mode": "apply" if apply else "dry-run", "db": db_path,
            "files": len(files), "candidates": len(ok_rows),
            "review": len(needs), "parallel_refs": len(refs),
            "skipped_scan": len(skipped), "inserted": inserted,
            "backup": backup, "report": report}


def _write_report(path, mode, files, ok_rows, review, refs, skipped, backup, inserted):
    lines = ["# PR-N1 — ingest N2 (nguồn Trung Quốc, local only)", "",
             f"- Chế độ: **{mode}**", f"- File phát hiện: **{len(files)}**",
             f"- Dòng đạt (MCQ OpenJLPT): **{len(ok_rows)}**",
             f"- Dòng needs_review: **{len(review)}**",
             f"- Parallel ja/zh (reference, không insert): **{len(refs)}**",
             f"- Scan chờ OCR: **{len(skipped)}**"]
    if backup:
        lines.append(f"- Backup DB: `{backup}`")
    if mode == "apply":
        lines.append(f"- Đã insert (status nhap): **{inserted}**")
    if review:
        lines += ["", "## Needs review", "| file | index | lý do |",
                  "| --- | --- | --- |"]
        lines += [f"| {r['file']} | {r['index']} | {r['reason'][:80]} |" for r in review[:100]]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Ingest N2 local (mặc định dry-run, không ghi DB).")
    ap.add_argument("--db", help="CSDL (mặc định <qbank>/data/qbank.db hoặc QBANK_DB)")
    ap.add_argument("--corpus", help=f"thư mục corpus (mặc định ${sources.CORPUS_ENV})")
    ap.add_argument("--out-dir", default=os.path.join(BASE, "data", "n1_ingest"))
    ap.add_argument("--chapter-id", type=int, required=True, help="chương nạp câu vào (phải tồn tại)")
    ap.add_argument("--apply", action="store_true", help="backup DB + insert (status nhap)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        res = {k: v for k, v in run(resolve_db(args.db), args.corpus, args.out_dir,
                                    args.chapter_id, apply=args.apply).items() if k != "ok_rows"}
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        print(f"LỖI: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({k: v for k, v in res.items()}, ensure_ascii=False, indent=2))
    else:
        print(f"[{res['mode']}] file: {res['files']} · đạt: {res['candidates']} · "
              f"review: {res['review']} · parallel_ref: {res['parallel_refs']} · "
              f"chờ OCR: {res['skipped_scan']} · insert: {res['inserted']}")
        print("báo cáo:", res["report"])
        if res["backup"]:
            print("backup DB:", res["backup"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
