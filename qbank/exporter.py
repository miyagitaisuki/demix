"""Xuất .docx/.csv, mẫu nhập, hàng xuất (tách từ app.py — R3a bước 6).

Gọi CSDL qua `import db` + `db.q(...)`, kiểm tra qua `validation.*`, dạng bài qua `tasks.*`,
mẫu nhập qua `importer.*` — không from-import hàm bị patch. State qua `runtime.*` tại call time.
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
from datetime import datetime

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

import db
import importer
import runtime
import tasks
import validation

def _app():
    """Truy cập app tại call time (tránh circular import top-level)."""
    import sys
    mod = sys.modules.get("app") or sys.modules.get("qbank.app")
    if mod is None:
        import app as mod  # noqa: E402
    return mod

from config import *

RUBY_RE = re.compile(r"\{([^{}|]+)\|([^{}]+)\}")  # cú pháp furigana: {試験|しけん}


TAG_OR_RUBY_RE = re.compile(
    r"\{([^{}|]+)\|([^{}]+)\}"                        # 1: base, 2: kana
    r"|(</?([a-zA-Z]+)\b[^>]*>)"                      # 3: full tag, 4: tag name
)  # R3a: regex furigana/rich-text (chuyển từ app.py)  # noqa: F401,F403  hằng nghiệp vụ

def _set_text(p, text):
    if p.runs:
        p.runs[0].text = text
        for r in p.runs[1:]:
            r.text = ""
    else:
        p.add_run(text)

def _all_paragraphs(doc):
    yield from doc.paragraphs
    for t in doc.tables:
        for row in t.rows:
            for cell in row.cells:
                yield from cell.paragraphs

def parse_rich_segments(text):
    """Phân rã văn bản có chứa furigana {chữ|cách đọc} và các thẻ định dạng HTML (u, b, i, s).
    Hỗ trợ cả trường hợp gõ nhầm thẻ đóng (vd <u>...<u> lặp lại thẻ mở thay vì </u>)."""
    tokens = []
    pos = 0
    tag_u = False
    tag_b = False
    tag_i = False
    tag_s = False

    for m in TAG_OR_RUBY_RE.finditer(text):
        if m.start() > pos:
            seg = text[pos:m.start()]
            if seg:
                tokens.append(("text", seg, {"u": tag_u, "b": tag_b, "i": tag_i, "s": tag_s}))
        if m.group(1) is not None:
            base, kana = m.group(1), m.group(2)
            inner_u = bool(re.search(r"</?(?:u|ins)\b", base, re.I))
            inner_b = bool(re.search(r"</?(?:b|strong)\b", base, re.I))
            inner_i = bool(re.search(r"</?(?:i|em)\b", base, re.I))
            inner_s = bool(re.search(r"</?(?:s|del|strike)\b", base, re.I))
            clean_b = re.sub(r"</?[a-zA-Z][^>]*>", "", base)
            clean_k = re.sub(r"</?[a-zA-Z][^>]*>", "", kana)
            tokens.append(("ruby", (clean_b, clean_k), {
                "u": tag_u or inner_u,
                "b": tag_b or inner_b,
                "i": tag_i or inner_i,
                "s": tag_s or inner_s,
            }))
        elif m.group(3) is not None:
            raw_tag = m.group(3)
            tag_name = m.group(4).lower()
            is_close = raw_tag.startswith("</")
            if tag_name in ("u", "ins"):
                tag_u = False if is_close else not tag_u
            elif tag_name in ("b", "strong"):
                tag_b = False if is_close else not tag_b
            elif tag_name in ("i", "em"):
                tag_i = False if is_close else not tag_i
            elif tag_name in ("s", "del", "strike"):
                tag_s = False if is_close else not tag_s
            else:
                tokens.append(("text", raw_tag, {"u": tag_u, "b": tag_b, "i": tag_i, "s": tag_s}))
        pos = m.end()
    if pos < len(text):
        seg = text[pos:]
        if seg:
            tokens.append(("text", seg, {"u": tag_u, "b": tag_b, "i": tag_i, "s": tag_s}))
    return tokens

def _wrun(text, bold=False, italic=False, underline=False, strike=False):
    r = OxmlElement("w:r")
    if bold or italic or underline or strike:
        rpr = OxmlElement("w:rPr")
        if bold:
            rpr.append(OxmlElement("w:b"))
        if italic:
            rpr.append(OxmlElement("w:i"))
        if underline:
            u = OxmlElement("w:u")
            u.set(qn("w:val"), "single")
            rpr.append(u)
        if strike:
            rpr.append(OxmlElement("w:strike"))
        r.append(rpr)
    t = OxmlElement("w:t")
    t.set(qn("xml:space"), "preserve")
    t.text = text
    r.append(t)
    return r

def _add_ruby(p, base, kana, bold=False, italic=False, underline=False, strike=False):
    ruby = OxmlElement("w:ruby")
    rpr = OxmlElement("w:rubyPr")
    for tag, val in (("w:rubyAlign", "center"), ("w:hps", "10"), ("w:hpsRaise", "18"),
                     ("w:hpsBaseText", "22"), ("w:lid", "ja-JP")):
        e = OxmlElement(tag)
        e.set(qn("w:val"), val)
        rpr.append(e)
    ruby.append(rpr)
    rt = OxmlElement("w:rt")
    rt.append(_wrun(kana))
    ruby.append(rt)
    rb = OxmlElement("w:rubyBase")
    rb.append(_wrun(base, bold=bold, italic=italic, underline=underline, strike=strike))
    ruby.append(rb)
    holder = OxmlElement("w:r")  # Word đặt w:ruby bên trong một w:r
    if underline or bold or italic or strike:
        holder_rpr = OxmlElement("w:rPr")
        if bold:
            holder_rpr.append(OxmlElement("w:b"))
        if italic:
            holder_rpr.append(OxmlElement("w:i"))
        if underline:
            u = OxmlElement("w:u")
            u.set(qn("w:val"), "single")
            holder_rpr.append(u)
        if strike:
            holder_rpr.append(OxmlElement("w:strike"))
        holder.append(holder_rpr)
    holder.append(ruby)
    p._p.append(holder)

def _get_kakasi():
    """Bộ đổi chữ Hán sang kana (pykakasi), nạp lần đầu khi cần. Trả về None nếu chưa cài."""
    global _kakasi
    if _kakasi is None:
        try:
            import pykakasi
        except ImportError:
            return None
        _kakasi = pykakasi.kakasi()
    return _kakasi

def auto_ruby(text):
    """Thêm {chữ Hán|cách đọc} cho các cụm chữ Hán chưa có cú pháp furigana.
    Cách đọc lấy từ pykakasi nên có thể sai với từ đọc đặc biệt; người soạn nên kiểm tra
    và viết tay {chữ|cách đọc} để ghi đè. Phần đã có {…|…} được giữ nguyên."""
    kk = _get_kakasi()
    if kk is None:
        raise ValueError("Chưa cài pykakasi nên không tự thêm furigana được (pip install pykakasi)")
    out, pos = [], 0
    for m in RUBY_RE.finditer(text):
        out.append(_auto_plain(kk, text[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(_auto_plain(kk, text[pos:]))
    return "".join(out)

def _auto_plain(kk, seg):
    def repl(m):
        run = m.group(0)
        reading = "".join(i["hira"] for i in kk.convert(run))
        return "{%s|%s}" % (run, reading) if reading and reading != run else run
    return KANJI_RUN_RE.sub(repl, seg)

def add_rich(p, text, bold=False, mode="ruby"):
    """Thêm văn bản vào đoạn Word, đổi {chữ|cách đọc} thành furigana và áp dụng định dạng <u>, <b>, <i>, <s>.
    mode='ruby': chữ đọc phía trên (chuẩn Word); mode='paren': chữ(cách đọc) cùng dòng (dự phòng).
    Thêm '+auto' (vd 'ruby+auto') để tự thêm furigana cho chữ Hán chưa có cú pháp."""
    if not text:
        return
    auto = mode.endswith("+auto")
    mode = mode.split("+")[0]
    if auto:
        text = auto_ruby(text)

    for kind, val, fmt in parse_rich_segments(text):
        eff_b = bold or fmt.get("b", False)
        eff_i = fmt.get("i", False)
        eff_u = fmt.get("u", False)
        eff_s = fmt.get("s", False)

        if kind == "text":
            r = p.add_run(val)
            if eff_b:
                r.bold = True
            if eff_i:
                r.italic = True
            if eff_u:
                r.underline = True
            if eff_s:
                r.font.strike = True
        elif kind == "ruby":
            base, kana = val
            if mode == "paren":
                r1 = p.add_run(base)
                if eff_b:
                    r1.bold = True
                if eff_i:
                    r1.italic = True
                if eff_u:
                    r1.underline = True
                if eff_s:
                    r1.font.strike = True
                small = p.add_run(f"({kana})")
                small.font.size = Pt(8)
                if eff_b:
                    small.bold = True
                if eff_i:
                    small.italic = True
            else:
                _add_ruby(p, base, kana, bold=eff_b, italic=eff_i, underline=eff_u, strike=eff_s)

def _set_borders(tbl):
    """Kẻ khung đơn cho bảng (không cần kiểu 'Table Grid' có sẵn trong mẫu)."""
    tblPr = tbl._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        e = OxmlElement(f"w:{edge}")
        e.set(qn("w:val"), "single")
        e.set(qn("w:sz"), "4")
        e.set(qn("w:space"), "0")
        e.set(qn("w:color"), "000000")
        borders.append(e)
    tblPr.append(borders)

def emit_passage(doc, marker, text, mode="ruby"):
    """Đoạn văn dùng chung: khung một ô, in trước câu đầu tiên của nhóm."""
    spacer = marker.insert_paragraph_before("")
    tbl = doc.add_table(rows=1, cols=1)
    _set_borders(tbl)
    cell = tbl.cell(0, 0)
    for i, line in enumerate(text.splitlines() or [""]):
        para = cell.paragraphs[0] if i == 0 else cell.add_paragraph()
        add_rich(para, line, mode=mode)
    marker._p.addprevious(tbl._tbl)
    return spacer

def add_option(para, opt, media, mode="ruby"):
    """Ghi một phương án vào đoạn: chữ hoặc ảnh (khi phương án là [hình: tên])."""
    f = option_image(opt, media)
    if f and os.path.isfile(os.path.join(runtime.MEDIA_DIR, f)):
        para.add_run().add_picture(os.path.join(runtime.MEDIA_DIR, f), width=Cm(3.5))
    else:
        add_rich(para, opt, mode=mode)

def emit_options(doc, marker, options, mode="ruby", media=None):
    """Phương án TN xếp hai cột, đọc theo cột: A C / B D (đúng mẫu đề trường)."""
    half = (len(options) + 1) // 2
    tbl = doc.add_table(rows=half, cols=2)
    for i, opt in enumerate(options):
        row, col = (i, 0) if i < half else (i - half, 1)
        para = tbl.cell(row, col).paragraphs[0]
        para.add_run(f"{LETTERS[i]}. ")
        add_option(para, opt, media, mode)
    marker._p.addprevious(tbl._tbl)

def emit_heading_list(doc, marker, options, mode="ruby"):
    """Danh sách tiêu đề dùng chung cho một nhóm nối tiêu đề, in một lần trước câu đầu của nhóm."""
    head = marker.insert_paragraph_before("")
    head.add_run("Danh sách tiêu đề (chọn một tiêu đề cho mỗi đoạn):").bold = True
    for i, opt in enumerate(options):
        line = marker.insert_paragraph_before("")
        line.add_run(f"    {LETTERS[i]}. ")
        add_rich(line, opt, mode=mode)

def emit_question(doc, marker, n, it, mode="ruby"):
    """Nội dung câu: mỗi dòng trong nội dung xuống hàng. Nếu có từ hai dòng trở lên, dòng đầu là
    câu dẫn nhập và in đậm; các dòng sau (câu hỏi, lời đáp đối thoại) in thường."""
    p = marker.insert_paragraph_before("")
    p.add_run(f"Câu {n}. ").bold = True
    lines = [ln.strip() for ln in (it["content"] or "").splitlines() if ln.strip()] or [""]
    bold_lead = len(lines) > 1 and not SPEAKER_LINE.match(lines[0])
    for i, ln in enumerate(lines):
        if i:
            p.add_run().add_break()
        add_rich(p, ln, bold=(bold_lead and i == 0), mode=mode)
    if it.get("points") is not None:
        p.add_run(f" ({fmt_points(it['points'])} điểm)").italic = True
    if is_match(it):
        marker.insert_paragraph_before("    Đáp án (chữ cái tiêu đề): ……")
    elif it["qtype"] == "TN":
        emit_options(doc, marker, it["options"], mode, it.get("media"))
    elif it["qtype"] == "DS":
        for k, opt in enumerate(it["options"]):
            line = marker.insert_paragraph_before("")
            line.add_run(f"    {'abcdefgh'[k]}) ")
            add_option(line, opt, it.get("media"), mode)
    elif it["qtype"] == "DT":
        limit = f" (không quá {it['word_limit']} từ)" if it.get("word_limit") else ""
        if is_label(it):
            marker.insert_paragraph_before(f"    {LABEL_HINT}")
        marker.insert_paragraph_before(f"    Đáp án{limit}: ……………………………")
    emit_media(doc, marker, it.get("media"))

def emit_media(doc, marker, media):
    """Hình ảnh nhúng vào đề; âm thanh ghi tên file (file nằm trong thư mục Am_thanh)."""
    for m in media or []:
        if m["kind"] == "image" and os.path.isfile(os.path.join(runtime.MEDIA_DIR, m["file"])):
            pic = doc.add_paragraph()  # đoạn mới có đủ đối tượng cha để chèn hình, rồi chuyển lên trước dấu đánh dấu
            marker._p.addprevious(pic._p)
            pic.add_run().add_picture(os.path.join(runtime.MEDIA_DIR, m["file"]), width=Cm(7))
        elif m["kind"] == "audio":
            marker.insert_paragraph_before(f"    🔊 Nghe: {m['name']}")

def meta_values(meta, code, n_questions):
    mon = meta.get("ten_hp") or meta.get("mon", "")
    return {
        "{{MON}}": mon, "{{TEN_HP}}": mon,
        "{{MA_HP}}": meta.get("ma_hp", ""), "{{SO_TC}}": str(meta.get("so_tc", "")),
        "{{KHOA_HOC}}": meta.get("khoa_hoc", ""), "{{NAM_HOC}}": meta.get("nam_hoc", ""),
        "{{HOC_KY}}": meta.get("hoc_ky", ""), "{{TEN_DE}}": meta.get("ten_de", ""),
        "{{THOI_GIAN}}": str(meta.get("thoi_gian", "")), "{{MA_DE}}": code,
        "{{SO_CAU}}": str(n_questions), "{{SO_TRANG}}": str(meta.get("so_trang", "")),
    }

def _every_paragraph(doc):
    """Mọi đoạn trong tài liệu, kể cả trong bảng lồng nhau và khung."""
    from docx.text.paragraph import Paragraph
    for p_el in doc.element.body.iter(qn("w:p")):
        yield Paragraph(p_el, None)

def fill_placeholders(doc, values):
    for p in _every_paragraph(doc):
        if "{{" in p.text:
            txt = p.text
            for k, v in values.items():
                txt = txt.replace(k, v)
            _set_text(p, txt)

def render_docx(template_path, meta, exam, code, answer_key, mode="ruby"):
    doc = Document(template_path)
    flat = _app().flatten(exam)
    fill_placeholders(doc, meta_values(meta, code, len(flat)))
    marker = next((p for p in _every_paragraph(doc) if "{{CAU_HOI}}" in p.text), None)
    if marker is None:
        marker = doc.add_paragraph()
    last_title, last_passage, last_match = None, None, None
    for n, title, it in flat:
        if title and title != last_title:  # tiêu đề phần: "I. ...", in một lần trước câu đầu của phần
            head = marker.insert_paragraph_before(title)
            head.runs[0].bold = True
            last_title = title
        if it.get("passage") and it["passage"] != last_passage:
            emit_passage(doc, marker, it["passage"], mode)
            emit_media(doc, marker, it.get("passage_media"))
        last_passage = it.get("passage") or None
        if is_match(it):
            key = (it.get("passage_id"), tuple(it["options"]))
            if key != last_match:
                emit_heading_list(doc, marker, it["options"], mode)
                last_match = key
        else:
            last_match = None
        emit_question(doc, marker, n, it, mode)
    _set_text(marker, "")

    if answer_key:
        doc.add_paragraph("")
        doc.add_paragraph(f"ĐÁP ÁN MÃ {code}").runs[0].bold = True
        doc.add_paragraph("   ".join(f"{n}-{answer_text(it)}" for n, _, it in flat))
        for line in rubric_lines(flat):
            doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()

def clo_lines(flat):
    """Đáp án theo CĐR: các câu gom theo CLO, số câu trắc nghiệm và tự luận, điểm của mỗi CLO."""
    by = {}
    for n, _, it in flat:
        by.setdefault(it.get("clo") or "", []).append((n, it))
    lines = ["ĐÁP ÁN THEO CHUẨN ĐẦU RA"]
    for clo in sorted(by):
        items = by[clo]
        tn = sum(1 for _, it in items if it["qtype"] != "TL")
        tl = sum(1 for _, it in items if it["qtype"] == "TL")
        pts = sum(it["points"] for _, it in items if it.get("points") is not None)
        extra = f", {fmt_points(pts)} điểm" if pts else ""
        lines.append(f"{clo}: câu {', '.join(str(n) for n, _ in items)} ({tn} trắc nghiệm, {tl} tự luận{extra})")
    return lines

def rubric_table(doc, marker, n, it):
    """Bảng tiêu chí × mức 0-4 cho một câu tự luận (theo mẫu 'đánh giá theo CĐR')."""
    crits = it.get("rubric") or []
    lines_before = f"Câu {n} (tự luận): hướng dẫn chấm theo tiêu chí"
    marker.insert_paragraph_before(lines_before)
    t = doc.add_table(rows=1 + len(crits), cols=7)
    _set_borders(t)
    head = ["Tiêu chí", "Điểm", "Mức 0 (<40%)", "Mức 1 (40–54%)", "Mức 2 (55–69%)", "Mức 3 (70–84%)", "Mức 4 (85–100%)"]
    for c, h in zip(t.rows[0].cells, head):
        c.text = h
    for r, crit in enumerate(crits, 1):
        cells = t.rows[r].cells
        cells[0].text = crit.get("text", "")
        cells[1].text = fmt_points(crit["points"]) if crit.get("points") is not None else ""
        levels = crit.get("levels") or [""] * 5
        for j in range(5):
            cells[2 + j].text = levels[j] if j < len(levels) else ""
    from docx.shared import Cm  # vừa khổ giấy: tiêu chí rộng, điểm hẹp, năm mức đều nhau
    t.autofit = False
    widths = [Cm(3.1), Cm(1.5)] + [Cm(2.38)] * 5
    for col, w in zip(t.columns, widths):  # lưới cột (tblGrid) để Word và LibreOffice cùng áp dụng
        col.width = w
    for row in t.rows:
        for c, w in zip(row.cells, widths):
            c.width = w
    marker._p.addprevious(t._tbl)

def render_key_doc(template_path, meta, code, exam, clo_mode=False):
    """Đáp án theo mẫu trường: bảng lưới 10 câu mỗi dòng, dòng 'Câu' và dòng 'Đáp án'."""
    doc = Document(template_path)
    flat = _app().flatten(exam)
    fill_placeholders(doc, meta_values(meta, code, len(flat)))
    ans = [(n, answer_text(it)) for n, _, it in flat]
    # lưới đáp án: 10 câu mỗi dòng cho mọi số câu (50, 90...), dòng sau tự xuống; không cố định theo đề
    per_row = KEY_PER_ROW
    groups = [ans[i:i + per_row] for i in range(0, len(ans), per_row)]
    marker = next((p for p in _every_paragraph(doc) if "{{BANG_DAP_AN}}" in p.text), None)
    if marker is None:
        marker = doc.add_paragraph()
    tbl = doc.add_table(rows=2 * len(groups), cols=per_row + 1)
    _set_borders(tbl)
    from docx.shared import Cm  # cột tiêu đề rộng để không ngắt chữ "Câu", "Đáp án"; các cột đáp án đều nhau
    tbl.autofit = False
    for row in tbl.rows:
        for i, c in enumerate(row.cells):
            c.width = Cm(1.8) if i == 0 else Cm((16.5 - 1.8) / per_row)
    for gi, g in enumerate(groups):
        r1, r2 = tbl.rows[2 * gi], tbl.rows[2 * gi + 1]
        r1.cells[0].text, r2.cells[0].text = "Câu", "Đáp án"
        for j, (n, a) in enumerate(g):
            r1.cells[j + 1].text, r2.cells[j + 1].text = str(n), a
    marker._p.addprevious(tbl._tbl)
    if clo_mode:
        for line in clo_lines(flat):
            marker.insert_paragraph_before(line)
    for n, _, it in flat:
        if it["qtype"] == "TL" and it.get("rubric"):
            rubric_table(doc, marker, n, it)
    for line in rubric_lines(flat):
        marker.insert_paragraph_before(line)
    _set_text(marker, "")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()

def question_lines(i, it):
    """Các dòng hiển thị của một câu theo loại."""
    lines = [f"Câu {i}. {it['content']}"]
    if it["qtype"] == "TN":
        lines += [f"    {LETTERS[k]}. {opt}" for k, opt in enumerate(it["options"])]
    elif it["qtype"] == "DS":
        lines += [f"    {'abcdefgh'[k]}) {opt}" for k, opt in enumerate(it["options"])]
    elif it["qtype"] == "DT":
        lines.append("    Đáp án: ……………………………")
    return lines

def answer_text(it):
    """Đáp án ngắn gọn để in trong bảng đáp án."""
    if it["qtype"] == "TN":
        return it["answer"]
    if it["qtype"] == "DS":
        return "".join("Đ" if c == "D" else "S" for c in it["answer"])
    if it["qtype"] == "DT":
        return it["answer"].replace("|", " / ")
    return "TL"

def fmt_points(x):
    return ("%g" % x).replace(".", ",")

def rubric_lines(flat):
    """Hướng dẫn chấm tự luận và tổng điểm, in dưới bảng đáp án."""
    lines = [f"Câu {n}: {it['answer']}" + (f" ({fmt_points(it['points'])} điểm)" if it.get("points") is not None else "")
             for n, _, it in flat if it["qtype"] == "TL" and it["answer"]]
    pts = [it["points"] for _, _, it in flat if it.get("points") is not None]
    if pts:
        lines.append(f"Tổng điểm: {fmt_points(sum(pts))}")
    if lines:
        lines.insert(0, "HƯỚNG DẪN CHẤM TỰ LUẬN")
    return lines

def render_key(code, exam):
    """Đáp án riêng khi chưa có mẫu đáp án: bảng Câu | Phần | Loại | Đáp án."""
    doc = Document()
    doc.add_paragraph(f"ĐÁP ÁN MÃ {code}").runs[0].bold = True
    table = doc.add_table(rows=1, cols=4)
    table.style = "Table Grid"
    for c, h in zip(table.rows[0].cells, ["Câu", "Phần", "Loại", "Đáp án"]):
        c.text = h
    for n, title, it in _app().flatten(exam):
        cells = table.add_row().cells
        for c, v in zip(cells, [str(n), title, it["qtype"], answer_text(it)]):
            c.text = v
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()

def _plain_header(doc, left_lines, right_lines):
    """Khối tiêu đề hai cột không kẻ khung, giống mẫu đề trường."""
    tbl = doc.add_table(rows=1, cols=2)
    for cell, lines in ((tbl.cell(0, 0), left_lines), (tbl.cell(0, 1), right_lines)):
        for i, (text, bold, center) in enumerate(lines):
            para = cell.paragraphs[0] if i == 0 else cell.add_paragraph()
            if center:
                para.alignment = 1
            para.add_run(text).bold = bold
    return tbl

def make_mc_template(path=None):
    """Mẫu đề trắc nghiệm dùng kèm Phiếu trả lời chấm máy: mã đề in to, ô họ tên/số báo danh,
    nhắc thí sinh tô đáp án vào phiếu; không in đáp án trong đề."""
    d = Document()
    _plain_header(d,
        [("TRƯỜNG ĐẠI HỌC QUY NHƠN", True, True), ("KHOA NGOẠI NGỮ", True, True), ("", False, False),
         ("MÃ ĐỀ: {{MA_DE}}", True, True)],
        [("ĐỀ THI TRẮC NGHIỆM KẾT THÚC HỌC PHẦN", True, True),
         ("HỌC KỲ {{HOC_KY}} NĂM HỌC {{NAM_HOC}}", True, True),
         ("Học phần: {{TEN_HP}}", False, False),
         ("Mã HP {{MA_HP}}          Số tín chỉ: {{SO_TC}}", False, False),
         ("Thời gian làm bài: {{THOI_GIAN}} phút (Không kể thời gian phát đề)", False, False),
         ("Đề có {{SO_CAU}} câu, {{SO_TRANG}} trang", False, False)])
    d.add_paragraph("Họ và tên: ...................................................   Số báo danh: ....................")
    note = d.add_paragraph()
    note.add_run("Thí sinh làm bài trên PHIẾU TRẢ LỜI TRẮC NGHIỆM: ghi và tô số báo danh, mã đề; "
                 "với mỗi câu tô kín một ô ứng với phương án đúng. Không làm bài trên đề thi.").italic = True
    d.add_paragraph("{{CAU_HOI}}")
    d.add_paragraph("--------------- HẾT ---------------").alignment = 1
    d.save(path or os.path.join(runtime.TPL_DIR, MC_TEMPLATE))

def make_official_templates():
    """Mẫu đề và mẫu đáp án theo định dạng trường. Khoa, tên trường và cấu trúc cố định;
    học phần, mã HP, số tín chỉ, khóa, năm học, học kỳ, thời gian và mã đề được điền khi xuất."""
    d = Document()
    _plain_header(d,
        [("TRƯỜNG ĐẠI HỌC QUY NHƠN", True, True), ("KHOA NGOẠI NGỮ", True, True), ("", False, False),
         ("ĐỀ SỐ: {{MA_DE}}", True, False)],
        [("ĐỀ THI KẾT THÚC HỌC PHẦN", True, True),
         ("ĐÀO TẠO TRÌNH ĐỘ ĐẠI HỌC HỆ CHÍNH QUY", True, True),
         ("HỌC KỲ {{HOC_KY}} NĂM HỌC {{NAM_HOC}}", True, True),
         ("Học phần: {{TEN_HP}}", False, False),
         ("Mã HP {{MA_HP}}          Số tín chỉ: {{SO_TC}}", False, False),
         ("Khóa {{KHOA_HOC}}", False, False),
         ("Thời gian làm bài: {{THOI_GIAN}} phút (Không kể thời gian phát đề)", False, False),
         ("(Sinh viên không sử dụng tài liệu tham khảo để làm bài)", False, False)])
    d.add_paragraph("{{CAU_HOI}}")
    d.save(os.path.join(runtime.TPL_DIR, "de_thi_chuan.docx"))

    d = Document()
    _plain_header(d,
        [("TRƯỜNG ĐẠI HỌC QUY NHƠN", True, True), ("KHOA NGOẠI NGỮ", True, True), ("", False, False),
         ("Đáp án đề số: {{MA_DE}}", False, False)],
        [("ĐÁP ÁN ĐỀ THI KẾT THÚC HỌC PHẦN", True, True),
         ("ĐÀO TẠO TRÌNH ĐỘ ĐẠI HỌC HỆ CHÍNH QUY", True, True),
         ("HỌC KỲ {{HOC_KY}} NĂM HỌC {{NAM_HOC}}", True, True),
         ("Học phần: {{TEN_HP}}", False, False),
         ("Mã HP {{MA_HP}}          Số tín chỉ: {{SO_TC}}", False, False),
         ("Khóa {{KHOA_HOC}}", False, False),
         ("Thời gian làm bài: {{THOI_GIAN}} phút (Không kể thời gian phát đề)", False, False)])
    d.add_paragraph("{{BANG_DAP_AN}}")
    d.add_paragraph("Ghi chú: - Giảng viên ghi mã đề và điền đáp án A, B, C, D vào ô tương ứng.")
    d.save(os.path.join(runtime.TPL_DIR, "dap_an_chuan.docx"))

IMPORT_HEADERS = ["Mã chương", "Nội dung", "Đáp án", "Mức", "Đoạn văn", "Lời giải", "Transcript", "Dịch", "CLO", "Thẻ", "Số từ", "Dạng bài", "JLPT", "Phần thi"]

IMPORT_EXAMPLES = [
    ("B01", "「図書館」の読み方はどれですか。\nA. としょうかん\nB. としょかん\nC. とうしょかん\nD. としょかんいん", "B", "1", "", "", "", "", "CLO1", "", "", "kanji-doc", "N5", "moji_goi"),
    ("B01", "「学校」を漢字で書くと？\nA. 学校\nB. 学交\nC. 覚校\nD. 学光", "A", "1", "", "", "", "", "CLO1", "", "", "kanji-viet", "N5", "moji_goi"),
    ("B01", "この{手紙|てがみ}を【おくって】ください。\nA. 届って\nB. 返って\nC. 待って\nD. 送って", "D", "2", "", "", "", "", "CLO1", "", "", "kanji-viet", "N4", "moji_goi"),
    ("B01", "{図書館|としょかん}は\u3000{朝|あさ}\u30009{時|じ}___\u3000{夕方|ゆうがた}\u30005{時|じ}までです。\nA. から\nB. まで\nC. より\nD. ほど", "A", "2", "", "", "", "", "CLO1", "", "", "tv-ngucanh", "N5", "moji_goi"),
    ("B01", "「インターンシップを通して」と同じ意味はどれですか。\nA. 間に\nB. おかげで\nC. ために\nD. かわりに", "B", "2", "私は先月、インターンシップに参加しました。", "", "", "", "CLO1", "", "", "tv-dongnghia", "N3", "moji_goi"),
    ("B01", "「{先生|せんせい}」を正しく使っている文はどれですか。\nA. 先生が本を読む。\nB. 先生を本が読む。\nC. 先生に本を読み。\nD. 先生と本を読ま。", "A", "2", "", "", "", "", "CLO1", "", "", "tv-cachdung", "N4", "moji_goi"),
    ("B02", "彼が来ない___、会議は始まります。\nA. うちに\nB. うちは\nC. あいだ\nD. あいだに", "B", "2", "", "Cấu trúc 〜ないうちは: trong khi còn chưa…", "", "", "CLO2", "", "", "np-chon", "N3", "bunpou_dokkai"),
    ("B02", "___ ___ ★ ___。\nA. は\nB. 私\nC. 学生\nD. です", "B", "3", "", "Sắp xếp: 私は学生です。", "", "", "CLO2", "", "", "np-sapxep", "N5", "bunpou_dokkai"),
    ("B02", "文章の文法：次の文脈に合うものを選びなさい。\nA. したがって\nB. ところが\nC. そのうえ\nD. つまり", "D", "3", "彼は毎日日本語を勉強している。___、日本語が上手だ。", "", "", "", "CLO2", "", "", "np-doanvan", "N3", "bunpou_dokkai"),
    ("B02", "Thư viện được xây dựng năm 1990.\nA. 正しい\nB. 正しくない\nC. 書かれていない\nD. わからない", "A", "2", "Thư viện trường được xây dựng năm 1990 và mở rộng năm 2015.", "", "", "", "CLO2", "", "", "doc-noidung", "N4", "bunpou_dokkai"),
    ("B02", "Đoạn văn nói về điều gì?\nA. Lợi ích của thư viện\nB. Lịch sử xây dựng\nC. Cách mượn sách\nD. Giờ mở cửa", "A", "3", "Nhiều sinh viên chọn học ở thư viện vì yên tĩnh và có nhiều sách mới.", "", "", "", "CLO2", "", "", "doc-tieude", "N3", "bunpou_dokkai"),
    ("B02", "Thông báo tuyển dụng yêu cầu gì?\nA. Bằng cấp\nB. Kinh nghiệm 2 năm\nC. Tiếng Nhật N2\nD. Có xe riêng", "C", "2", "【スタッフ募集】日本語能力N2以上、週3日から勤務可。", "", "", "", "CLO2", "", "", "doc-thongtin", "N2", "bunpou_dokkai"),
    ("B03", "女{おんな}の人{ひと}は これから どこへ 行{い}きますか。\nA. 1かい\nB. 2かい\nC. 3かい\nD. 4かい", "B", "1", "", "くつうりば = quầy giày dép", "[3] デパートで 女{おんな}の人{ひと}と 店員{てんいん}が はなしています。\n[1] すみません、くつうりばは どこですか。\n[2] 2階{かい}に なりました。", "[3] Ở cửa hàng, người phụ nữ và nhân viên đang nói chuyện.\n[1] Xin lỗi, quầy giày ở đâu?\n[2] Đã chuyển xuống tầng 2.", "CLO1", "", "", "nghe-kadai", "N5", "choukai"),
    ("B03", "男の人が一番伝えたいことは何ですか。\nA. 早起きが大切\nB. 朝食を抜くべき\nC. 運動が大事\nD. 睡眠を十分に", "D", "2", "", "", "毎日忙しいですが、睡眠だけは十分にとるようにしています。", "Dù bận, tôi luôn cố ngủ đủ giấc.", "CLO1", "", "", "nghe-point", "N3", "choukai"),
    ("B03", "「すみません、少し待っていただけますか。」に対する返事はどれですか。\nA. はい、かしこまりました。\nB. いいえ、待ちます。\nC. はい、待たせました。\nD. いいえ、どういたしまして。", "A", "2", "", "", "すみません、少し待っていただけますか。", "Xin lỗi, anh/chị đợi một chút được không?", "CLO1", "", "", "nghe-hatsuwa", "N2", "choukai"),
]

def make_import_template():
    """File mẫu nhập câu hỏi: đúng tiêu đề cột và các ví dụ cho từng loại câu."""
    d = Document()
    d.add_paragraph("MẪU NHẬP CÂU HỎI (lưu thành .docx, mỗi bảng là một nhóm câu, dòng 1 là tiêu đề cột)")
    d.add_paragraph("Cột: Mã chương (bắt buộc, phải có trong giáo trình đã chọn) | Nội dung (bắt buộc) | "
                    "Đáp án (bắt buộc) | Loại: TN, DS, DT, TL | Mức: 1–5 | Đoạn văn (tùy chọn, các câu cùng đoạn ghi giống hệt) | "
                    "Lời giải (tùy chọn) | Transcript (tùy chọn, câu nghe: kịch bản/lời thoại, mỗi lượt nói một dòng, vai ghi [1] [2]) | "
                    "Dịch (tùy chọn, bản dịch tiếng Việt của transcript, cùng số dòng) | CLO (tùy chọn, một CLO cho mỗi câu, ví dụ CLO1) | "
                    "Thẻ (tùy chọn, nhiều thẻ cách nhau bằng dấu phẩy: tfng, noitieude, ghinhan) | "
                    "Số từ (tùy chọn, chỉ cho DT: số từ tối đa 1–20, để trống = không giới hạn) | "
                    "Dạng bài (tùy chọn, mã trong danh mục dạng bài, ví dụ kanji-doc, np-sapxep, doc-tieude, nghe-sokuji; "
                    "để trống = app tự nhận dạng). Thứ tự cột tùy ý. "
                    "Furigana viết dạng {試験|しけん}. "
                    "TN: mỗi phương án một dòng bắt đầu bằng A. B. C. D.; # đầu phương án = cố định vị trí. "
                    "DS: mỗi ý một dòng bắt đầu a) b) c); đáp án Đ S Đ S. DT: nhiều đáp án cách nhau bằng |. "
                    "TFNG (thẻ tfng): không ghi phương án; Đáp án A = Đúng, B = Sai, C = Không có thông tin. "
                    "Nối tiêu đề (thẻ noitieude): các câu cùng nhóm ghi cùng Đoạn văn và cùng danh sách tiêu đề A. B. C… "
                    "(tối đa 12); Đáp án là chữ cái tiêu đề. "
                    "Ghi nhãn sơ đồ (thẻ ghinhan, loại DT): Đáp án là tên cần ghi cho vị trí đánh số; "
                    "hình ảnh được thêm trong app sau khi nhập.")
    d.add_paragraph("Hướng dẫn cho AI khi soạn câu hỏi: mỗi câu là một dòng trong bảng; không ghi đáp án hay "
                    "lời giải vào cột Nội dung; giữ đúng tên tiêu đề cột như trên; Mã chương phải lấy từ danh sách "
                    "chương của giáo trình đích; Loại chỉ ghi TN, DS, DT hoặc TL; Mức chỉ ghi số 1 đến 5; "
                    "TN ít nhất 2 phương án và Đáp án là một chữ cái (A, B, C…); DS là các ý a) b) c) và Đáp án "
                    "gồm Đ/S đủ số ý; DT ghi Đáp án là từ cần điền, Số từ chỉ khi giới hạn số từ; TL để trống Đáp án; "
                    "Đoạn văn chỉ điền khi câu thuộc một đoạn, và các câu cùng đoạn phải ghi giống hệt nhau; "
                    "CLO: ghi một CLO cho mỗi câu, ví dụ CLO1; câu đối đáp hoặc tự luận viết hội thoại ghi CLO3; để trống nếu chưa rõ; "
                    "Thẻ: chỉ dùng tfng, noitieude, ghinhan khi đúng dạng câu, để trống với câu thường; "
                    "TFNG và nối tiêu đề chỉ dùng cho Loại TN; ghinhan chỉ dùng cho Loại DT. "
                    "Dạng bài: ghi mã dạng bài đúng với kỹ năng câu kiểm tra (xem danh mục trong app, mục Dạng bài); "
                    "các câu cùng một đoạn văn ghi cùng một dạng bài. "
                    "không thêm cột ngoài danh sách trên, không gộp ô, không để dòng trống giữa các câu.")
    d.add_paragraph("Mọi câu đều là TRẮC NGHIỆM 4 phương án A–D; cột Loại đã bỏ hẳn. "
                    "Phân loại theo trục mới: JLPT (N5–N1) → Phần thi (moji_goi / bunpou_dokkai / choukai) "
                    "→ Dạng bài (xem mẫu riêng cho từng phần).")
    t = d.add_table(rows=1, cols=len(IMPORT_HEADERS))
    t.style = "Table Grid"
    for c, h in zip(t.rows[0].cells, IMPORT_HEADERS):
        c.text = h
    examples = IMPORT_EXAMPLES
    for ex in examples:
        cells = t.add_row().cells
        for c, v in zip(cells, ex):
            c.text = v
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()

def make_part_import_template(part):
    """Mẫu Word nhập liệu theo **phần thi** (R2): chỉ gồm dạng bài của phần đó, 100% trắc nghiệm A–D.

    part: "moji_goi" | "bunpou_dokkai" | "choukai" (xem jlpt_axis.PARTS).
    """
    from jlpt_axis import PART_LABELS, TASKS_BY_PART
    if part not in TASKS_BY_PART:
        raise ValueError(f"phần thi không hợp lệ: {part!r}")
    d = Document()
    head = d.add_paragraph()
    run = head.add_run(f"MẪU NHẬP CÂU HỎI — {part} · {PART_LABELS[part]}")
    run.bold = True
    d.add_paragraph("Mọi câu đều TRẮC NGHIỆM 4 phương án A–D. Không còn cột Loại; "
                    "dạng bài chọn trong cột Dạng bài của phần này:")
    for code in TASKS_BY_PART[part]:
        d.add_paragraph(f"• {code}", style="List Bullet")
    t = d.add_table(rows=1, cols=len(IMPORT_HEADERS))
    t.style = "Table Grid"
    for c, h in zip(t.rows[0].cells, IMPORT_HEADERS):
        c.text = h
    examples = [ex for ex in IMPORT_EXAMPLES if ex[11] in TASKS_BY_PART[part]] or IMPORT_EXAMPLES[:2]
    for ex in examples:
        cells = t.add_row().cells
        for c, v in zip(cells, ex):
            c.text = v
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()

def make_import_template_csv():
    """File mẫu nhập câu hỏi dạng CSV (UTF-8 có BOM để Excel mở đúng tiếng Việt), cùng cột và ví dụ với bản .docx."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(IMPORT_HEADERS)
    for ex in IMPORT_EXAMPLES:
        w.writerow(ex)
    return ("\ufeff" + buf.getvalue()).encode("utf-8")

def update_question(qid, payload, status_raw=""):
    """Ghi lại một câu đã có từ file nhập/xuất. Giữ nguyên mã, hình ảnh, điểm và rubric.
    Trạng thái: để trống thì giữ trạng thái hiện có."""
    status = importer.STATUS_IMPORT.get(str(status_raw).strip().lower()) or \
        db.q("SELECT status FROM questions WHERE id=?", (qid,), True)[0]["status"]
    pid = _app().resolve_passage(payload["chapter_id"], payload.get("passage"))
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("""UPDATE questions SET chapter_id=?, bloom=?, qtype=?, content=?, options=?, answer=?, solution=?,
                        transcript=?, translation=?, passage=?, passage_id=?, clo=?, tags=?, word_limit=?, status=?, task=?,
                        jlpt_level=?, section=? WHERE id=?""",
                     (payload["chapter_id"], payload["bloom"], payload["qtype"], payload["content"], payload["options"],
                      payload["answer"], payload["solution"], payload["transcript"], payload["translation"],
                      payload.get("passage", ""), pid, payload["clo"],
                      payload["tags"], payload["word_limit"], status, payload["task"],
                      payload.get("jlpt_level", ""), payload.get("section", ""), qid))
        conn.commit()

EXPORT_HEADERS = ["Mã câu"] + IMPORT_HEADERS + ["Trạng thái"]

def export_row(r):
    """Một câu thành một dòng theo đúng cột của file nhập (đảo ngược cách đọc của importer.parse_rows)."""
    qtype = r["qtype"]
    opts = json.loads(r["options"] or "[]")
    tfng = qtype == "TN" and TFNG_TAG in (r["tags"] or "").lower()  # TFNG: phương án cố định, không ghi ra
    lines = [r["content"]]
    if qtype == "TN" and not tfng:
        lines += [f"{LETTERS[i]}. {o}" for i, o in enumerate(opts)]
    elif qtype == "DS":
        lines += [f"{chr(97 + i)}) {o}" for i, o in enumerate(opts)]
    answer = r["answer"]
    if qtype == "DS":  # DSD -> Đ S Đ (nhập lại được)
        answer = " ".join("Đ" if c == "D" else "S" for c in answer)
    return [r["code"], r["chapter_code"], "\n".join(lines), answer, str(r["bloom"]), r["passage"],
            r["solution"], r["transcript"], r["translation"], r["clo"], ", ".join(validation.tags_list(r["tags"])), str(r["word_limit"] or ""),
            r["task"], r["jlpt_level"] or "", r["section"] or "", STATUSES.get(r["status"], "")]

def export_questions_csv(textbook_id, chapter_id=None):
    """Xuất câu hỏi của một giáo trình (tùy chọn một chương) ra CSV cùng cột với file nhập.
    Có cột Mã câu: nhập lại file đã sửa sẽ cập nhật đúng câu đó."""
    sql = """SELECT qs.id, qs.code, qs.qtype, qs.bloom, qs.content, qs.options, qs.answer, qs.solution, qs.transcript, qs.translation, qs.clo,
             qs.tags, qs.word_limit, qs.status, qs.task, qs.jlpt_level, qs.section, ch.code AS chapter_code,
             COALESCE((SELECT p.content FROM passages p WHERE p.id = qs.passage_id), qs.passage, '') AS passage
             FROM questions qs JOIN chapters ch ON ch.id = qs.chapter_id WHERE ch.textbook_id = ?"""
    args = [int(textbook_id)]
    if chapter_id:
        sql += " AND ch.id = ?"
        args.append(int(chapter_id))
    sql += " ORDER BY ch.code, qs.bloom, qs.id"
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(EXPORT_HEADERS)
    for r in db.q(sql, args, True):
        w.writerow(export_row(r))
    return ("\ufeff" + buf.getvalue()).encode("utf-8")

def make_sample_templates():
    """Tạo 2 template mẫu để người dùng thay bằng mẫu trường mình."""
    d = Document()
    d.add_paragraph("{{MON}} - {{TEN_DE}}").runs[0].bold = True
    d.add_paragraph("Thời gian làm bài: {{THOI_GIAN}} phút        Mã đề: {{MA_DE}}")
    d.add_paragraph("Số câu: {{SO_CAU}}")
    d.add_paragraph("{{CAU_HOI}}")
    d.save(os.path.join(runtime.TPL_DIR, "mau_chuan.docx"))

    d = Document()
    d.add_paragraph("ĐỀ {{MA_DE}} - {{MON}}")
    d.add_paragraph("Họ và tên: ..............................   Thời gian: {{THOI_GIAN}}")
    d.add_paragraph("{{CAU_HOI}}")
    d.save(os.path.join(runtime.TPL_DIR, "mau_gon.docx"))


__all__ = ['EXPORT_HEADERS', 'IMPORT_EXAMPLES', 'IMPORT_HEADERS', 'RUBY_RE', 'TAG_OR_RUBY_RE', '_add_ruby', '_all_paragraphs', '_app', '_auto_plain', '_every_paragraph', '_get_kakasi', '_plain_header', '_set_borders', '_set_text', '_wrun', 'add_option', 'add_rich', 'answer_text', 'auto_ruby', 'clo_lines', 'emit_heading_list', 'emit_media', 'emit_options', 'emit_passage', 'emit_question', 'export_questions_csv', 'export_row', 'fill_placeholders', 'fmt_points', 'make_import_template', 'make_import_template_csv', 'make_mc_template', 'make_official_templates', 'make_part_import_template', 'make_sample_templates', 'meta_values', 'parse_rich_segments', 'question_lines', 'render_docx', 'render_key', 'render_key_doc', 'rubric_lines', 'rubric_table', 'update_question']  # R3a: chỉ tên do module định nghĩa (không re-export import)
