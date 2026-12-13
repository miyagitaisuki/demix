"""Nhập câu hỏi từ .docx/.csv/.xlsx + mẫu nhập (tách từ app.py — R3a bước 5, module lá).

Gọi CSDL qua `import db` + `db.q(...)`, kiểm tra qua `import validation` + `validation.*(...)`,
dạng bài qua `import tasks` + `tasks.*(...)` — không from-import hàm bị patch.
Hàm ghi DB (insert_q/update_question/code_of) vẫn ở app -> gọi qua `_app()` tại call time
để không tạo chu trình import top-level. State đọc qua `runtime.*` tại call time.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
import sys
from contextlib import closing

from docx import Document

import db
import runtime
import tasks
import validation
from config import *

OPT_RE = re.compile(r"^([A-Ha-h])[\.\)]\s*(.*)$")  # R3a: regex phương án A–D (chuyển từ app.py)


def _app():
    """Truy cập app tại call time (tránh circular import top-level)."""
    import sys
    mod = sys.modules.get("app") or sys.modules.get("qbank.app")
    if mod is None:
        import app as mod  # noqa: E402
    return mod

IMPORT_COLUMNS = {
    "ma": ["mã chương", "ma chuong", "mã", "ma"],
    "noi_dung": ["nội dung", "noi dung"],
    "dap_an": ["đáp án", "dap an"],
    "loai": ["loại", "loai"],
    "muc": ["mức", "muc", "mức tn", "muc tn"],
    "doan_van": ["đoạn văn", "doan van"],
    "loi_giai": ["lời giải", "loi giai"],
    "transcript": ["transcript", "kịch bản", "kich ban", "script", "lời thoại", "loi thoai"],
    "dich": ["dịch", "dich", "bản dịch", "ban dich", "translation"],
    "clo": ["clo", "chuẩn đầu ra", "chuan dau ra"],
    "tags": ["thẻ", "the", "tags"],
    "so_tu": ["số từ", "so tu", "số từ tối đa", "so tu toi da", "giới hạn từ", "gioi han tu"],
    "status": ["trạng thái", "trang thai", "status"],
    "ma_cau": ["mã câu", "ma cau"],
    "dang_bai": ["dạng bài", "dang bai", "task"],
    "jlpt": ["jlpt", "jlpt level", "trình độ jlpt", "trinh do jlpt", "cấp độ jlpt", "cap do jlpt"],
    "section": ["phần thi", "phan thi", "section", "kỹ năng thi", "ky nang thi"],
}

IMPORT_REQUIRED = ("ma", "noi_dung", "dap_an", "muc")  # R2: đã bỏ cột Loại, mọi câu là trắc nghiệm A–D

def _norm_header(s):
    return re.sub(r"\s+", " ", s.strip().lower())

def map_import_header(cells):
    """Tìm vị trí cột theo tên tiêu đề (không phụ thuộc thứ tự). Trả về {khóa: chỉ số cột} hoặc None."""
    m = {}
    for idx, c in enumerate(cells):
        n = _norm_header(c)
        for key, names in IMPORT_COLUMNS.items():
            if n in names and key not in m:
                m[key] = idx
    missing = [k for k in IMPORT_REQUIRED if k not in m]
    return (m, missing)

def _xlsx_text(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else ("%g" % v)
    return str(v)

def read_xlsx(raw: bytes):
    """Sheet đầu tiên của file .xlsx thành danh sách dòng (chuỗi). Ô trống thành chuỗi rỗng."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    except Exception:
        raise ValueError("Không đọc được file .xlsx (hãy lưu lại từ Excel rồi thử lại)")
    ws = wb.worksheets[0]
    rows = []
    for row in ws.iter_rows(values_only=True):
        cells = [_xlsx_text(v) for v in row]
        while cells and cells[-1] == "":
            cells.pop()
        rows.append(cells)
    wb.close()
    return rows

def read_table_text(raw: bytes):
    """CSV, dữ liệu dán từ Excel (TSV) hoặc .xlsx. Tự nhận dấu phân cách và bảng mã (UTF-8, UTF-16, Windows-1258)."""
    if raw[:2] == b"PK":  # .xlsx là file zip
        return read_xlsx(raw)
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = raw.decode("utf-16")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1258", errors="replace")
    first = next((ln for ln in text.splitlines() if ln.strip()), "")
    if "\t" in first:
        delim = "\t"
    elif first.count(";") > first.count(","):
        delim = ";"
    else:
        delim = ","
    return [r for r in csv.reader(io.StringIO(text), delimiter=delim)]

def _cell_import_text(c):
    """Lấy nội dung ô trong bảng Word; nếu ô có chữ gạch chân (Ctrl+U) thì tự bọc trong <u>...</u>."""
    raw = c.text
    if "<u>" in raw or "<U>" in raw or "<u " in raw or "<U " in raw:
        return raw
    has_u = any(r.underline for p in c.paragraphs for r in p.runs if r.text and r.text.strip())
    if not has_u:
        return raw
    lines = []
    for p in c.paragraphs:
        parts = []
        for r in p.runs:
            txt = r.text
            if not txt:
                continue
            if r.underline and txt.strip():
                l_sp = len(txt) - len(txt.lstrip())
                r_sp = len(txt) - len(txt.rstrip())
                core = txt.strip()
                lead = txt[:l_sp] if l_sp else ""
                trail = txt[len(txt) - r_sp:] if r_sp else ""
                parts.append(f"{lead}<u>{core}</u>{trail}")
            else:
                parts.append(txt)
        lines.append("".join(parts))
    return "\n".join(lines)

def parse_import(data: bytes, textbook_id, dry_run=False):
    """Nhập câu hỏi từ bảng Word (xem /api/import-template để có mẫu)."""
    try:
        doc = Document(io.BytesIO(data))
    except Exception:
        raise ValueError("File không phải .docx hợp lệ (hãy lưu lại bằng Word dưới định dạng .docx)")
    tables = [[[_cell_import_text(c) for c in row.cells] for row in t.rows] for t in doc.tables]
    return parse_rows(tables, textbook_id, dry_run, docx=True)

CHAPTER_CODE_HEADERS = ("mã", "ma", "mã chương", "ma chuong", "code")

CHAPTER_TITLE_HEADERS = ("tên", "ten", "tên chương", "ten chuong", "tiêu đề", "tieu de", "title")

def plan_chapters(rows, textbook_id):
    """Đọc danh sách chương từ bảng: cột Mã và Tên chương, dòng đầu là tiêu đề nếu có.
    Trả về từng dòng kèm trạng thái: thêm / bỏ qua (mã đã có) / lỗi (thiếu hoặc trùng mã trong file)."""
    rows = [list(r) for r in rows]
    if not any(str(c).strip() for r in rows for c in r):
        raise ValueError("File không có dữ liệu")
    code_col, title_col, header = 0, 1, False
    head = [str(c).strip().lower() for c in rows[0]] if rows else []
    if head and head[0] in CHAPTER_CODE_HEADERS:
        header = True
        for i, h in enumerate(head):
            if h in CHAPTER_TITLE_HEADERS:
                title_col = i
    existing = {r["code"] for r in db.q("SELECT code FROM chapters WHERE textbook_id=?", (textbook_id,), True)}
    seen, out = set(), []
    for n, cells in enumerate(rows, start=1):
        if header and n == 1:
            continue
        cells = [str(c).strip() for c in cells]
        if not any(cells):
            continue
        code = cells[code_col] if len(cells) > code_col else ""
        title = cells[title_col] if len(cells) > title_col else ""
        if not code:
            status, note = "lỗi", "thiếu mã chương"
        elif code in seen:
            status, note = "lỗi", "mã trùng trong file"
        elif code in existing:
            status, note = "bỏ qua", "chương đã có"
        else:
            status, note = "thêm", ""
        if code:
            seen.add(code)
        out.append({"line": n, "code": code, "title": title, "status": status, "note": note})
    return out

def import_chapters(rows, textbook_id, dry_run=False):
    """Nhập hàng loạt chương vào giáo trình đã chọn. dry_run: chỉ kiểm tra, không ghi."""
    plan = plan_chapters(rows, textbook_id)
    counts = {k: sum(1 for r in plan if r["status"] == k) for k in ("thêm", "bỏ qua", "lỗi")}
    if not dry_run and counts["thêm"]:
        with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
            conn.executemany("INSERT INTO chapters(textbook_id, code, title) VALUES(?, ?, ?)",
                             [(textbook_id, r["code"], r["title"]) for r in plan if r["status"] == "thêm"])
            conn.commit()
    return {"dry_run": dry_run, "counts": counts, "rows": plan}

STATUS_IMPORT = {**{v.lower(): k for k, v in STATUSES.items()}, **{k: k for k in STATUSES}}

def parse_rows(tables, textbook_id, dry_run=False, docx=True):
    """tables: danh sách bảng, mỗi bảng là danh sách dòng (chuỗi). Dòng đầu là tiêu đề cột.
    Nhận từ bảng Word, CSV hoặc dữ liệu dán (docx=False: không có khái niệm bảng).
    Dòng đầu là tiêu đề cột; cột nhận diện theo tên nên thứ tự cột tùy ý.
    Bắt buộc: Mã chương, Nội dung, Đáp án, Loại, Mức. Tùy chọn: Đoạn văn, Lời giải.
    Mã chương phải đã có trong giáo trình được chọn; không tự tạo chương mới."""
    chapter_by_code = {r["code"]: r["id"] for r in db.q(
        "SELECT id, code FROM chapters WHERE textbook_id=?", (textbook_id,), True)}
    added, updated, errors, skipped, warnings = 0, 0, [], [], []
    rows_out = []  # xem trước: trạng thái từng dòng
    index = validation.dup_index()
    where = (lambda t, r: f"Bảng {t}, dòng {r}") if docx else (lambda t, r: f"Dòng {r}")
    for t_idx, table in enumerate(tables, 1):
        if not table:
            continue
        cols, missing = map_import_header(table[0])
        if missing:
            names = {"ma": "Mã chương", "noi_dung": "Nội dung", "dap_an": "Đáp án", "muc": "Mức"}
            errors.append(f"{'Bảng ' + str(t_idx) if docx else 'Dữ liệu'}: thiếu cột {', '.join(names[k] for k in missing)} (dòng tiêu đề)")
            continue
        # R2: mọi câu đều trắc nghiệm A–D. File không có cột Loại phải chỉ rõ trục mới,
        # tránh đoán mò; file cũ còn cột Loại mà chứa DS/DT/TL thì báo lỗi chứ không tự đổi.
        if "loai" not in cols and "jlpt" not in cols and "section" not in cols:
            errors.append(f"{'Bảng ' + str(t_idx) if docx else 'Dữ liệu'}: thiếu cột Loại (mẫu cũ) "
                          f"hoặc cột JLPT/Phần thi (mẫu mới 100% trắc nghiệm A–D)")
            continue
        for r_idx, row in enumerate(table[1:], 2):
            cells = [c.strip() for c in row]
            get = lambda k: cells[cols[k]] if k in cols and cols[k] < len(cells) else ""
            if not any(cells):
                continue
            try:
                code = get("ma")
                content = get("noi_dung")
                lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
                solution = get("loi_giai")
                for i, ln in enumerate(lines):
                    if ln.lower().startswith("lời giải:"):
                        solution = "\n".join(lines[i:]).split(":", 1)[1].strip()
                        lines = lines[:i]
                        break
                legacy_type = (get("loai") or "").strip().upper()
                legacy_type = {"ĐS": "DS", "ĐT": "DT"}.get(legacy_type, legacy_type)
                if legacy_type not in ("", "TN"):
                    raise ValueError(f"cột Loại = {legacy_type} không còn được hỗ trợ: mọi câu phải là trắc nghiệm "
                                     f"A–D. Chuyển câu này sang mẫu mới (không tự đổi loại giúp)")
                qtype = "TN"
                stem, options = [], []
                if qtype in ("TN", "DS"):
                    for ln in lines:
                        m = OPT_RE.match(ln)
                        if m:
                            options.append(m.group(2))
                        elif not options:
                            stem.append(ln)
                        else:
                            options[-1] += " " + ln
                else:
                    stem = lines
                if code not in chapter_by_code:
                    raise ValueError(f"mã chương '{code}' không có trong giáo trình đã chọn")
                muc = get("muc").strip()
                if not muc.isdigit() or not 1 <= int(muc) <= 5:
                    raise ValueError(f"mức '{muc}' phải là số từ 1 đến 5")
                payload = validation.clean_question({
                    "chapter_id": chapter_by_code[code],
                    "bloom": int(muc),
                    "qtype": qtype,
                    "content": "\n".join(stem),  # giữ xuống dòng: câu dẫn nhập và câu hỏi, lời đáp đối thoại
                    "options": options,
                    "answer": get("dap_an"),
                    "solution": solution,
                    "transcript": get("transcript"),
                    "translation": get("dich"),
                    "passage": get("doan_van"),
                    "clo": get("clo"),
                    "tags": get("tags"),
                    "word_limit": get("so_tu"),  # điền từ: số từ tối đa, để trống = không giới hạn
                    "task": get("dang_bai"),  # mã hoặc tên dạng bài; để trống = tự nhận dạng
                    "jlpt_level": get("jlpt"),  # R2: N5..N1, để trống nếu chưa phân loại
                    "section": get("section"),  # R2: moji/goi/dokkai/choukai...
                    "status": STATUS_IMPORT.get(get("status").strip().lower(), ""),
                })
                qcode = get("ma_cau")
                hit = db.q("""SELECT qs.id, ch.textbook_id FROM questions qs JOIN chapters ch ON ch.id = qs.chapter_id
                           WHERE qs.code = ?""", (qcode,), True) if qcode else []
                upd = hit[0] if hit else None
                if upd and upd["textbook_id"] != textbook_id:
                    raise ValueError(f"câu {qcode} thuộc giáo trình khác, không cập nhật từ file này")
                if upd and not get("dang_bai"):  # cột Dạng bài trống khi cập nhật: giữ dạng bài đang có
                    old_task = db.q("SELECT task FROM questions WHERE id=?", (upd["id"],), True)[0]["task"]
                    payload["task"] = old_task or payload["task"]
                same, other, key = validation.check_duplicate(index, payload)
                if upd:  # câu đang sửa không tính là trùng với chính nó
                    same = [h for h in same if h[0] != upd["id"]]
                    other = [h for h in other if h[0] != upd["id"]]
                label = where(t_idx, r_idx)
                if payload["passage"] and not dry_run and not db.q(
                        "SELECT 1 FROM passages WHERE chapter_id=? AND content=?",
                        (payload["chapter_id"], payload["passage"]), True):  # đúng từng chữ thì dùng chung, không cảnh báo
                    sim = validation.similar_passage(payload["chapter_id"], payload["passage"])
                    if sim:
                        warnings.append(f"{label}: đoạn văn gần giống đoạn {sim[0]} ({round(sim[1] * 100)}%); kiểm tra lại")
                preview = {"where": label, "code": code, "qtype": qtype, "content": " ".join(stem)[:80]}  # xem trước: một dòng
                if same:
                    ref = same[0][0]
                    ref_txt = f"câu {_app().code_of(ref)}" if isinstance(ref, int) else ref.lower()  # ref là nhãn dòng khi xem trước
                    skipped.append(f"{label}: trùng {ref_txt} trong cùng chương")
                    rows_out.append(dict(preview, status="skip", note=f"trùng {ref_txt}"))
                    continue
                if upd:  # mã câu đã có trong CSDL: cập nhật đúng câu đó, không thêm bản mới
                    if not dry_run:
                        _app().update_question(upd["id"], payload, get("status"))
                    index.setdefault(key, []).append((upd["id"] if not dry_run else label, payload["chapter_id"], payload["content"]))
                    updated += 1
                    rows_out.append(dict(preview, status="update", note=f"cập nhật {qcode}"))
                    continue
                if qcode:  # mã không có trong CSDL: thêm như câu mới, báo để người dùng biết
                    warnings.append(f"{label}: mã câu {qcode} không có trong CSDL, thêm như câu mới")
                if dry_run:  # chưa ghi; dùng nhãn dòng để so trùng với các dòng sau trong cùng file
                    new_id = f"{label}"
                else:
                    new_id = _app().insert_q(payload)
                index.setdefault(key, []).append((new_id, payload["chapter_id"], payload["content"]))
                added += 1
                note = ""
                if other:
                    note = f"trùng nội dung với câu {_app().code_of(other[0][0])} ở chương khác"
                    warnings.append(f"{label}: {note}")
                rows_out.append(dict(preview, status="warn" if other else "ok", note=note))
            except Exception as e:
                errors.append(f"{where(t_idx, r_idx)}: {e}")
                rows_out.append({"where": where(t_idx, r_idx), "code": "", "qtype": "",
                                 "content": "", "status": "error", "note": str(e)})
    return {"added": added, "updated": updated, "skipped": skipped, "warnings": warnings, "errors": errors,
            "dry_run": dry_run, "rows": rows_out}


__all__ = ['CHAPTER_CODE_HEADERS', 'CHAPTER_TITLE_HEADERS', 'IMPORT_COLUMNS', 'IMPORT_REQUIRED', 'OPT_RE', 'STATUS_IMPORT', '_app', '_cell_import_text', '_norm_header', '_xlsx_text', 'import_chapters', 'map_import_header', 'parse_import', 'parse_rows', 'plan_chapters', 'read_table_text', 'read_xlsx']  # R3a: chỉ tên do module định nghĩa (không re-export import)
