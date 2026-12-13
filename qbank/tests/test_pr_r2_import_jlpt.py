"""PR-R2: jlpt_level + section đi vào bộ nhập/xuất (không còn NOT_IMPORTED)."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import app  # noqa: E402
import validation  # noqa: E402
import db  # noqa: E402
import runtime  # noqa: E402
import check_db_sync  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NEW_HEADERS = ["JLPT", "Phần thi"]


@pytest.fixture(autouse=True)
def captured(monkeypatch):
    """Chương giả B01..B03 + ghi lại payload clean_question nhận được (không đụng CSDL)."""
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


# --- Hợp đồng tiêu đề -------------------------------------------------------

def test_import_headers_include_new_columns():
    for h in NEW_HEADERS:
        assert h in app.IMPORT_HEADERS


def test_export_headers_keep_canonical_order():
    assert app.EXPORT_HEADERS == ["Mã câu"] + app.IMPORT_HEADERS + ["Trạng thái"]


def test_header_mapping_recognises_aliases():
    cols, missing = app.map_import_header(app.IMPORT_HEADERS)
    assert missing == []
    assert {"jlpt", "section"} <= set(cols)
    cols2, _ = app.map_import_header(["Mã chương", "Nội dung", "Đáp án", "Mức",
                                      "JLPT level", "Kỹ năng thi"])
    assert cols2["jlpt"] == 4 and cols2["section"] == 5


def test_db_sync_counts_new_columns_as_imported():
    assert "jlpt_level" in check_db_sync.COLUMN_TO_HEADER
    assert "section" in check_db_sync.COLUMN_TO_HEADER
    assert "jlpt_level" not in check_db_sync.NOT_IMPORTED
    assert "qtype" in check_db_sync.NOT_IMPORTED  # R2: bỏ cột Loại khỏi file nhập
    assert check_db_sync.check() == []


# --- Đọc file nhập ----------------------------------------------------------

def test_parse_rows_reads_jlpt_and_section(captured):
    header = list(app.IMPORT_HEADERS)
    row = ["B01", "Câu mẫu?\nA. a\nB. b", "A", "2", "", "", "", "", "CLO1", "", "", "np-chon", "N3", "goi"]
    res = app.parse_rows([[header, row]], 1, dry_run=True)
    assert res["added"] == 1 and res["errors"] == []
    payload = captured[0]
    assert payload["jlpt_level"] == "N3"
    assert payload["section"] == "goi"
    assert res["rows"][0]["status"] == "ok"


def test_parse_rows_accepts_empty_new_columns(captured):
    header = list(app.IMPORT_HEADERS)
    row = ["B01", "Câu mẫu?\nA. a\nB. b", "A", "2", "", "", "", "", "", "", "", "", "", ""]
    res = app.parse_rows([[header, row]], 1, dry_run=True)
    assert res["added"] == 1 and res["errors"] == []
    assert captured[0]["jlpt_level"] == "" and captured[0]["section"] == ""


# --- Ghi ra file xuất -------------------------------------------------------

def test_export_row_places_new_columns_before_status():
    row = {"code": "B01-001", "chapter_code": "B01", "qtype": "TN", "options": '["a","b"]',
           "content": "Câu hỏi mẫu?", "answer": "A", "bloom": 2, "passage": "", "solution": "", "transcript": "", "translation": "",
           "clo": "", "tags": "", "word_limit": 0, "task": "np-chon",
           "jlpt_level": "N2", "section": "dokkai", "status": "da_duyet"}
    out = app.export_row(row)
    assert out[-1] == app.STATUSES["da_duyet"]
    assert out[-3:-1] == ["N2", "dokkai"]
    assert len(out) == len(app.EXPORT_HEADERS)


# --- Kiểm tra dữ liệu -------------------------------------------------------

@pytest.mark.parametrize("level", ["N5", "N4", "N3", "N2", "N1", " n3 "])
def test_clean_question_accepts_jlpt_levels(level):
    out = app.clean_question({"chapter_id": 1, "content": "x", "qtype": "TN", "answer": "A",
                              "options": ["a", "b"], "bloom": 1, "jlpt_level": level})
    assert out["jlpt_level"] == level.strip().upper()


@pytest.mark.parametrize("level", ["N6", "JLPT2", "2"])
def test_clean_question_rejects_bad_jlpt(level):
    with pytest.raises(ValueError):
        app.clean_question({"chapter_id": 1, "content": "x", "qtype": "TN", "answer": "A",
                            "options": ["a", "b"], "bloom": 1, "jlpt_level": level})


def test_clean_question_normalises_section():
    out = app.clean_question({"chapter_id": 1, "content": "x", "qtype": "TN", "answer": "A",
                              "options": ["a", "b"], "bloom": 1, "section": "  Dokkai  "})
    assert out["section"] == "dokkai"


# --- Mẫu nhập ---------------------------------------------------------------

def test_samples_contain_new_headers():
    import csv
    import io
    from docx import Document

    doc = Document(io.BytesIO(app.make_import_template()))
    assert [c.text for c in doc.tables[0].rows[0].cells] == app.IMPORT_HEADERS
    text = app.make_import_template_csv().decode("utf-8-sig")
    assert next(csv.reader(io.StringIO(text))) == app.IMPORT_HEADERS
