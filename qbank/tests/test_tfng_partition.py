"""Phân vùng doc-tfng: guard bốc đề + OMR + migration (giữ id/code/content/status)."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import migrate_tfng_partition as mig  # noqa: E402


def make_db(tmp_path, monkeypatch):
    import app as _app
    import db as _db
    import runtime
    db = tmp_path / "q.db"
    monkeypatch.setattr(runtime, "DB_PATH", str(db))
    _app.init_storage()
    _db.q("INSERT INTO textbooks(name) VALUES('Try N3')")
    _db.q("INSERT INTO chapters(textbook_id, code) VALUES(1,'TRY31')")
    ch = _db.q("SELECT id FROM chapters WHERE code='TRY31'", fetch=True)[0]["id"]
    tfng = {"chapter_id": ch, "content": "TFNG?", "qtype": "TN", "bloom": 2,
            "options": ["正", "誤", "情報なし"], "answer": "A", "task": "doc-tfng"}
    tn = {"chapter_id": ch, "content": "TN?", "qtype": "TN", "bloom": 2,
          "options": ["a", "b", "c", "d"], "answer": "B", "task": "kanji-doc"}
    return db, ch, tfng, tn


def test_task_sql_excludes_tfng_unless_listed():
    import app as _app
    cond, args = _app.task_sql([])
    assert cond == " AND task != 'doc-tfng'" and args == []  # rỗng = mọi dạng nhưng trừ tfng
    cond2, args2 = _app.task_sql(["kanji-doc"])
    assert args2 == ["kanji-doc"] and cond2.endswith("AND task != 'doc-tfng'")
    cond3, args3 = _app.task_sql(["doc-tfng"])
    assert args3 == ["doc-tfng"] and "!=" not in cond3  # liệt kê rõ → giữ
    assert _app.task_sql([], exclude_tfng=False) == ("", [])  # legacy QR giữ nguyên


def test_keys_from_flat_skips_tfng():
    import omr
    flat = [(1, "I", {"qtype": "TN", "options": ["a", "b", "c", "d"], "answer": "A",
                      "code": "Q1", "task": "kanji-doc"}),
            (2, "I", {"qtype": "TN", "options": ["正", "誤", "情報なし"], "answer": "A",
                      "code": "Q2", "task": "doc-tfng"})]
    assert [k["n"] for k in omr.keys_from_flat(flat)] == [1]


def test_dry_run_lists_and_writes_nothing(tmp_path, monkeypatch):
    db, ch, tfng, tn = make_db(tmp_path, monkeypatch)
    import db as _db
    import validation
    _db.q("INSERT INTO questions(code, chapter_id, content, qtype, bloom, options, answer, task, status) VALUES(?,?,?,?,?,?,?,?,?)",
          ("T1", ch, tfng["content"], "TN", 2, json.dumps(tfng["options"]), "A", "doc-tfng", "da_duyet"))
    _db.q("INSERT INTO questions(code, chapter_id, content, qtype, bloom, options, answer, task, status) VALUES(?,?,?,?,?,?,?,?,?)",
          ("T2", ch, tn["content"], "TN", 2, json.dumps(tn["options"]), "B", "kanji-doc", "da_duyet"))
    before = open(db, "rb").read()
    res = mig.run(str(db), str(tmp_path / "o"))
    assert res["mode"] == "dry-run" and res["tfng"] == 1 and res["move"] == 1
    assert open(db, "rb").read() == before


def test_apply_moves_only_tfng_and_keeps_fields(tmp_path, monkeypatch):
    db, ch, tfng, tn = make_db(tmp_path, monkeypatch)
    import db as _db
    _db.q("INSERT INTO questions(code, chapter_id, content, qtype, bloom, options, answer, task, status) VALUES(?,?,?,?,?,?,?,?,?)",
          ("T1", ch, tfng["content"], "TN", 2, json.dumps(tfng["options"]), "A", "doc-tfng", "da_duyet"))
    _db.q("INSERT INTO questions(code, chapter_id, content, qtype, bloom, options, answer, task, status) VALUES(?,?,?,?,?,?,?,?,?)",
          ("T2", ch, tn["content"], "TN", 2, json.dumps(tn["options"]), "B", "kanji-doc", "da_duyet"))
    res = mig.run(str(db), str(tmp_path / "o"), apply=True, backup_dir=str(tmp_path / "b"))
    assert res["moved"] == 1 and res["backup"] is not None
    rows = {r["content"]: dict(r) for r in _db.q(
        "SELECT id, code, chapter_id, content, options, answer, task, status FROM questions", fetch=True)}
    assert rows["TFNG?"]["status"] == "da_duyet" and rows["TFNG?"]["answer"] == "A"
    assert rows["TFNG?"]["chapter_id"] != ch  # đã dời
    assert rows["TN?"]["chapter_id"] == ch  # câu thường giữ nguyên
    assert rows["TFNG?"]["code"] != rows["TN?"]["code"]  # mã không đụng nhau


def test_pick_base_exam_honors_tfng_guard(tmp_path, monkeypatch):
    db, ch, tfng, tn = make_db(tmp_path, monkeypatch)
    import app as _app
    import db as _db
    for i in range(3):
        _db.q("INSERT INTO questions(chapter_id, content, qtype, bloom, options, answer, task, status) VALUES(?,?,?,?,?,?,?,?)",
              (ch, f"TFNG{i}?", "TN", 2, json.dumps(["正", "誤", "情報なし"]), "A", "doc-tfng", "da_duyet"))
    _db.q("INSERT INTO questions(chapter_id, content, qtype, bloom, options, answer, task, status) VALUES(?,?,?,?,?,?,?,?)",
          (ch, "TN?", "TN", 2, json.dumps(["a", "b", "c", "d"]), "B", "kanji-doc", "da_duyet"))
    matrix = [{"chapter_id": ch, "bloom": 2, "n": 1}]
    got = _app.pick_base_exam(matrix, "TN", {}, set(), tasks=None)
    assert [g["task"] for g in got] == ["kanji-doc"]  # rỗng nhưng trừ tfng
    got2 = _app.pick_base_exam(matrix, "TN", {}, set(), tasks=["doc-tfng"])
    assert [g["task"] for g in got2] == ["doc-tfng"]  # liệt kê rõ → lấy
