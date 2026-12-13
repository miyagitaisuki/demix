"""R1.5: migration 4 giỏ — dry-run mặc định, backup tự động trước --apply."""
import csv
import glob
import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import migrate_jlpt as mj  # noqa: E402

SCHEMA = """
CREATE TABLE textbooks(id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE chapters(id INTEGER PRIMARY KEY, textbook_id INTEGER, code TEXT, title TEXT,
                      scope TEXT NOT NULL DEFAULT '{}');
CREATE TABLE questions(
    id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, chapter_id INTEGER, bloom INTEGER NOT NULL DEFAULT 1,
    qtype TEXT NOT NULL DEFAULT 'TN', content TEXT NOT NULL, options TEXT NOT NULL DEFAULT '[]',
    answer TEXT NOT NULL DEFAULT '', solution TEXT NOT NULL DEFAULT '', transcript TEXT NOT NULL DEFAULT '',
    translation TEXT NOT NULL DEFAULT '', passage TEXT NOT NULL DEFAULT '', clo TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'nhap', task TEXT NOT NULL DEFAULT '',
    word_limit INTEGER NOT NULL DEFAULT 0);
"""

JP = "日本語の文です。"


def make_db(tmp_path, rows):
    db = tmp_path / "qbank.db"
    conn = sqlite3.connect(db)
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO textbooks VALUES(1,'Minna no Nihongo 1')")
    conn.execute("INSERT INTO textbooks VALUES(2,'IELTS Reading')")
    conn.execute("INSERT INTO chapters VALUES(1,1,'B01','Bài 1',?)",
                 (json.dumps({"jlpt_level": "N5"}),))
    conn.execute("INSERT INTO chapters VALUES(2,2,'I01','IELTS 1','{}')")
    for r in rows:
        conn.execute(
            """INSERT INTO questions(code, chapter_id, qtype, content, options, answer, status, task,
                                     transcript, solution, tags)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""", r)
    conn.commit()
    conn.close()
    return db


def base_rows():
    return [
        # 0: sạch -> PASS_CLEAN, điền jlpt_level + section
        ("B01-001", 1, "TN", JP + "\nA. あ\nB. い", '["あ","い"]', "A", "da_duyet", "np-chon", "", "", ""),
        # 1: lỗi UI (U+3000, đáp án thường) -> AUTO_FIX_UI
        ("B01-002", 1, "TN", "質問\u3000です\nA. あ\nB. い", '["あ","い"]', "b", "da_duyet", "np-chon", "", "", ""),
        # 2: nháp, thiếu đáp án -> NEED_FIX_CONTENT
        ("B01-003", 1, "TN", "質問です\nA. あ\nB. い", '["あ","い"]', "", "nhap", "np-chon", "", "", ""),
        # 3: ngoài JLPT (không có chữ Nhật) -> DROP_NON_JLPT
        ("I01-001", 2, "TN", "Which sentence is correct?\nA. a\nB. b", '["a","b"]', "A", "da_duyet", "np-chon", "", "", ""),
    ]


def read_row(db, code):
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    r = conn.execute("SELECT * FROM questions WHERE code=?", (code,)).fetchone()
    cols = [c[1] for c in conn.execute("PRAGMA table_info(questions)")]
    conn.close()
    return dict(r) if r else None


# --- dry-run ---------------------------------------------------------------

def test_dry_run_is_default_and_writes_both_files(tmp_path):
    db = make_db(tmp_path, base_rows())
    out = tmp_path / "out"
    res = mj.run(str(db), str(out))
    assert res["mode"] == "dry-run"
    assert res["backup"] is None
    assert os.path.isfile(res["report"]) and os.path.isfile(res["queue"])
    assert res["total"] == 4
    assert res["buckets"] == {"DROP_NON_JLPT": 1, "AUTO_FIX_UI": 1, "NEED_FIX_CONTENT": 1, "PASS_CLEAN": 1}


def test_dry_run_does_not_touch_database(tmp_path):
    db = make_db(tmp_path, base_rows())
    before = read_row(db, "B01-002")["content"]
    mj.run(str(db), str(tmp_path / "out"))
    assert read_row(db, "B01-002")["content"] == before
    assert read_row(db, "I01-001")["status"] == "da_duyet"
    assert not glob.glob(str(tmp_path / "backup" / "*.db"))


def test_report_and_queue_content(tmp_path):
    db = make_db(tmp_path, base_rows())
    out = tmp_path / "out"
    res = mj.run(str(db), str(out), backup_dir=str(tmp_path / "backup"))
    report = open(res["report"], encoding="utf-8").read()
    assert "Migration & QC báo cáo" in report and "DROP_NON_JLPT" in report
    with open(res["queue"], encoding="utf-8-sig") as fh:
        rows = list(csv.DictReader(fh))
    assert {r["bucket"] for r in rows} == {"NEED_FIX_CONTENT", "DROP_NON_JLPT"}
    assert rows[0]["reason"]


def test_dry_run_never_alters_schema_on_legacy_db(tmp_path):
    """DB cũ chưa có jlpt_level/section: dry-run phải đọc bằng '' và KHÔNG ALTER."""
    db = make_db(tmp_path, base_rows())
    conn = sqlite3.connect(db)
    # dựng lại bảng questions y như DB cũ: thiếu 2 cột R1/R2
    conn.executescript("""
        PRAGMA foreign_keys=OFF;
        ALTER TABLE questions RENAME TO q_old;
        CREATE TABLE questions(
            id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, chapter_id INTEGER,
            bloom INTEGER NOT NULL DEFAULT 1, qtype TEXT NOT NULL DEFAULT 'TN',
            content TEXT NOT NULL, options TEXT NOT NULL DEFAULT '[]', answer TEXT NOT NULL DEFAULT '',
            solution TEXT NOT NULL DEFAULT '', transcript TEXT NOT NULL DEFAULT '',
            translation TEXT NOT NULL DEFAULT '', passage TEXT NOT NULL DEFAULT '',
            clo TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'nhap', task TEXT NOT NULL DEFAULT '',
            word_limit INTEGER NOT NULL DEFAULT 0);
        INSERT INTO questions SELECT id,code,chapter_id,bloom,qtype,content,options,answer,solution,
            transcript,translation,passage,clo,tags,status,task,word_limit FROM q_old;
        DROP TABLE q_old;
    """)
    conn.commit()
    before = [r[1] for r in conn.execute("PRAGMA table_info(questions)")]
    conn.close()

    res = mj.run(str(db), str(tmp_path / "out"))
    assert res["total"] == 4

    conn = sqlite3.connect(db)
    after = [r[1] for r in conn.execute("PRAGMA table_info(questions)")]
    conn.close()
    assert "jlpt_level" not in before and "section" not in before
    assert after == before, "dry-run không được đổi schema"


# --- apply -----------------------------------------------------------------

def test_apply_creates_backup_with_expected_name(tmp_path):
    db = make_db(tmp_path, base_rows())
    bdir = tmp_path / "backup"
    res = mj.run(str(db), str(tmp_path / "out"), apply=True, backup_dir=str(bdir))
    assert res["backup"] and os.path.basename(res["backup"]).startswith("pre_jlpt_migration_")
    assert os.path.basename(res["backup"]).endswith(".db")
    assert os.path.getsize(res["backup"]) == os.path.getsize(db)


def test_apply_fixes_ui_and_fills_levels(tmp_path):
    db = make_db(tmp_path, base_rows())
    res = mj.run(str(db), str(tmp_path / "out"), apply=True, backup_dir=str(tmp_path / "backup"))
    fixed = read_row(db, "B01-002")
    assert "\u3000" not in fixed["content"]
    assert fixed["answer"] == "B"
    clean = read_row(db, "B01-001")
    assert clean["jlpt_level"] == "N5" and clean["section"] == "goi"
    assert res["stats"]["auto_fixed"] == 1 and res["stats"]["level_filled"] >= 1


def test_apply_quarantines_non_jlpt_and_keeps_review_items(tmp_path):
    db = make_db(tmp_path, base_rows())
    mj.run(str(db), str(tmp_path / "out"), apply=True, backup_dir=str(tmp_path / "backup"))
    assert read_row(db, "I01-001")["status"] == "ngung"
    review = read_row(db, "B01-003")
    assert review["status"] == "nhap"          # không tự duyệt câu nháp
    assert review["jlpt_level"] == ""          # không điền cho câu cần người sửa


def test_hard_delete_removes_non_jlpt(tmp_path):
    db = make_db(tmp_path, base_rows())
    mj.run(str(db), str(tmp_path / "out"), apply=True, hard_delete=True, backup_dir=str(tmp_path / "backup"))
    assert read_row(db, "I01-001") is None


def test_apply_is_idempotent(tmp_path):
    db = make_db(tmp_path, base_rows())
    mj.run(str(db), str(tmp_path / "out"), apply=True, backup_dir=str(tmp_path / "backup"))
    res2 = mj.run(str(db), str(tmp_path / "out2"), apply=True, backup_dir=str(tmp_path / "backup"))
    assert res2["buckets"]["AUTO_FIX_UI"] == 0
    assert res2["stats"]["auto_fixed"] == 0


# --- hàm con ---------------------------------------------------------------

def test_normalize_ui_reports_each_fix():
    out, fixes = mj.normalize_ui("質問\u3000です  \n")
    assert out == "質問 です"
    assert any("U+3000" in f for f in fixes)


def test_normalize_options_repairs_broken_json():
    opts, fixes = mj.normalize_options("あ\nい")
    assert opts == ["あ", "い"] and fixes


def test_infer_level_prefers_scope_then_textbook():
    assert mj.infer_level({"jlpt_level": "n3"}, "Minna") == "N3"
    assert mj.infer_level({}, "JLPT N2 文法") == "N2"
    assert mj.infer_level({}, "Minna no Nihongo 1") == ""


def test_section_mapping_covers_known_tasks():
    assert mj.TASK_SECTION["kanji-doc"] == "moji"
    assert mj.TASK_SECTION["doc-noidung"] == "dokkai"
    assert mj.TASK_SECTION["nghe-kadai"] == "choukai"


def test_cli_requires_existing_db(tmp_path):
    assert mj.main(["--db", str(tmp_path / "nope.db"), "--out-dir", str(tmp_path / "o")]) == 1
