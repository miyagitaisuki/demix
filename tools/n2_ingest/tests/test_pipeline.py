"""Pipeline N1v2→N2v2 một lệnh + báo cáo 04_reports/ (synthetic, không chạm DB thật)."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import n2_pipeline as pipe  # noqa: E402


def _corpus(tmp_path, monkeypatch, items):
    c = tmp_path / "corpus"
    (c / "01_raw_cn").mkdir(parents=True)
    (c / "allowlist_domains.txt").write_text("example.com\n", encoding="utf-8")
    (c / "01_raw_cn" / "s.json").write_text(json.dumps(items), encoding="utf-8")
    monkeypatch.setenv("DEMIX_N2_CORPUS_DIR", str(c))
    return c


def test_pipeline_dry_run_writes_report(tmp_path, monkeypatch):
    items = [{"question": "Q?", "choices": ["a", "b", "c", "d"], "answer": 0, "task": "np-chon"},
             {"question": "thiếu", "choices": ["a"], "answer": 0, "task": "np-chon"}]
    c = _corpus(tmp_path, monkeypatch, items)
    out = c / "02_cleaned_json"
    res = pipe.run_pipeline(c, [], out, str(tmp_path / "none.db"),
                            "Try N2", "PIPE-TEST")
    assert res["ingest"]["mode"] == "dry-run" and res["mode"] == "dry-run"
    assert res["rows"] == 0  # dry-run ingest không ghi cleaned → QC đọc thư mục chưa có
    assert res["review"] >= 1  # review ingest (câu thiếu PA) vẫn vào báo cáo
    rep = c / "04_reports"
    files = list(rep.glob("n2v2-review-*.md"))
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8")
    assert "Báo cáo Pipeline N2" in text and "Bảng review" in text


def test_pipeline_apply_ingest_then_qc(tmp_path, monkeypatch):
    items = [{"question": "問?", "choices": ["a", "b", "c", "d"], "answer": "B", "task": "kanji-doc"}]
    c = _corpus(tmp_path, monkeypatch, items)
    out = c / "02_cleaned_json"
    res = pipe.run_pipeline(c, [], out, str(tmp_path / "none.db"),
                            "Try N2", "PIPE-TEST", apply_ingest=True)
    assert res["ingest"]["mode"] == "apply" and (out / "kanji-doc.json").is_file()
    assert res["rows"] == 1 and res["accepted"] == 1 and res["inserted"] == []
    assert (out / "manifest.csv").is_file()
