"""R3c: OMR A–D — phiếu v2, chặn TN >4 PA, script liệt kê/cách ly (dry-run mặc định)."""
import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import omr  # noqa: E402
import shrink_5_options as shrink  # noqa: E402
import validation  # noqa: E402


# --- phiếu v2 ---------------------------------------------------------------

def test_letters_and_max_opts_are_abcd():
    assert omr.LETTERS == "ABCD" and omr.MAX_OPTS == 4
    assert omr.SHEET_VERSION == 2 and omr.LEGACY_MAX_OPTS == 8


def test_norm_spec_defaults_to_v2_with_four_options():
    s = omr.norm_spec({"tn": 10})
    assert s["v"] == 2 and s["opts"] == 4


def test_norm_spec_v2_rejects_non_four_option_sheets():
    with pytest.raises(ValueError, match="v2"):
        omr.norm_spec({"tn": 10, "opts": 5})
    with pytest.raises(ValueError, match="v2"):
        omr.norm_spec({"tn": 10, "opts": 3})


def test_norm_spec_v1_still_reads_legacy_eight_option_sheets():
    s = omr.norm_spec({"tn": 10, "opts": 8, "v": 1})
    assert s["v"] == 1 and s["opts"] == 8
    with pytest.raises(ValueError):
        omr.norm_spec({"tn": 10, "opts": 9, "v": 1})
    with pytest.raises(ValueError, match="Phiên bản"):
        omr.norm_spec({"tn": 10, "v": 3})


def test_layout_v2_has_four_bubbles_per_row():
    L = omr.layout({"tn": 5})
    assert all(len(r["bubbles"]) == 4 for r in L["tn"])
    assert [b["opt"] for b in L["tn"][0]["bubbles"]] == ["A", "B", "C", "D"]


def test_layout_v1_keeps_eight_bubbles_for_old_sheets():
    L = omr.layout({"tn": 5, "opts": 8, "v": 1})
    assert all(len(r["bubbles"]) == 8 for r in L["tn"])


def test_spec_from_keys_marks_over_four_option_exports_as_v1():
    key5 = [{"n": 1, "qtype": "TN", "answer": "A", "nopt": 5, "qcode": "Q", "points": None}]
    assert omr.spec_from_keys({"001": key5})["v"] == 1
    key4 = [{"n": 1, "qtype": "TN", "answer": "A", "nopt": 4, "qcode": "Q", "points": None}]
    assert omr.spec_from_keys({"001": key4})["v"] == 2


def test_keys_from_flat_excludes_over_four_option_items():
    flat = [(1, "I", {"qtype": "TN", "options": ["a"] * 4, "answer": "A", "code": "Q1"}),
            (2, "I", {"qtype": "TN", "options": ["a"] * 5, "answer": "A", "code": "Q2"})]
    assert [k["n"] for k in omr.keys_from_flat(flat)] == [1]


# --- chấm bài ---------------------------------------------------------------

def _key():
    return [{"n": 1, "qtype": "TN", "answer": "C", "nopt": 4, "qcode": "Q1", "points": None}]


def test_grade_accepts_abcd_blank_and_star():
    import omr_service
    assert omr_service.omr_grade_sheet(_key(), {"1": "C"})["raw"] == 1
    assert omr_service.omr_grade_sheet(_key(), {"1": "*"})["raw"] == 0
    assert omr_service.omr_grade_sheet(_key(), {"1": ""})["raw"] == 0


def test_grade_rejects_legacy_eh_answers_on_v2_flow():
    import omr_service
    with pytest.raises(ValueError, match="ngoài A–D"):
        omr_service.omr_grade_sheet(_key(), {"1": "E"})


# --- kiểm tra dữ liệu --------------------------------------------------------

def _clean(**kw):
    base = {"chapter_id": 1, "content": "x", "qtype": "TN", "bloom": 1,
            "options": ["a", "b", "c", "d"], "answer": "A"}
    base.update(kw)
    return validation.clean_question(base)


@pytest.fixture
def fake_chapters(monkeypatch):
    import db
    monkeypatch.setattr(db, "q", lambda sql, args=(), fetch=False: [{"id": 1}] if fetch else None)


def test_clean_rejects_plain_tn_with_five_options(fake_chapters):
    with pytest.raises(ValueError, match="tối đa 4"):
        _clean(options=["a", "b", "c", "d", "e"])


def test_clean_accepts_four_options_and_match_with_twelve(fake_chapters):
    assert _clean()["options"]
    out = _clean(options=[f"h{k}" for k in range(12)], answer="L", tags="noitieude")
    assert len(json.loads(out["options"])) == 12


# --- script liệt kê/cách ly --------------------------------------------------

SCHEMA = """
CREATE TABLE textbooks(id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE chapters(id INTEGER PRIMARY KEY, textbook_id INTEGER, code TEXT);
CREATE TABLE questions(id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, chapter_id INTEGER,
    qtype TEXT NOT NULL DEFAULT 'TN', task TEXT DEFAULT '', content TEXT DEFAULT '',
    options TEXT DEFAULT '[]', answer TEXT DEFAULT '', tags TEXT DEFAULT '', status TEXT DEFAULT 'nhap',
    bloom INTEGER NOT NULL DEFAULT 1);
CREATE TABLE trash(id INTEGER PRIMARY KEY AUTOINCREMENT, deleted_at TEXT NOT NULL,
    code TEXT NOT NULL DEFAULT '', item TEXT NOT NULL);
CREATE TABLE exam_usage(id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER, exam_code TEXT);
CREATE TABLE question_results(id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER);
"""


def make_db(tmp_path, monkeypatch=None, full=False):
    """DB thật tối thiểu. full=True: dựng đủ schema qua init_storage (cho --apply/trash)."""
    import runtime
    import app as _app
    import db as _db
    db = tmp_path / "q.db"
    if full:
        assert monkeypatch is not None
        monkeypatch.setattr(runtime, "DB_PATH", str(db))
        _app.init_storage()
        _db.q("INSERT INTO textbooks(name) VALUES('M')")
        _db.q("INSERT INTO chapters(textbook_id, code) VALUES(1,'B01')")
        rows = [("Q1", 1, "TN", "np-chon", "Cau 1?", '["a","b","c","d","e"]', "A", "", 2),
                ("Q2", 1, "TN", "doc-tieude", "Doan van", '["a","b","c","d","e","f"]', "A", ",noitieude,", 2),
                ("Q3", 1, "TN", "np-chon", "Cau 3?", '["a","b","c","d"]', "A", "", 2)]
        for code, ch, qt, task, content, opts, ans, tags, bloom in rows:
            _db.q("INSERT INTO questions(code, chapter_id, qtype, task, content, options, answer, tags, bloom) VALUES(?,?,?,?,?,?,?,?,?)",
                  (code, ch, qt, task, content, opts, ans, tags, bloom))
        return db
    c = sqlite3.connect(db)
    c.executescript(SCHEMA)
    c.execute("INSERT INTO textbooks VALUES(1,'M')")
    c.execute("INSERT INTO chapters VALUES(1,1,'B01')")
    c.execute("INSERT INTO questions(code, chapter_id, qtype, task, options, answer, tags) VALUES("
              "'Q1',1,'TN','np-chon','[\"a\",\"b\",\"c\",\"d\",\"e\"]','A','')")
    c.execute("INSERT INTO questions(code, chapter_id, qtype, task, options, answer, tags, bloom) VALUES("
              "'Q2',1,'TN','doc-tieude','[\"a\",\"b\",\"c\",\"d\",\"e\",\"f\"]','A',',noitieude,',1)")
    c.execute("INSERT INTO questions(code, chapter_id, qtype, task, options, answer, tags) VALUES("
              "'Q3',1,'TN','np-chon','[\"a\",\"b\",\"c\",\"d\"]','A','')")
    c.commit()
    c.close()
    return db


def test_shrink_lists_only_non_match_over_four(tmp_path):
    out = tmp_path / "o"
    res = shrink.run(str(make_db(tmp_path)), str(out))
    assert res["mode"] == "dry-run" and res["candidates"] == 1 and res["moved"] == 0
    assert res["backup"] is None and os.path.isfile(res["report"])


def test_shrink_dry_run_never_writes_db(tmp_path):
    db = make_db(tmp_path)
    before = open(db, "rb").read()
    shrink.run(str(db), str(tmp_path / "o"))
    assert open(db, "rb").read() == before


def test_shrink_apply_backs_up_and_trashes_only_target(tmp_path, monkeypatch):
    db = make_db(tmp_path, monkeypatch, full=True)
    out, bdir = tmp_path / "o", tmp_path / "b"
    res = shrink.run(str(db), str(out), apply=True, backup_dir=str(bdir))
    assert res["candidates"] == 1 and res["moved"] == 1
    data = json.load(open(res["backup"], encoding="utf-8"))
    assert data["count"] == 1 and data["rows"][0]["code"] == "Q1"
    c = sqlite3.connect(db)
    left = {r[0] for r in c.execute("SELECT code FROM questions")}
    assert left == {"Q2", "Q3"}  # nối tiêu đề + câu 4 PA giữ nguyên
    assert c.execute("SELECT COUNT(*) FROM trash").fetchone()[0] == 1
    c.close()
