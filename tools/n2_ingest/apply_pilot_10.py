#!/usr/bin/env python3
"""Apply pilot: 10 câu sạch 2026-07 vào qbank.db nội bộ (thầy duyệt 2026-12-13).

- Mặc định DRY-RUN (không ghi). `--apply` mới: backup DB mẫu R1.5 → tạo chương
  PILOT-2026-07 (Try N2) nếu chưa có → clean từng dòng (P0#2) → insert status nhap.
- Đáp án: xdf 2026-07 (bản giáo viên nhớ lại, vision-read thủ công từ 2 ảnh trang
  https://xyz.xdf.cn/riyu/test/202607/15265746.html ngày 2026-12-13, chỉ dùng
  mondai 1–3 đã đối chiếu; Q11+ bỏ qua).
- Nguồn ghi vào tags (bảng questions KHÔNG có cột notes): nguon-pipiwaiyu-2026-07,
  nguon-xdf-202607.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import sqlite3
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(_HERE))
for _p in (os.path.dirname(_HERE), REPO, os.path.join(REPO, "qbank")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from n2_ingest import fetch as _fetch  # noqa: E402
from n2_ingest import parsers as _parsers  # noqa: E402
from n2_ingest.clean import clean_text  # noqa: E402

PIPIWAIYU_2026_07 = "https://pipiwaiyu.com/exam/jlpt-n2/2026-07"
# vision-read 2026-12-13 từ ảnh đáp án xdf (chỉ mondai 1–3, đủ cho Q1–Q13 free tier)
XDF_KEYS_2026_07 = {1: [4, 1, 1, 2, 3], 2: [4, 1, 3, 1, 2], 3: [4, 2, 3]}
TASK_BY_Q = {**{n: "kanji-doc" for n in range(1, 6)}, **{n: "kanji-viet" for n in range(6, 11)}}
DEFAULT_DB = "D:/AI/qbank/qbank/data/qbank.db"


def build_rows() -> tuple[list, list]:
    corpus = _fetch.corpus_dir(None)
    allow = _fetch.load_allowlist(corpus)
    text = _fetch.fetch(PIPIWAIYU_2026_07, allow)["text"]
    items, notes = _parsers.parse_pipiwaiyu(text, PIPIWAIYU_2026_07)
    ok, missing = _parsers.attach_xdf(items, XDF_KEYS_2026_07)
    rows, review = [], [{"n": m["n"], "reason": m["reason"]} for m in missing]
    review += [{"n": n.get("n"), "reason": n.get("reason", "")} for n in notes]
    for it in ok:
        if it["n"] not in TASK_BY_Q:
            review.append({"n": it["n"], "reason": "ngoài Q1–Q10 pilot"})
            continue
        cq = clean_text(it["question"])
        cc = [clean_text(x)["text"] for x in it["choices"]]
        if cq["disputed"]:
            review.append({"n": it["n"], "reason": f"disputed: {cq['disputed']}"})
            continue
        body = cq["text"] + "\n" + "\n".join(
            f"{L}. {c}" for L, c in zip("ABCD", cc))
        rows.append({"question": it["n"], "content": body,
                     "options": cc, "answer": it["answer"],
                     "task": TASK_BY_Q[it["n"]], "mapped": cq["mapped"]})
    return rows, review


def backup_db(db_path: str) -> str:
    if not os.path.isfile(db_path):
        raise FileNotFoundError(f"không thấy CSDL: {db_path}")
    bdir = os.path.join(os.path.dirname(db_path), "backup")
    os.makedirs(bdir, exist_ok=True)
    target = os.path.join(bdir, f"pre_n2ingest_{dt.datetime.now():%Y%m%d-%H%M%S}.db")
    shutil.copy2(db_path, target)
    if os.path.getsize(target) != os.path.getsize(db_path):
        raise RuntimeError("backup không khớp kích thước")
    return target


def ensure_chapter(db_path: str, textbook_id: int, code: str) -> int:
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute("SELECT id FROM chapters WHERE textbook_id=? AND code=?",
                           (textbook_id, code)).fetchone()
        if row:
            return row[0]
        cur = conn.execute("INSERT INTO chapters(textbook_id, code) VALUES(?, ?)",
                           (textbook_id, code))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _point_db(db_path: str) -> None:
    """Gán DB_PATH cho MỌI bản runtime đã nạp (top-level + qbank.runtime).

    db.py ưu tiên `from qbank import runtime` (namespace package) nên object
    khác với `import runtime` top-level — phải gán cả hai (bài học R3a)."""
    import sys as _sys
    for m in list(_sys.modules.values()):
        f = getattr(m, "__file__", "") or ""
        if os.path.basename(f) == "runtime.py" and hasattr(m, "DB_PATH"):
            m.DB_PATH = db_path


def run(db_path: str, textbook_id: int, chapter_code: str, *, apply: bool = False) -> dict:
    import runtime
    import validation

    rows, review = build_rows()
    if not os.path.isfile(db_path):
        raise FileNotFoundError(f"không thấy CSDL: {db_path}")
    _point_db(db_path)
    res: dict = {"mode": "apply" if apply else "dry-run", "rows": len(rows),
                 "review": len(review), "inserted": [], "backup": None,
                 "chapter": None, "review_detail": review}
    if not apply:
        return res
    backup = backup_db(db_path)
    ch_id = ensure_chapter(db_path, textbook_id, chapter_code)
    import app as _app
    _point_db(db_path)  # đặt SAU mọi import (app import có thể reset runtime)
    payloads = []
    for r in rows:
        data = {"chapter_id": ch_id, "content": r["content"], "qtype": "TN", "bloom": 2,
                "options": r["options"], "answer": r["answer"], "task": r["task"],
                "jlpt_level": "N2", "section": "moji_goi", "status": "nhap",
                "tags": "nguon-pipiwaiyu-2026-07,nguon-xdf-202607"}
        payloads.append(validation.clean_question(data))  # P0#2: lỗi thì dừng trước khi insert
    ids = [_app.insert_q(p) for p in payloads]
    res.update(backup=backup, chapter=ch_id, inserted=ids)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Apply pilot 10 câu 2026-07 (mặc định dry-run).")
    ap.add_argument("--db", default=os.environ.get("QBANK_DB") or DEFAULT_DB)
    ap.add_argument("--textbook-id", type=int, default=50)
    ap.add_argument("--chapter", default="PILOT-2026-07")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        res = run(args.db, args.textbook_id, args.chapter, apply=args.apply)
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        print(f"LỖI: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"[{res['mode']}] ứng viên: {res['rows']} · review: {res['review']} · "
              f"inserted: {len(res['inserted'])}")
        if res["backup"]:
            print("backup:", res["backup"], "| chương:", res["chapter"], "| ids:", res["inserted"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
