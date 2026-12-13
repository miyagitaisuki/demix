#!/usr/bin/env python3
"""Liệt kê / cách ly câu TN có hơn 4 phương án (R3c — khoá OMR A–D).

Câu nối tiêu đề (thẻ `noitieude`, tối đa 12 phương án, chấm tay) được LOẠI TRỪ —
script chỉ chạm câu TN thường >4 phương án, là những câu phiếu v2 không đọc được.

Mặc định là **dry-run**: không sửa CSDL, chỉ in danh sách + ghi
`shrink_5_options_report.md`. Với `--apply`: ghi **JSON backup** toàn bộ câu
sắp chuyển, rồi đưa vào **bảng trash** (khôi phục được, không xoá cứng),
KHÔNG tự cắt/bịa phương án.

Ví dụ:
  python tools/shrink_5_options.py                      # dry-run
  python tools/shrink_5_options.py --apply              # backup JSON + trash
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sqlite3
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import stats  # noqa: E402

DEFAULT_DB = os.path.join(BASE, "data", "qbank.db")
BACKUP_DIR = os.path.join(BASE, "data", "backup")
MATCH_TAG = ",noitieude,"


def resolve_db(explicit: str | None = None) -> str:
    return explicit or os.environ.get("QBANK_DB") or DEFAULT_DB


def targets(db_path: str) -> list[dict]:
    """Câu TN thường có >4 phương án (loại trừ nối tiêu đề)."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """SELECT qs.id, qs.code, qs.task, qs.status, qs.bloom, qs.content, qs.options, qs.answer,
                      qs.tags, ch.code AS chapter_code, t.name AS textbook
                 FROM questions qs JOIN chapters ch ON ch.id = qs.chapter_id
                 JOIN textbooks t ON t.id = ch.textbook_id
                WHERE UPPER(COALESCE(qs.qtype, 'TN')) = 'TN'
             ORDER BY qs.id"""
        ).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        try:
            opts = json.loads(r["options"] or "[]")
        except (TypeError, ValueError):
            opts = []
        if len(opts) <= 4:
            continue
        tags = {(t or "").strip().lower() for t in str(r["tags"] or "").split(",") if (t or "").strip()}
        if "noitieude" in tags:
            continue  # nối tiêu đề: giữ 12, chấm tay
        out.append({"id": r["id"], "code": r["code"], "task": r["task"], "status": r["status"],
                    "bloom": r["bloom"], "nopts": len(opts), "chapter_code": r["chapter_code"],
                    "textbook": r["textbook"],
                    "snippet": (r["content"] or "").replace("\n", " ")[:100]})
    return out


def backup_json(rows: list[dict], backup_dir: str, now: dt.datetime | None = None) -> str:
    os.makedirs(backup_dir, exist_ok=True)
    stamp = (now or dt.datetime.now()).strftime("%Y%m%d-%H%M%S")
    path = os.path.join(backup_dir, f"pre_shrink_5_options_{stamp}.json")
    payload = {"created_at": (now or dt.datetime.now()).isoformat(timespec="seconds"),
               "count": len(rows), "rows": rows, "note": "câu TN >4 PA, chờ người duyệt bỏ 1 PA rồi restore"}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)
    with open(path, encoding="utf-8") as fh:
        assert json.load(fh)["count"] == len(rows), "backup JSON không khớp số dòng"
    return path


def write_report(rows: list[dict], path: str, mode: str, backup: str | None, moved: int) -> None:
    lines = ["# R3c — câu TN có hơn 4 phương án (phiếu v2 không đọc được)", "",
             f"- Chế độ: **{mode}**", f"- Tổng số: **{len(rows)}**"]
    if backup:
        lines.append(f"- Backup JSON: `{backup}`")
    if mode == "apply":
        lines.append(f"- Đã chuyển vào trash: **{moved}** (khôi phục được, chờ người duyệt bỏ 1 PA)")
    lines += ["", "| Mã câu | Dạng bài | Trạng thái | Số PA | Chương | Trích nội dung |",
              "| --- | --- | --- | ---: | --- | --- |"]
    for r in rows:
        lines.append(f"| {r['code'] or r['id']} | {r['task'] or ''} | {r['status'] or ''} | "
                     f"{r['nopts']} | {r['chapter_code']} | {r['snippet'][:60]} |")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def run(db_path: str, out_dir: str, *, apply: bool = False,
        backup_dir: str = BACKUP_DIR) -> dict:
    if not os.path.isfile(db_path):
        raise FileNotFoundError(f"không thấy CSDL: {db_path}")
    os.makedirs(out_dir, exist_ok=True)
    rows = targets(db_path)
    backup, moved = None, 0
    if apply and rows:
        backup = backup_json(rows, backup_dir)
        res = stats.trash_questions([r["id"] for r in rows])
        moved = res["deleted"]
    report = os.path.join(out_dir, "shrink_5_options_report.md")
    write_report(rows, report, "apply" if apply else "dry-run", backup, moved)
    return {"mode": "apply" if apply else "dry-run", "db": db_path, "candidates": len(rows),
            "moved": moved, "backup": backup, "report": report,
            "by_task": _count(rows, "task"), "by_status": _count(rows, "status")}


def _count(rows: list[dict], key: str) -> dict:
    out: dict[str, int] = {}
    for r in rows:
        out[str(r.get(key) or "")] = out.get(str(r.get(key) or ""), 0) + 1
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Liệt kê / cách ly câu TN >4 phương án (mặc định dry-run).")
    ap.add_argument("--db", help="đường dẫn CSDL (mặc định <qbank>/data/qbank.db hoặc QBANK_DB)")
    ap.add_argument("--out-dir", default=os.path.join(BASE, "data", "migration"))
    ap.add_argument("--apply", action="store_true", help="backup JSON + đưa vào trash (không xoá cứng)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        res = run(resolve_db(args.db), args.out_dir, apply=args.apply)
    except (FileNotFoundError, RuntimeError) as e:
        print(f"LỖI: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"[{res['mode']}] câu TN >4 PA: {res['candidates']} · đã chuyển trash: {res['moved']}")
        print("theo dạng bài:", res["by_task"] or "—")
        print("theo trạng thái:", res["by_status"] or "—")
        print("báo cáo:", res["report"])
        if res["backup"]:
            print("backup JSON:", res["backup"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
