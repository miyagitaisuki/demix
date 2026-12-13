"""PR-N1v2: allowlist + 5 bước làm sạch + disputed + export (fixtures synthetic)."""
import csv
import importlib
import json
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from n2_ingest import clean, fetch, jis, normalize  # noqa: E402
from n2_ingest.seed_map import AMBIGUOUS, SEED_SIMPLIFIED_TO_JP  # noqa: E402

ALLOW = "allowlist_domains.txt"


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    c = tmp_path / "corpus"
    (c / "01_raw_cn").mkdir(parents=True)
    (c / ALLOW).write_text(
        "jp.hjenglish.com\nkekenet.com\n# ghi chú\n", encoding="utf-8")
    mcq = [{"question": "把{图书馆|としょかん}的★读音★选出来。",
            "choices": ["としょかん", "としょかんいん", "とうしょかん", "としょかんん"],
            "answer": 0, "task": "kanji-doc"},
           {"question": "thiếu PA", "choices": ["a", "b", "c"], "answer": 0, "task": "kanji-doc"},
           {"question": "task lạ", "choices": ["a", "b", "c", "d"], "answer": 0, "task": "xxx"}]
    (c / "01_raw_cn" / "sample.json").write_text(json.dumps(mcq, ensure_ascii=False), encoding="utf-8")
    with open(c / "01_raw_cn" / "p.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=["ja", "zh", "note"])
        w.writeheader()
        w.writerow({"ja": "本を読みます。", "zh": "读书。", "note": ""})
    monkeypatch.setenv("DEMIX_N2_CORPUS_DIR", str(c))
    return c




def test_refuse_non_allowlisted_login_captcha(corpus):
    allow = fetch.load_allowlist(corpus)
    assert allow == ["jp.hjenglish.com", "kekenet.com"]
    with pytest.raises(ValueError, match="ngoài allowlist"):
        fetch.refuse_url("https://evil.com/n2.pdf", allow)
    with pytest.raises(ValueError, match="login/CAPTCHA"):
        fetch.refuse_url("https://jp.hjenglish.com/login?next=x", allow)
    with pytest.raises(ValueError, match="login/CAPTCHA"):
        fetch.refuse_url("https://kekenet.com/captcha?q=1", allow)
    assert fetch.refuse_url("https://sub.jp.hjenglish.com/a", allow) == "sub.jp.hjenglish.com"


def test_missing_allowlist_errors_clearly(tmp_path, monkeypatch):
    monkeypatch.setenv("DEMIX_N2_CORPUS_DIR", str(tmp_path))
    with pytest.raises(FileNotFoundError, match="allowlist_domains"):
        fetch.load_allowlist(tmp_path)


def test_seed_size_and_no_blind_map():
    assert len(SEED_SIMPLIFIED_TO_JP) >= 100
    assert len(AMBIGUOUS) >= 5
    assert SEED_SIMPLIFIED_TO_JP["语"] == "語" and SEED_SIMPLIFIED_TO_JP["馆"] == "館"
    for k in AMBIGUOUS:
        assert k not in SEED_SIMPLIFIED_TO_JP  # đa nghĩa cấm seed


def test_jis_x0208_probe():
    assert jis.in_jis_x0208("図") and jis.in_jis_x0208("あ") and jis.in_jis_x0208("A")
    assert not jis.in_jis_x0208("简")  # giản thể ngoài X 0208
    assert jis.is_cjk("简") and not jis.is_cjk("A")


def test_five_cleaning_steps():
    assert clean.nfc("é") == "é"
    assert "（" in clean.brackets("(test)") and "［" in clean.brackets("[x]")
    body, notes = clean.stars("★đáp án A★ wählen")
    assert "★" not in body and notes == ["đáp án A"]
    out, mapped, disputed = clean.kanji_audit("汉语图发")
    assert "漢" in out and "語" in out and "図" in out  # seed map
    assert "发" in disputed  # đa nghĩa
    _, spans, bad = clean.furigana_spans("{図書館|としょかん}と{xx} ")
    assert spans[0]["kana"] == "としょかん" and bad == ["{xx}"]


def test_normalize_mcq_ok_and_review():
    items = [{"question": "Q?", "choices": ["a", "b", "c", "d"], "answer": 2, "task": "np-chon"}]
    rows, review = normalize.normalize_mcq(items, "src")
    assert rows[0]["answer"] == "C" and rows[0]["sources"] == ["src"]
    bad, rev = normalize.normalize_mcq(
        [{"question": "Q?", "choices": ["a", "b"], "answer": 0, "task": "np-chon"}], "src")
    assert bad == [] and len(rev) == 1  # thiếu PA → review, cấm bịa


def test_crosscheck_marks_disputed():
    a = {"question": "Q?", "choices": ["a", "b", "c", "d"], "answer": "A",
         "disputed": [], "sources": ["s1"]}
    b = dict(a, answer="B", sources=["s2"])
    out = normalize.crosscheck([a, b])
    assert len(out) == 1 and "lệch nguồn" in out[0]["disputed"]
    assert sorted(out[0]["sources"]) == ["s1", "s2"]


def _stub_http(monkeypatch, text):
    req = types.ModuleType("requests")
    resp = types.SimpleNamespace(status_code=200, text=text,
                                 content=text.encode("utf-8"), encoding="utf-8",
                                 apparent_encoding="utf-8",
                                 raise_for_status=lambda: None)
    req.get = lambda *a, **k: resp
    monkeypatch.setitem(sys.modules, "requests", req)
    tr = types.ModuleType("trafilatura")
    tr.extract = lambda html, **k: text
    monkeypatch.setitem(sys.modules, "trafilatura", tr)


def test_decode_gbk_when_header_lies():
    from n2_ingest.fetch import _decode
    raw = "北京新东方".encode("gbk")
    fake = types.SimpleNamespace(content=raw, encoding="latin-1",
                                 apparent_encoding="gbk", text=raw.decode("latin-1"))
    assert "北京" in _decode(fake)


def test_fetch_mock_domains(corpus, monkeypatch):
    _stub_http(monkeypatch, "x " * 3000)
    allow = fetch.load_allowlist(corpus)
    r = fetch.fetch("https://jp.hjenglish.com/n2/test", allow)
    assert r["host"] == "jp.hjenglish.com"
    with pytest.raises(ValueError, match="ngoài allowlist"):
        fetch.fetch("https://evil.com/x", allow)


def test_cli_dry_run_writes_nothing(corpus, tmp_path, monkeypatch):
    _stub_http(monkeypatch, "x " * 3000)
    import n2_ingest_cli as cli
    before = {p.name for p in (corpus / "01_raw_cn").iterdir()}
    res = cli.collect(corpus, ["jp.hjenglish.com"],
                      ["https://jp.hjenglish.com/n2/test"])
    rows, review, refs, skipped = res
    assert len(rows) == 1 and rows[0]["answer"] == "A"
    assert rows[0]["mapped"]  # 图→図 đã map
    assert len(review) == 2 and len(refs) == 1
    assert {p.name for p in (corpus / "01_raw_cn").iterdir()} == before
    assert not (corpus / "02_cleaned_json").exists()  # dry-run không ghi


def test_export_writes_task_files_and_manifest(corpus, tmp_path):
    from n2_ingest import export as _export
    rows = [{"task": "kanji-doc", "question": "Q?", "choices": ["a", "b", "c", "d"],
             "answer": "A", "explanation": "", "passage": "", "stars_notes": [],
             "furigana": [], "mapped": [], "disputed": ["发"], "sources": ["s1"]}]
    res = _export.export_cleaned(rows, [], tmp_path / "out")
    assert res["rows"] == 1 and res["disputed"] == 1
    mf = (tmp_path / "out" / "manifest.csv").read_text(encoding="utf-8-sig")
    assert "kanji-doc.json,kanji-doc,1" in mf
