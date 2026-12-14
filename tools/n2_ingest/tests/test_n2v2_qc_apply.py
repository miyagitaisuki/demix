"""PR-N2v2: QC 02_cleaned_json/ → qbank.db (synthetic, không chạm DB thật)."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from n2_ingest import qc_apply  # noqa: E402


def _row(**kw):
    base = {"task": "kanji-doc", "question": "問?",
            "choices": ["a", "b", "c", "d"], "answer": "A",
            "explanation": "", "passage": "", "stars_notes": [],
            "furigana": [], "mapped": [], "disputed": [], "sources": ["local:t"]}
    base.update(kw)
    return base


def test_load_cleaned_reads_20_tasks(tmp_path):
    out = tmp_path / "02_cleaned_json"
    out.mkdir()
    rows = [{"task": "kanji-doc", "question": "Q?", "choices": ["a", "b", "c", "d"],
             "answer": "A", "sources": ["s"]}]
    (out / "kanji-doc.json").write_text(json.dumps(rows), encoding="utf-8")
    (out / "np-chon.json").write_text(json.dumps([]), encoding="utf-8")
    got = qc_apply.load_cleaned(out)
    assert len(got) == 1 and got[0]["task"] == "kanji-doc"


def test_load_cleaned_missing_dir_returns_empty(tmp_path):
    assert qc_apply.load_cleaned(tmp_path / "nope") == []


def test_qc_rejects_disputed_and_html_and_bad_answer():
    p = qc_apply.build_payload(_row(), chapter_id=1)
    ok, why = qc_apply.qc_one(_row(disputed=["lệch nguồn"]), p,
                               audit_fn=lambda q, **k: [], score_fn=lambda q: {"final_score": 90},
                               db_keys=set(), batch_keys=set())
    assert not ok and any("disputed" in w for w in why)

    bad = _row(question="Q<p> rác", choices=["a", "b", "c", "d"])
    ok, why = qc_apply.qc_one(bad, qc_apply.build_payload(bad, 1),
                               audit_fn=lambda q, **k: [], score_fn=lambda q: {"final_score": 90},
                               db_keys=set(), batch_keys=set())
    assert not ok and any("HTML" in w for w in why)

    bad2 = _row(answer="Z")
    ok, _ = qc_apply.qc_one(bad2, qc_apply.build_payload(bad2, 1),
                            audit_fn=lambda q, **k: [], score_fn=lambda q: {"final_score": 90},
                            db_keys=set(), batch_keys=set())
    assert not ok


def test_qc_audit_errors_and_veto_block():
    p = qc_apply.build_payload(_row(), 1)
    ok, why = qc_apply.qc_one(
        _row(), p,
        audit_fn=lambda q, **k: [{"rule": "ruby_syntax", "severity": "error", "message": "ruby hỏng"}],
        score_fn=lambda q: {"final_score": 90}, db_keys=set(), batch_keys=set())
    assert not ok and any("audit" in w for w in why)

    ok, why = qc_apply.qc_one(
        _row(), p, audit_fn=lambda q, **k: [],
        score_fn=lambda q: {"final_score": 40}, db_keys=set(), batch_keys=set())
    assert not ok and any("veto" in w for w in why)


def test_canonical_key_ignores_option_order():
    p1 = qc_apply.build_payload(_row(question="問?", choices=["a", "b", "c", "d"]), 1)
    p2 = dict(p1, options=["d", "c", "b", "a"], answer="D",
              content="問?\nD. d\nC. c\nB. b\nA. a")
    assert qc_apply.canonical_key(p1["content"], p1["options"]) == \
        qc_apply.canonical_key(p2["content"], p2["options"])


def test_qc_catches_shuffled_twin_in_db():
    r = _row(question="問?", choices=["a", "b", "c", "d"])
    p = qc_apply.build_payload(r, 1)
    twin = qc_apply.canonical_key("問?\nB. b\nA. a\nD. d\nC. c",
                                        ["b", "a", "d", "c"])
    ok, why = qc_apply.qc_one(r, p, audit_fn=lambda q, **k: [],
                               score_fn=lambda q: {"final_score": 90},
                               db_keys={twin}, batch_keys=set())
    assert not ok and any("trùng y hệt kho" in w for w in why)


def test_qc_exact_and_near_dup_block():
    r = _row(question="同じ文です123456789", choices=["a1", "b1", "c1", "d1"])
    p = qc_apply.build_payload(r, 1)
    ok, why = qc_apply.qc_one(r, p, audit_fn=lambda q, **k: [],
                               score_fn=lambda q: {"final_score": 90},
                               db_keys=set(), batch_keys={"x"})
    # batch_keys khác key → vẫn đạt (không chặn nhầm)
    assert ok
    k = qc_apply.canonical_key(p["content"], p["options"])
    ok, why = qc_apply.qc_one(r, p, audit_fn=lambda q, **k: [],
                               score_fn=lambda q: {"final_score": 90},
                               db_keys={k}, batch_keys=set())
    assert not ok and any("trùng y hệt" in w for w in why)


def test_qc_listening_needs_transcript():
    r = _row(task="nghe-kadai")
    ok, why = qc_apply.qc_one(r, qc_apply.build_payload(r, 1),
                               audit_fn=lambda q, **k: [],
                               score_fn=lambda q: {"final_score": 90},
                               db_keys=set(), batch_keys=set())
    assert not ok and any("nghe" in w for w in why)


def test_run_dry_run_without_db(tmp_path):
    out = tmp_path / "02_cleaned_json"
    out.mkdir()
    rows = [_row(question="問1", choices=["a", "b", "c", "d"], task="kanji-doc"),
            _row(question="問2", choices=["a"], answer="A", task="kanji-doc"),  # thiếu PA → review
            _row(question="問3", choices=["a", "b", "c", "d"], task="nghe-kadai")]  # thiếu transcript → review
    (out / "kanji-doc.json").write_text(
        json.dumps([r for r in rows if r["task"] == "kanji-doc"][:2]), encoding="utf-8")
    (out / "nghe-kadai.json").write_text(
        json.dumps([r for r in rows if r["task"] == "nghe-kadai"]), encoding="utf-8")
    res = qc_apply.run(out, None, "Try N2", "N2V2-TEST", apply=False)
    assert res["mode"] == "dry-run" and res["rows"] == 3
    assert res["accepted"] == 1 and res["review"] == 2
    assert res["inserted"] == []


def test_apply_with_nothing_accepted_writes_nothing(tmp_path):
    out = tmp_path / "02_cleaned_json"
    out.mkdir()
    fake_db = tmp_path / "qbank.db"
    fake_db.write_bytes(b"")
    res = qc_apply.run(out, str(fake_db), "Try N2", "N2V2-TEST", apply=True)
    assert res["mode"].startswith("apply (không")
    assert res["backup"] is None and res["inserted"] == []


def test_balance_locks_np_sapxep():
    items = [{"task": "np-sapxep", "qtype": "TN", "content": "c",
              "options": ["a", "b", "c", "d"], "answer": "A"},
             {"task": "np-chon", "qtype": "TN", "content": "c",
              "options": ["a", "b", "c", "d"], "answer": "A"}]
    try:
        from ptc_client import balance_batch_answers  # type: ignore  # noqa: E402
    except ImportError:
        return  # môi trường thiếu qbank đầy đủ → bỏ qua, run() đã có fallback
    out = balance_batch_answers(items, lock_tasks=("np-sapxep",))
    assert out[0]["answer"] == "A" and out[0]["options"] == ["a", "b", "c", "d"]
