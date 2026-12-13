"""PR-N1: ingest N2 local — 4 P0 của Agi + 3 chốt của thầy."""
import csv
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

from n2_ingest import normalize, sources  # noqa: E402


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    c = tmp_path / "corpus"
    (c / "01_raw" / "2025-07").mkdir(parents=True)
    mcq = [{"question": "「図書館」の読み方はどれですか。",
            "choices": ["としょうかん", "としょかん", "とうしょかん", "としょかんいん"],
            "answer": 1, "explanation": "「図書館」= としょかん", "task": "kanji-doc"},
           {"question": "thiếu PA", "choices": ["a", "b", "c"], "answer": 0},
           {"question": "đáp án lạ", "choices": ["a", "b", "c", "d"], "answer": 9}]
    (c / "01_raw" / "2025-07" / "openjlpt_sample.json").write_text(
        json.dumps(mcq, ensure_ascii=False), encoding="utf-8")
    with open(c / "03_parallel.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=["ja", "zh", "note"])
        w.writeheader()
        w.writerow({"ja": "図書館で本を借りました。", "zh": "在图书馆借了书。", "note": "N2"})
    (c / "scan.pdf").write_bytes(b"%PDF-1.4 fake")
    monkeypatch.setenv("DEMIX_N2_CORPUS_DIR", str(c))
    return c


def test_p0_refuse_url_and_login():
    with pytest.raises(ValueError, match="chỉ file local"):
        sources.refuse_url("https://example.com/n2.pdf")
    with pytest.raises(ValueError, match="chỉ file local"):
        sources.refuse_url("http://user:pass@host/x.pdf")
    sources.refuse_url(str("D:/AI/demix-n2-corpus"))  # local OK


def test_missing_corpus_env_reports_clearly(monkeypatch):
    monkeypatch.delenv("DEMIX_N2_CORPUS_DIR", raising=False)
    with pytest.raises(FileNotFoundError, match="DEMIX_N2_CORPUS_DIR"):
        sources.resolve_corpus(None)


def test_discover_kinds(corpus):
    files = sources.discover(corpus)
    kinds = {f["path"].name: f["kind"] for f in files}
    assert kinds["openjlpt_sample.json"] == "structured"
    assert kinds["03_parallel.csv"] == "structured"
    assert kinds["scan.pdf"] == "scan"


def test_mcq_json_ok_and_review(corpus):
    rows, review = normalize.load_mcq_json(
        corpus / "01_raw" / "2025-07" / "openjlpt_sample.json")
    assert len(rows) == 1 and rows[0]["Đáp án"] == "B"
    assert rows[0]["JLPT"] == "N2" and "A. " in rows[0]["Nội dung"]
    assert len(review) == 2  # thiếu PA + đáp án lạ đều bị loại, không bịa


def test_parallel_never_becomes_question(corpus):
    pairs, review = normalize.load_parallel(corpus / "03_parallel.csv")
    assert len(pairs) == 1 and pairs[0]["ja"].startswith("図書館")
    assert review == []


def test_lazy_import_errors_are_clear(monkeypatch):
    import n2_ingest.ocr as ocr
    from n2_ingest import segment
    monkeypatch.setitem(sys.modules, "yomitoku", None)
    monkeypatch.setitem(sys.modules, "lindera", None)
    with pytest.raises(RuntimeError, match="requirements-n2ingest"):
        ocr.require_yomitoku()
    with pytest.raises(RuntimeError, match="requirements-n2ingest"):
        segment.require_lindera()


def make_db(tmp_path):
    import app as _app
    import db as _db
    import runtime
    db = tmp_path / "q.db"
    runtime.DB_PATH = str(db)
    _app.init_storage()
    _db.q("INSERT INTO textbooks(name) VALUES('GTRINH')")
    _db.q("INSERT INTO chapters(textbook_id, code) VALUES(1,'N2-01')")
    return db


def test_dry_run_writes_nothing(corpus, tmp_path):
    import n2_ingest_cli as cli
    db = make_db(tmp_path)
    before = open(db, "rb").read()
    out = tmp_path / "o"
    res = cli.run(str(db), None, str(out), 1)
    assert res["mode"] == "dry-run" and res["candidates"] == 1
    assert res["review"] == 2 and res["parallel_refs"] == 1
    assert res["skipped_scan"] == 1 and res["inserted"] == 0
    assert open(db, "rb").read() == before  # P0#4: dry-run không ghi DB
    assert os.path.isfile(res["report"]) and res["backup"] is None


def test_apply_backups_and_inserts_nhap_with_source(corpus, tmp_path):
    import n2_ingest_cli as cli
    import db as _db
    db = make_db(tmp_path)
    out, bdir = tmp_path / "o", tmp_path / "b"
    res = cli.run(str(db), None, str(out), 1, apply=True, backup_dir=str(bdir))
    assert res["inserted"] == 1 and res["backup"] is not None
    rows = _db.q("SELECT status, tags, jlpt_level, task FROM questions WHERE id>0", fetch=True)
    assert len(rows) == 1
    assert rows[0]["status"] == "nhap" and rows[0]["jlpt_level"] == "N2"
    assert "nguon-openjlpt_sample.json" in rows[0]["tags"]  # P0#3: notes nguồn
