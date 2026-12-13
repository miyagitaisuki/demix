"""Mẫu nhập câu hỏi phải có đủ cột và các ví dụ của dạng câu mới (TFNG, nối tiêu đề, ghi nhãn, số từ)."""
import io
import os
import sys

import pytest
from docx import Document

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app  # noqa: E402
import validation  # noqa: E402
import db  # noqa: E402
import runtime  # noqa: E402


@pytest.fixture
def captured(monkeypatch):
    """Chương 1 = B01, chương 2 = B02, chương 3 = B03; không đụng CSDL. Ghi lại payload mà clean_question trả về."""
    def fake_q(sql, args=(), fetch=False):
        if "FROM chapters" in sql:
            return [{"id": 1, "code": "B01"}, {"id": 2, "code": "B02"}, {"id": 3, "code": "B03"}]
        return []
    monkeypatch.setattr(db, "q", fake_q)
    payloads = []
    real_clean = validation.clean_question

    def spy(data):
        out = real_clean(data)
        payloads.append(out)
        return out
    monkeypatch.setattr(validation, "clean_question", spy)
    return payloads


def template_header():
    doc = Document(io.BytesIO(app.make_import_template()))
    return [c.text for c in doc.tables[0].rows[0].cells]


def test_template_has_tag_and_word_limit_columns():
    assert template_header() == ["Mã chương", "Nội dung", "Đáp án", "Mức",
                                 "Đoạn văn", "Lời giải", "Transcript", "Dịch", "CLO", "Thẻ", "Số từ", "Dạng bài",
                                 "JLPT", "Phần thi"]  # R2: bỏ hẳn cột "Loại" (100% trắc nghiệm A–D)


def test_template_guidance_mentions_mcq_only():
    doc = Document(io.BytesIO(app.make_import_template()))
    text = "\n".join(p.text for p in doc.paragraphs)
    for keyword in ("trắc nghiệm", "JLPT", "Phần thi"):
        assert keyword in text.lower() or keyword in text


def test_template_examples_import_without_errors(captured):
    result = app.parse_import(app.make_import_template(), 1, dry_run=True)
    assert result["errors"] == []
    assert len(result["rows"]) == len(app.IMPORT_EXAMPLES)


def test_all_examples_are_mcq(captured):
    app.parse_import(app.make_import_template(), 1, dry_run=True)
    assert captured and all(p["qtype"] == "TN" for p in captured)
    # mọi ví dụ đều có phần thi hợp lệ và thuộc 3 phần của trục mới
    import jlpt_axis
    parts = {r[13] for r in app.IMPORT_EXAMPLES}
    assert parts <= set(jlpt_axis.PARTS) and parts == set(jlpt_axis.PARTS)


def test_csv_template_has_same_columns_and_examples(captured):
    raw = app.make_import_template_csv()
    assert raw.startswith(b"\xef\xbb\xbf")  # BOM để Excel mở đúng tiếng Việt
    rows = app.read_table_text(raw)
    assert rows[0] == app.IMPORT_HEADERS
    assert len(rows) - 1 == len(app.IMPORT_EXAMPLES)
    # các ô có xuống dòng (đoạn văn, phương án) vẫn đọc đúng từng ô
    assert rows[1][1].count("\n") == app.IMPORT_EXAMPLES[0][1].count("\n")


def test_csv_template_examples_import_without_errors(captured):
    rows = app.read_table_text(app.make_import_template_csv())
    result = app.parse_rows([rows], 1, dry_run=True, docx=False)
    assert result["errors"] == []
    assert len(result["rows"]) == len(app.IMPORT_EXAMPLES)


def test_transcript_and_translation_columns_are_imported(captured):
    app.parse_import(app.make_import_template(), 1, dry_run=True)
    hit = [p for p in captured if p["transcript"]]
    match = [p for p in hit if "くつうりば" in p["transcript"]]
    assert len(match) == 1 and "quầy giày" in match[0]["translation"]


def test_sample_files_in_mau_nhap_import_without_errors(captured):
    base = os.path.join(os.path.dirname(__file__), "..", "mau_nhap")
    with open(os.path.join(base, "mau_nhap_cau_hoi.docx"), "rb") as f:
        assert app.parse_import(f.read(), 1, dry_run=True)["errors"] == []
    with open(os.path.join(base, "mau_nhap_cau_hoi.csv"), "rb") as f:
        assert app.parse_rows([app.read_table_text(f.read())], 1, True, docx=False)["errors"] == []
