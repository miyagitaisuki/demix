"""R2: trục JLPT 3 phần × 20 dạng, chuyển dữ liệu qua trash + JSON backup, UI chỉ còn A–D."""
import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import jlpt_axis  # noqa: E402
import convert_mcq_only as conv  # noqa: E402

QB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCHEMA = """
CREATE TABLE textbooks(id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE chapters(id INTEGER PRIMARY KEY, textbook_id INTEGER, code TEXT, scope TEXT DEFAULT '{}');
CREATE TABLE questions(id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, chapter_id INTEGER,
    qtype TEXT NOT NULL DEFAULT 'TN', task TEXT NOT NULL DEFAULT '', content TEXT NOT NULL,
    options TEXT DEFAULT '[]', answer TEXT DEFAULT '', solution TEXT DEFAULT '', transcript TEXT DEFAULT '',
    translation TEXT DEFAULT '', passage TEXT DEFAULT '', bloom INTEGER DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'nhap');
CREATE TABLE trash(id INTEGER PRIMARY KEY AUTOINCREMENT, deleted_at TEXT NOT NULL,
    code TEXT NOT NULL DEFAULT '', item TEXT NOT NULL);
CREATE TABLE exam_usage(id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER, exam_code TEXT);
CREATE TABLE question_results(id INTEGER PRIMARY KEY AUTOINCREMENT, question_id INTEGER);
"""


def make_db(tmp_path, rows):
    db = tmp_path / "qbank.db"
    conn = sqlite3.connect(db)
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO textbooks VALUES(1,'Minna')")
    conn.execute("INSERT INTO chapters VALUES(1,1,'B01','{}')")
    for r in rows:
        conn.execute("""INSERT INTO questions(code, chapter_id, qtype, task, content, options, answer)
                        VALUES(?,1,?,?,?,?,?)""", r)
    conn.commit()
    conn.close()
    return db


# --- trục phân loại --------------------------------------------------------

def test_axis_has_three_parts_and_twenty_tasks():
    assert jlpt_axis.PARTS == ("moji_goi", "bunpou_dokkai", "choukai")
    assert len(jlpt_axis.TASKS) == 20
    assert len(set(c for c, _, _ in jlpt_axis.TASKS)) == 20
    for part in jlpt_axis.PARTS:
        assert jlpt_axis.TASKS_BY_PART[part], part


def test_every_task_maps_to_its_part():
    for code, _, part in jlpt_axis.TASKS:
        assert jlpt_axis.task_to_part(code) == part
        assert jlpt_axis.is_mcq_task(code)


def test_removed_tasks_are_not_in_axis():
    for code in jlpt_axis.REMOVED_TASKS:
        assert not jlpt_axis.is_mcq_task(code)
        assert jlpt_axis.removed_task_reason(code)


def test_removed_tasks_include_every_legacy_non_mcq_task():
    """5 dạng non-MCQ ban đầu + 2 dạng tự luận bắt được khi dry-run trên DB thật."""
    expected = {"np-dungsai", "doc-dungsai", "doc-dien", "doc-ghinhan", "viet-sakubun",
                "viet-traloi", "viet-vietlai"}
    assert expected <= set(jlpt_axis.REMOVED_TASKS)
    assert len(jlpt_axis.REMOVED_TASKS) == 7
    for code in ("viet-traloi", "viet-vietlai"):
        assert jlpt_axis.removed_task_reason(code)


def test_legacy_tasks_map_to_live_ones():
    for old, new in jlpt_axis.LEGACY_TASK_MAP.items():
        assert jlpt_axis.task_to_part(new), (old, new)


def test_blueprints_cover_all_levels_and_tasks():
    for level in jlpt_axis.LEVELS:
        bp = jlpt_axis.blueprint(level)
        assert set(bp) == set(jlpt_axis.PARTS)
        total = 0
        for part, tasks in bp.items():
            for code, n in tasks.items():
                assert jlpt_axis.task_to_part(code) == part, (level, part, code)
                assert n > 0
                total += n
        assert jlpt_axis.blueprint_total(level) == total > 0


def test_blueprint_rejects_bad_level_and_part():
    with pytest.raises(ValueError):
        jlpt_axis.blueprint("N9")
    with pytest.raises(ValueError):
        jlpt_axis.tasks_of_part("moji")


# --- chuyển dữ liệu --------------------------------------------------------

def legacy_rows():
    return [
        ("B01-001", "TN", "np-chon", "Câu thường\nA. a\nB. b", '["a","b"]', "A"),
        ("B01-002", "DS", "np-dungsai", "Câu đúng sai", '["x","y"]', "D S"),
        ("B01-003", "DT", "doc-ghinhan", "Ghi nhãn", "[]", "nhãn"),
        ("B01-004", "TL", "viet-sakubun", "Viết đoạn", "[]", ""),
        ("B01-005", "TN", "doc-dien", "Điền bảng", "[]", "A"),
    ]


def test_dry_run_lists_candidates_without_touching_db(tmp_path):
    db = make_db(tmp_path, legacy_rows())
    res = conv.run(str(db))
    assert res["mode"] == "dry-run" and res["candidates"] == 4 and res["moved"] == 0
    assert res["backup"] is None
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 5
    assert conn.execute("SELECT COUNT(*) FROM trash").fetchone()[0] == 0
    conn.close()


def test_apply_backs_up_json_then_moves_to_trash(tmp_path):
    db = make_db(tmp_path, legacy_rows())
    bdir = tmp_path / "backup"
    res = conv.run(str(db), apply=True, backup_dir=str(bdir))
    assert res["candidates"] == 4 and res["moved"] == 4
    assert os.path.basename(res["backup"]).startswith("pre_mcq_conversion_")
    data = json.load(open(res["backup"], encoding="utf-8"))
    assert data["count"] == 4 and len(data["rows"]) == 4
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM trash").fetchone()[0] == 4
    items = [json.loads(r[0]) for r in conn.execute("SELECT item FROM trash")]
    assert {i["code"] for i in items} == {"B01-002", "B01-003", "B01-004", "B01-005"}
    conn.close()


def test_cli_returns_error_for_missing_db(tmp_path):
    assert conv.main(["--db", str(tmp_path / "nope.db")]) == 1


# --- UI --------------------------------------------------------------------

def test_ui_has_no_type_selectors():
    html = open(os.path.join(QB, "static", "index.html"), encoding="utf-8").read()
    assert 'id="fType"' not in html, "ô lọc Loại câu phải bị bỏ"
    assert '<select id="eType"' not in html, "ô chọn loại câu phải bị bỏ"
    assert 'id="eType" value="TN"' in html, "mặc định phải là trắc nghiệm A–D"


def test_import_template_has_no_type_column():
    import app
    assert "Loại" not in app.IMPORT_HEADERS
    assert "JLPT" in app.IMPORT_HEADERS and "Phần thi" in app.IMPORT_HEADERS
