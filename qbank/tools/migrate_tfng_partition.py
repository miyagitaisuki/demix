#!/usr/bin/env python3
"""Tách 223 câu doc-tfng sang phân vùng riêng ngoài JLPT (không trash).

Mặc định **dry-run**: không sửa CSDL, chỉ in + `tfng_partition_report.md`.
Với `--apply`: backup DB mẫu R1.5 → tạo course/textbook/chapter mới → UPDATE
`chapter_id` (GIỮ NGUYÊN id/code/content/status) → verify.

Phân vùng mới: course `Ngoài JLPT — Đọc hiểu TFNG` + textbook `TFNG Bank` +
3 chapter (TFNG-MINNA ← Minna no Nihongo 1, TFNG-TRYN3 ← Try N3,
TFNG-TRYN2 ← Try N2).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import sqlite3
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

DEFAULT_DB = os.path.join(BASE, "data", "qbank.db")
BACKUP_DIR = os.path.join(BASE, "data", "backup")
COURSE_NAME = "Ngoài JLPT — Đọc hiểu TFNG"
TEXTBOOK_NAME = "TFNG Bank"
TEXTBOOK_CODE = "TFNG"
CHAPTERS = (("TFNG-MINNA", "Minna no Nihongo 1"),
            ("TFNG-TRYN3", "Try N3"),
            ("TFNG-TRYN2", "Try N2"))


def resolve_db(explicit: str | None = None) -> str:
    return explicit or os.environ.get("QBANK_DB") or DEFAULT_DB


def connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def tfng_rows(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute(
        """SELECT qs.id, qs.code, qs.chapter_id, ch.code AS chcode, t.name AS textbook
             FROM questions qs JOIN chapters ch ON ch.id = qs.chapter_id
             JOIN textbooks t ON t.id = ch.textbook_id
            WHERE qs.task = 'doc-tfng' ORDER BY qs.id""").fetchall()]


def targets(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Chia 223 câu theo giáo trình nguồn. Trả (di_chuyển, lạ)."""
    src = {tb: code for code, tb in CHAPTERS}
    move, odd = [], []
    for r in rows:
        if r["textbook"] in src:
            move.append({**r, "new_chapter": src[r["textbook"]]})
        else:
            odd.append(r)
    return move, odd


def backup_db(db_path: str, backup_dir: str = BACKUP_DIR) -> str:
    if not os.path.isfile(db_path):
        raise FileNotFoundError(f"không thấy CSDL: {db_path}")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    target = os.path.join(backup_dir, f"pre_tfng_partition_{stamp}.db")
    shutil.copy2(db_path, target)
    if os.path.getsize(target) != os.path.getsize(db_path):
        raise RuntimeError(f"backup không khớp kích thước: {target}")
    return target


def ensure_partition(conn: sqlite3.Connection) -> dict:
    cur = conn.execute("SELECT id FROM courses WHERE name=?", (COURSE_NAME,)).fetchone()
    course_id = cur["id"] if cur else conn.execute(
        "INSERT INTO courses(name) VALUES(?)", (COURSE_NAME,)).lastrowid
    tb = conn.execute("SELECT id FROM textbooks WHERE name=?", (TEXTBOOK_NAME,)).fetchone()
    tb_id = tb["id"] if tb else conn.execute(
        "INSERT INTO textbooks(name, code) VALUES(?, ?)", (TEXTBOOK_NAME, TEXTBOOK_CODE)).lastrowid
    if not conn.execute("SELECT 1 FROM course_textbooks WHERE course_id=? AND textbook_id=?",
                        (course_id, tb_id)).fetchone():
        conn.execute("INSERT INTO course_textbooks(course_id, textbook_id) VALUES(?, ?)",
                     (course_id, tb_id))
    out = {}
    for code, _ in CHAPTERS:
        ch = conn.execute("SELECT id FROM chapters WHERE textbook_id=? AND code=?",
                          (tb_id, code)).fetchone()
        out[code] = ch["id"] if ch else conn.execute(
            "INSERT INTO chapters(textbook_id, code) VALUES(?, ?)", (tb_id, code)).lastrowid
    return out


def run(db_path: str, out_dir: str, *, apply: bool = False,
        backup_dir: str = BACKUP_DIR) -> dict:
    if not os.path.isfile(db_path):
        raise FileNotFoundError(f"không thấy CSDL: {db_path}")
    os.makedirs(out_dir, exist_ok=True)
    conn = connect(db_path)
    try:
        rows = tfng_rows(conn)
        move, odd = targets(rows)
        total_before = conn.execute("SELECT COUNT(*) AS n FROM questions").fetchone()["n"]
    finally:
        conn.close()
    backup, moved = None, 0
    if apply:
        if odd:
            raise RuntimeError(f"có {len(odd)} câu tfng ngoài 3 giáo trình nguồn, dừng để kiểm tra")
        backup = backup_db(db_path, backup_dir)
        conn = connect(db_path)
        try:
            ch_ids = ensure_partition(conn)
            for r in move:
                conn.execute("UPDATE questions SET chapter_id=? WHERE id=?",
                             (ch_ids[r["new_chapter"]], r["id"]))
            conn.commit()
            moved = len(move)
            after = conn.execute(
                "SELECT COUNT(*) AS n FROM questions WHERE task='doc-tfng' AND chapter_id IN "
                "(SELECT id FROM chapters WHERE textbook_id=(SELECT id FROM textbooks WHERE name=?))",
                (TEXTBOOK_NAME,)).fetchone()["n"]
            left = conn.execute(
                "SELECT COUNT(*) AS n FROM questions WHERE task='doc-tfng' AND chapter_id NOT IN "
                "(SELECT id FROM chapters WHERE textbook_id=(SELECT id FROM textbooks WHERE name=?))",
                (TEXTBOOK_NAME,)).fetchone()["n"]
            total_after = conn.execute("SELECT COUNT(*) AS n FROM questions").fetchone()["n"]
            if after != len(move) or left != 0 or total_after != total_before:
                raise RuntimeError(f"verify lệch: mới={after}/{len(move)}, sót={left}, tổng {total_before}->{total_after}")
        finally:
            conn.close()
    report = os.path.join(out_dir, "tfng_partition_report.md")
    with open(report, "w", encoding="utf-8") as fh:
        fh.write("# Phân vùng doc-tfng (không trash)\n\n"
                 f"- Chế độ: **{'apply' if apply else 'dry-run'}**\n"
                 f"- Tổng câu doc-tfng: **{len(rows)}** (di chuyển: {len(move)}, lạ: {len(odd)})\n")
        if backup:
            fh.write(f"- Backup DB: `{backup}`\n- Đã chuyển: **{moved}** (giữ id/code/content/status)\n")
    return {"mode": "apply" if apply else "dry-run", "db": db_path, "tfng": len(rows),
            "move": len(move), "odd": len(odd), "moved": moved,
            "backup": backup, "report": report}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Tách doc-tfng sang phân vùng riêng (mặc định dry-run).")
    ap.add_argument("--db", help="CSDL (mặc định <qbank>/data/qbank.db hoặc QBANK_DB)")
    ap.add_argument("--out-dir", default=os.path.join(BASE, "data", "migration"))
    ap.add_argument("--apply", action="store_true", help="backup + UPDATE chapter_id (giữ id/code/content/status)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        res = run(resolve_db(args.db), args.out_dir, apply=args.apply)
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        print(f"LỖI: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"[{res['mode']}] doc-tfng: {res['tfng']} · di chuyển: {res['move']} · lạ: {res['odd']} · đã chuyển: {res['moved']}")
        print("báo cáo:", res["report"])
        if res["backup"]:
            print("backup DB:", res["backup"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
