#!/usr/bin/env python3
"""Migration & QC 4 giỏ cho CSDL QBank cũ (R1.5).

Mặc định chạy **dry-run**: không sửa CSDL, chỉ xuất
`migration_report.md` + `needs_review_queue.csv` để người duyệt.

Bốn giỏ:
  DROP_NON_JLPT     câu không thuộc phạm vi JLPT (nội dung không có chữ Nhật, hoặc
                    giáo trình ngoài JLPT) -> cách ly (status='ngung'); --hard-delete để xoá.
  AUTO_FIX_UI       lỗi định dạng máy sửa được: U+3000, ký tự điều khiển, đáp án chữ
                    thường, furigana hỏng, tag chưa chuẩn hoá, options JSON hỏng.
  NEED_FIX_CONTENT  câu status='nhap' có lỗi nội dung phải người sửa: thiếu đáp án,
                    đáp án không nằm trong phương án, TN < 2 phương án, trùng nội dung,
                    thiếu transcript cho task nghe... -> chỉ ghi vào hàng đợi, KHÔNG sửa.
  PASS_CLEAN        câu sạch, chỉ bổ sung jlpt_level/section suy ra được.

Trước mọi lần ghi (`--apply`), luôn backup tự động sang
`qbank/data/backup/pre_jlpt_migration_<timestamp>.db`.

Ví dụ:
  python tools/migrate_jlpt.py                       # dry-run, xuất báo cáo
  python tools/migrate_jlpt.py --apply               # backup + sửa thật
  python tools/migrate_jlpt.py --apply --hard-delete # xoá hẳn DROP_NON_JLPT
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(BASE, "data", "qbank.db")
BACKUP_DIR = os.path.join(BASE, "data", "backup")

BUCKETS = ("DROP_NON_JLPT", "AUTO_FIX_UI", "NEED_FIX_CONTENT", "PASS_CLEAN")

#: JLPT section suy ra từ mã dạng bài hiện có.
TASK_SECTION = {
    "kanji-doc": "moji", "kanji-viet": "moji",
    "np-chon": "goi", "np-dien": "goi", "np-dungsai": "goi",
    "doc-noidung": "dokkai", "doc-tfng": "dokkai", "doc-tieude": "dokkai",
    "doc-ghinhan": "dokkai", "doc-dien": "dokkai", "viet-traloi": "hyougen",
    "nghe-kadai": "choukai", "nghe-point": "choukai", "nghe-hatsuwa": "choukai",
    "nghe-sokuji": "choukai",
}

#: Task bắt buộc có transcript (câu nghe).
TASKS_NEED_TRANSCRIPT = {"nghe-kadai", "nghe-point", "nghe-hatsuwa", "nghe-sokuji"}

JP_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]")
CTRL_RE = re.compile(r"[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]")
FURIGANA_BAD_RE = re.compile(r"\{(?![^{}]*\|)[^{}]*\}")
NON_JLPT_TEXTBOOK_RE = re.compile(r"ielts|toeic|toefl|jlpt\s*n[1-5]\s*$", re.I)


# ---------------------------------------------------------------- hạ tầng


def resolve_db_path(explicit: str | None = None) -> str:
    """Ưu tiên --db, rồi QBANK_DB, rồi <qbank>/data/qbank.db."""
    return explicit or os.environ.get("QBANK_DB") or DEFAULT_DB


def backup_db(db_path: str, backup_dir: str = BACKUP_DIR, now: dt.datetime | None = None) -> str:
    """Copy CSDL sang pre_jlpt_migration_<timestamp>.db, kiểm tra kích thước sau khi copy."""
    if not os.path.isfile(db_path):
        raise FileNotFoundError(f"không thấy CSDL: {db_path}")
    os.makedirs(backup_dir, exist_ok=True)
    stamp = (now or dt.datetime.now()).strftime("%Y%m%d-%H%M%S")
    target = os.path.join(backup_dir, f"pre_jlpt_migration_{stamp}.db")
    if os.path.exists(target):
        target = os.path.join(backup_dir, f"pre_jlpt_migration_{stamp}-{os.getpid()}.db")
    shutil.copy2(db_path, target)
    if os.path.getsize(target) != os.path.getsize(db_path):
        raise RuntimeError(f"backup không khớp kích thước: {target}")
    return target


def connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


# ---------------------------------------------------------------- phân loại


def normalize_ui(text: str) -> tuple[str, list[str]]:
    """Sửa lỗi định dạng máy sửa được, trả về (chuỗi mới, danh sách việc đã sửa)."""
    fixes: list[str] = []
    out = text or ""
    if "\u3000" in out:
        out = out.replace("\u3000", " ")
        fixes.append("thay U+3000 bằng dấu cách")
    if CTRL_RE.search(out):
        out = CTRL_RE.sub("", out)
        fixes.append("bỏ ký tự điều khiển")
    if re.search(r"[ \t]{2,}", out):
        out = re.sub(r"[ \t]{2,}", " ", out)
        fixes.append("gộp dấu cách thừa")
    if re.search(r" +\n", out):
        out = re.sub(r" +\n", "\n", out)
        fixes.append("bỏ dấu cách cuối dòng")
    stripped = out.strip()
    if stripped != out:
        out = stripped
        fixes.append("bỏ khoảng trắng đầu/cuối")
    if FURIGANA_BAD_RE.search(out):
        out = FURIGANA_BAD_RE.sub(lambda m: m.group(0).strip("{}"), out)
        fixes.append("bỏ furigana thiếu dấu |")
    return out, fixes


def normalize_options(raw: str) -> tuple[list[str], list[str]]:
    fixes: list[str] = []
    try:
        data = json.loads(raw or "[]")
    except (TypeError, ValueError):
        data = [x for x in re.split(r"\r?\n", str(raw or "")) if x.strip()]
        fixes.append("options JSON hỏng: tách lại theo dòng")
    if isinstance(data, dict):
        data = list(data.values())
        fixes.append("options là object: lấy giá trị")
    out = []
    for item in data if isinstance(data, list) else []:
        val, sub = normalize_ui(str(item))
        if sub:
            fixes.append(f"phương án: {', '.join(sub)}")
        out.append(val)
    return out, fixes


def normalize_tags(raw: str) -> tuple[str, list[str]]:
    parts = [p.strip() for p in str(raw or "").split(",") if p.strip()]
    norm = [p.lower() for p in parts]
    if not norm:
        return "", (["bỏ thẻ rỗng"] if parts else [])
    joined = "," + ",".join(norm) + ","
    if joined != str(raw or ""):
        return joined, ["chuẩn hoá thẻ (lower, có dấu phẩy hai đầu)"]
    return str(raw), []


def infer_level(scope: dict | None, textbook_name: str) -> str:
    """Ưu tiên scope của chương; chỉ suy từ tên giáo trình khi thật rõ (Nx)."""
    lvl = str((scope or {}).get("jlpt_level") or "").strip().upper()
    if lvl in ("N5", "N4", "N3", "N2", "N1"):
        return lvl
    m = re.search(r"N([1-5])", textbook_name or "")
    return f"N{m.group(1)}" if m else ""


def is_non_jlpt(content: str, textbook_name: str, scope: dict | None) -> bool:
    """Ngoài JLPT khi: giáo trình ghi rõ IELTS/TOEIC/TOEFL, hoặc nội dung không có chữ Nhật."""
    if NON_JLPT_TEXTBOOK_RE.search(textbook_name or "") and not re.search(r"jlpt", textbook_name or "", re.I):
        return True
    if not JP_RE.search(content or ""):
        return True
    return False


def content_problems(row, options: list[str]) -> list[str]:
    """Lỗi nội dung cần người sửa (chỉ áp cho câu nháp)."""
    probs: list[str] = []
    qtype = (row["qtype"] or "").upper()
    answer = (row["answer"] or "").strip()
    content = (row["content"] or "").strip()
    task = (row["task"] or "").strip()
    if not content:
        probs.append("thiếu nội dung")
    if not answer:
        probs.append("thiếu đáp án")
    elif qtype == "TN":
        letters = "ABCDEFGHIJKL"
        if len(options) < 2:
            probs.append("trắc nghiệm dưới 2 phương án")
        elif answer.upper() not in letters[:len(options)]:
            probs.append("đáp án ngoài danh sách phương án")
    if task in TASKS_NEED_TRANSCRIPT and not (row["transcript"] or "").strip():
        probs.append("câu nghe thiếu transcript")
    if qtype == "TL" and not (row["solution"] or "").strip():
        probs.append("tự luận thiếu tiêu chí chấm")
    return probs


def classify(row, scope: dict, textbook_name: str) -> dict:
    """Trả về {bucket, reason, fixes, new_content, new_options, new_answer, new_tags, level, section}."""
    content = row["content"] or ""
    options, opt_fixes = normalize_options(row["options"])
    new_content, c_fixes = normalize_ui(content)
    new_tags, t_fixes = normalize_tags(row["tags"])
    answer = (row["answer"] or "").strip()
    a_fixes = []
    if (row["qtype"] or "").upper() == "TN" and answer and answer != answer.upper():
        answer = answer.upper()
        a_fixes.append("đáp án chữ thường -> chữ hoa")
    fixes = c_fixes + opt_fixes + t_fixes + a_fixes
    level = infer_level(scope, textbook_name)
    section = TASK_SECTION.get((row["task"] or "").strip(), "")
    base = {"fixes": fixes, "new_content": new_content, "new_options": options, "new_answer": answer,
            "new_tags": new_tags, "level": level, "section": section}

    if is_non_jlpt(content, textbook_name, scope):
        return dict(base, bucket="DROP_NON_JLPT",
                    reason="giáo trình ngoài JLPT hoặc nội dung không có chữ Nhật")
    probs = content_problems(row, options)
    if (row["status"] or "") == "nhap" and probs:
        return dict(base, bucket="NEED_FIX_CONTENT", reason="; ".join(probs))
    if fixes:
        return dict(base, bucket="AUTO_FIX_UI", reason="; ".join(fixes))
    return dict(base, bucket="PASS_CLEAN", reason="sạch" if not probs else "; ".join(probs))


# ---------------------------------------------------------------- chạy


def load_rows(conn: sqlite3.Connection, *, apply: bool = False):
    """Đọc toàn bộ câu hỏi. Dry-run TUYỆT ĐỐI không ghi: thiếu cột thì đọc bằng '' thay vì ALTER."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(questions)")}
    missing = [c for c in ("jlpt_level", "section") if c not in cols]
    if missing and apply:
        for need in missing:
            conn.execute(f"ALTER TABLE questions ADD COLUMN {need} TEXT NOT NULL DEFAULT ''")
        cols |= set(missing)
    level_expr = "qs.jlpt_level" if "jlpt_level" in cols else "''"
    section_expr = "qs.section" if "section" in cols else "''"
    sql = f"""
        SELECT qs.id, qs.code, qs.status, qs.qtype, qs.content, qs.options, qs.answer,
               qs.transcript, qs.solution, qs.tags, qs.task,
               {level_expr} AS jlpt_level, {section_expr} AS section,
               ch.code AS chapter_code, ch.scope AS chapter_scope, t.name AS textbook_name
          FROM questions qs
          JOIN chapters ch ON ch.id = qs.chapter_id
          JOIN textbooks t ON t.id = ch.textbook_id
      ORDER BY qs.id
    """
    return conn.execute(sql).fetchall()


def plan(conn, *, apply: bool = False) -> list[dict]:
    out = []
    for row in load_rows(conn, apply=apply):
        try:
            scope = json.loads(row["chapter_scope"] or "{}")
        except (TypeError, ValueError):
            scope = {}
        item = classify(row, scope, row["textbook_name"] or "")
        item["id"] = row["id"]
        item["code"] = row["code"]
        item["chapter_code"] = row["chapter_code"]
        item["status"] = row["status"]
        item["task"] = row["task"]
        item["snippet"] = (row["content"] or "").replace("\n", " ")[:120]
        item["old_level"] = row["jlpt_level"] or ""
        item["old_section"] = row["section"] or ""
        out.append(item)
    return out


def apply_plan(conn, items: list[dict], hard_delete: bool) -> dict:
    stats = {"quarantined": 0, "deleted": 0, "auto_fixed": 0, "level_filled": 0, "section_filled": 0}
    for it in items:
        if it["bucket"] == "DROP_NON_JLPT":
            if hard_delete:
                conn.execute("DELETE FROM questions WHERE id=?", (it["id"],))
                stats["deleted"] += 1
            else:
                conn.execute("UPDATE questions SET status='ngung' WHERE id=? AND status<>'ngung'", (it["id"],))
                stats["quarantined"] += 1
            continue
        if it["bucket"] == "NEED_FIX_CONTENT":
            continue
        sets, args = [], []
        if it["bucket"] == "AUTO_FIX_UI":
            sets += ["content=?", "options=?", "answer=?", "tags=?"]
            args += [it["new_content"], json.dumps(it["new_options"], ensure_ascii=False), it["new_answer"], it["new_tags"]]
            stats["auto_fixed"] += 1
        if it["bucket"] in ("AUTO_FIX_UI", "PASS_CLEAN"):
            if not it["old_level"] and it["level"]:
                sets.append("jlpt_level=?")
                args.append(it["level"])
                stats["level_filled"] += 1
            if not it["old_section"] and it["section"]:
                sets.append("section=?")
                args.append(it["section"])
                stats["section_filled"] += 1
        if sets:
            args.append(it["id"])
            conn.execute(f"UPDATE questions SET {', '.join(sets)} WHERE id=?", args)
    conn.commit()
    return stats


def write_report(items: list[dict], path: str, stats: dict | None, backup: str | None, mode: str) -> None:
    counts = {b: sum(1 for i in items if i["bucket"] == b) for b in BUCKETS}
    lines = ["# Migration & QC báo cáo — 4 giỏ JLPT", "",
             f"- Chế độ: **{mode}**", f"- Tổng số câu: **{len(items)}**"]
    if backup:
        lines.append(f"- Backup: `{backup}`")
    lines += ["", "| Giỏ | Số câu | Ý nghĩa |", "| --- | ---: | --- |",
              f"| DROP_NON_JLPT | {counts['DROP_NON_JLPT']} | ngoài JLPT -> cách ly |",
              f"| AUTO_FIX_UI | {counts['AUTO_FIX_UI']} | lỗi định dạng, máy sửa được |",
              f"| NEED_FIX_CONTENT | {counts['NEED_FIX_CONTENT']} | câu nháp cần người sửa |",
              f"| PASS_CLEAN | {counts['PASS_CLEAN']} | sạch, chỉ bổ sung jlpt_level/section |", ""]
    if stats:
        lines += ["## Đã ghi vào CSDL", "",
                  f"- cách ly: {stats['quarantined']} · xoá hẳn: {stats['deleted']} · sửa UI: {stats['auto_fixed']}"
                  f" · điền jlpt_level: {stats['level_filled']} · điền section: {stats['section_filled']}", ""]
    for bucket in BUCKETS:
        rows = [i for i in items if i["bucket"] == bucket]
        if not rows:
            continue
        lines += [f"## {bucket} ({len(rows)})", "", "| Mã câu | Chương | Dạng bài | Lý do | Trích nội dung |",
                  "| --- | --- | --- | --- | --- |"]
        for r in rows[:50]:
            lines.append(f"| {r['code'] or r['id']} | {r['chapter_code']} | {r['task'] or ''} | "
                         f"{r['reason']} | {r['snippet'][:60]} |")
        if len(rows) > 50:
            lines.append(f"| … | | | còn {len(rows) - 50} câu | |")
        lines.append("")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def write_queue(items: list[dict], path: str) -> int:
    rows = [i for i in items if i["bucket"] in ("NEED_FIX_CONTENT", "DROP_NON_JLPT")]
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["code", "bucket", "chapter_code", "task", "status", "reason", "snippet"])
        for r in rows:
            w.writerow([r["code"] or r["id"], r["bucket"], r["chapter_code"], r["task"] or "",
                        r["status"] or "", r["reason"], r["snippet"]])
    return len(rows)


def run(db_path: str, out_dir: str, *, apply: bool = False, hard_delete: bool = False,
        backup_dir: str = BACKUP_DIR) -> dict:
    if not os.path.isfile(db_path):
        raise FileNotFoundError(f"không thấy CSDL: {db_path}")
    os.makedirs(out_dir, exist_ok=True)
    backup = None
    if apply:
        backup = backup_db(db_path, backup_dir)
    conn = connect(db_path)
    try:
        items = plan(conn, apply=apply)
        stats = apply_plan(conn, items, hard_delete) if apply else None
    finally:
        conn.close()
    mode = "apply" if apply else "dry-run"
    report = os.path.join(out_dir, "migration_report.md")
    queue = os.path.join(out_dir, "needs_review_queue.csv")
    write_report(items, report, stats, backup, mode)
    queued = write_queue(items, queue)
    counts = {b: sum(1 for i in items if i["bucket"] == b) for b in BUCKETS}
    return {"mode": mode, "db": db_path, "total": len(items), "buckets": counts,
            "queued": queued, "backup": backup, "stats": stats,
            "report": report, "queue": queue}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Migration & QC 4 giỏ cho CSDL QBank (mặc định dry-run).")
    ap.add_argument("--db", help="đường dẫn CSDL (mặc định <qbank>/data/qbank.db hoặc QBANK_DB)")
    ap.add_argument("--out-dir", default=os.path.join(BASE, "data", "migration"),
                    help="thư mục xuất migration_report.md + needs_review_queue.csv")
    ap.add_argument("--apply", action="store_true", help="ghi thật vào CSDL (tự backup trước)")
    ap.add_argument("--hard-delete", action="store_true", help="xoá hẳn câu DROP_NON_JLPT thay vì cách ly")
    ap.add_argument("--json", action="store_true", help="in JSON tóm tắt")
    args = ap.parse_args(argv)
    try:
        res = run(resolve_db_path(args.db), args.out_dir, apply=args.apply, hard_delete=args.hard_delete)
    except (FileNotFoundError, RuntimeError) as e:
        print(f"LỖI: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"[{res['mode']}] tổng {res['total']} câu · " +
              " · ".join(f"{k}={v}" for k, v in res["buckets"].items()))
        print(f"báo cáo: {res['report']}")
        print(f"hàng đợi: {res['queue']} ({res['queued']} dòng)")
        if res["backup"]:
            print(f"backup: {res['backup']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
