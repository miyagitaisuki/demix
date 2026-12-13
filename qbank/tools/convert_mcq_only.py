#!/usr/bin/env python3
"""Chuyển CSDL QBank sang trục JLPT mới: 100% trắc nghiệm A–D (R2).

Dạng bài không còn trong trục mới (xem `jlpt_axis.REMOVED_TASKS`):
  np-dungsai, doc-dungsai (đúng/sai), doc-dien, doc-ghinhan (điền/nhãn sơ đồ), viet-sakubun (tự luận)

Quy trình an toàn — mặc định là **dry-run**:
  1. (dry-run) liệt kê câu sẽ chuyển, KHÔNG động vào CSDL.
  2. (--apply) ghi **JSON backup** toàn bộ câu sắp chuyển, rồi đưa vào **bảng trash** (không xoá mù),
     chỉ sau đó mới DELETE khỏi `questions` — cùng cơ chế với nút "Xoá" trong app.

Ví dụ:
  python tools/convert_mcq_only.py                      # dry-run + báo cáo
  python tools/convert_mcq_only.py --apply              # backup JSON + trash + xoá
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

import jlpt_axis  # noqa: E402

DEFAULT_DB = os.path.join(BASE, "data", "qbank.db")
BACKUP_DIR = os.path.join(BASE, "data", "backup")


def resolve_db(explicit: str | None = None) -> str:
    return explicit or os.environ.get("QBANK_DB") or DEFAULT_DB


def targets(conn: sqlite3.Connection) -> list[dict]:
    """Câu thuộc dạng đã bỏ (theo task) hoặc qtype không phải TN."""
    removed = tuple(jlpt_axis.REMOVED_TASKS)
    ph = ",".join("?" * len(removed))
    sql = f"""
        SELECT qs.id, qs.code, qs.status, qs.qtype, qs.task, qs.content, qs.options, qs.answer,
               qs.solution, qs.transcript, qs.translation, qs.passage, qs.bloom, qs.chapter_id,
               ch.code AS chapter_code
          FROM questions qs JOIN chapters ch ON ch.id = qs.chapter_id
         WHERE qs.task IN ({ph}) OR UPPER(COALESCE(qs.qtype,'TN')) <> 'TN'
      ORDER BY qs.id
    """
    rows = conn.execute(sql, removed).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["reason"] = jlpt_axis.removed_task_reason(d["task"]) or f"qtype={d['qtype']} (ngoài trắc nghiệm A–D)"
        out.append(d)
    return out


def backup_json(rows: list[dict], backup_dir: str, now: dt.datetime | None = None) -> str:
    os.makedirs(backup_dir, exist_ok=True)
    stamp = (now or dt.datetime.now()).strftime("%Y%m%d-%H%M%S")
    path = os.path.join(backup_dir, f"pre_mcq_conversion_{stamp}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"created_at": (now or dt.datetime.now()).isoformat(timespec="seconds"),
                   "count": len(rows), "rows": rows}, fh, ensure_ascii=False, indent=1)
    # đọc lại để chắc chắn file ghi được và đủ dòng
    with open(path, encoding="utf-8") as fh:
        check = json.load(fh)
    if check["count"] != len(rows):
        raise RuntimeError(f"backup JSON không khớp số dòng: {path}")
    return path


def move_to_trash(conn: sqlite3.Connection, rows: list[dict], now: dt.datetime | None = None) -> int:
    """Ghi từng câu vào bảng trash rồi xoá khỏi questions — giống trash_questions() của app."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(trash)")}
    if not cols:
        conn.execute("""CREATE TABLE IF NOT EXISTS trash(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                deleted_at TEXT NOT NULL, code TEXT NOT NULL DEFAULT '', item TEXT NOT NULL)""")
    stamp = (now or dt.datetime.now()).isoformat(timespec="seconds")
    moved = 0
    for row in rows:
        conn.execute("INSERT INTO trash(deleted_at, code, item) VALUES(?,?,?)",
                     (stamp, row["code"] or "", json.dumps(row, ensure_ascii=False)))
        for table, col in (("exam_usage", "question_id"), ("question_results", "question_id")):
            if conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                conn.execute(f"DELETE FROM {table} WHERE {col}=?", (row["id"],))
        conn.execute("DELETE FROM questions WHERE id=?", (row["id"],))
        moved += 1
    conn.commit()
    return moved


def run(db_path: str, *, apply: bool = False, backup_dir: str = BACKUP_DIR) -> dict:
    if not os.path.isfile(db_path):
        raise FileNotFoundError(f"không thấy CSDL: {db_path}")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = targets(conn)
        backup = None
        moved = 0
        if apply and rows:
            backup = backup_json(rows, backup_dir)
            moved = move_to_trash(conn, rows)
    finally:
        conn.close()
    return {"mode": "apply" if apply else "dry-run", "db": db_path,
            "candidates": len(rows), "moved": moved, "backup": backup,
            "by_task": _count(rows, "task"), "by_qtype": _count(rows, "qtype")}


def _count(rows: list[dict], key: str) -> dict:
    out: dict[str, int] = {}
    for r in rows:
        out[str(r.get(key) or "")] = out.get(str(r.get(key) or ""), 0) + 1
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Chuyển CSDL sang 100% trắc nghiệm A–D (mặc định dry-run).")
    ap.add_argument("--db", help="đường dẫn CSDL (mặc định <qbank>/data/qbank.db hoặc QBANK_DB)")
    ap.add_argument("--apply", action="store_true", help="backup JSON + đưa vào trash + xoá khỏi questions")
    ap.add_argument("--json", action="store_true", help="in JSON tóm tắt")
    args = ap.parse_args(argv)
    try:
        res = run(resolve_db(args.db), apply=args.apply)
    except (FileNotFoundError, RuntimeError) as e:
        print(f"LỖI: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"[{res['mode']}] câu cần chuyển: {res['candidates']} · đã chuyển: {res['moved']}")
        print("theo dạng bài:", res["by_task"] or "—")
        print("theo loại:", res["by_qtype"] or "—")
        if res["backup"]:
            print("backup JSON:", res["backup"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
