"""Unit tests cho ptc_client.py của QBank."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import mcp_server  # noqa: E402
import ptc_client  # noqa: E402


def test_iter_questions_paginates_and_returns_full_items(monkeypatch):
    calls = []

    def fake_api(method, path, params=None, body=None, content_type="application/json"):
        calls.append((method, path, dict(params or {})))
        page = (params or {}).get("page", 0)
        if page == 0:
            return {
                "total": 3,
                "items": [
                    {"id": 1, "code": "C-1", "qtype": "TN", "content": "A" * 400, "options": ["1", "2", "3", "4"]},
                    {"id": 2, "code": "C-2", "qtype": "TN", "content": "B", "options": ["1", "2", "3", "4"]},
                ],
            }
        return {
            "total": 3,
            "items": [
                {"id": 3, "code": "C-3", "qtype": "DT", "content": "これ___ペンです。"},
            ],
        }

    monkeypatch.setattr(mcp_server, "api", fake_api)
    client = ptc_client.QBankClient()
    items = list(client.iter_questions(course_id=1, per=2, full=True))
    assert [x["id"] for x in items] == [1, 2, 3]
    assert len(items[0]["content"]) == 400
    assert len(calls) == 2


def test_create_question_enforces_nhap_and_aivis(monkeypatch):
    captured = {}

    def fake_handler(args):
        captured.update(args)
        return {"ok": True, "id": 99}

    monkeypatch.setitem(mcp_server.TOOL_BY_NAME["create_question"], "handler", fake_handler)
    client = ptc_client.QBankClient()
    res = client.create_question(
        chapter_id=1,
        qtype="TN",
        content="テスト",
        audio_script="[1] こんにちは。",
        audio_engine="voicevox",
    )
    assert res["id"] == 99
    assert captured["status"] == "nhap"
    assert captured["audio_engine"] == "aivis"


def test_audit_question_rules_catches_jlpt_violations():
    q = {
        "id": 10,
        "code": "N5-010",
        "qtype": "DT",
        "content": "日本 語の主語は何ですか。",
        "options": ["は", "は", "を", "に"],
    }
    issues = ptc_client.audit_question_rules(q)
    rules = {it["rule"] for it in issues}
    assert "jp_space" in rules
    assert "linguistic_term" in rules
    assert "dt_blank" in rules

    q_tn = {
        "id": 11,
        "code": "N5-011",
        "qtype": "TN",
        "content": "{漢字|かな}と{壊れ}と山",
        "options": ["A", "A", "B", "C"],
    }
    issues_tn = ptc_client.audit_question_rules(q_tn, allowed_kanji={"漢", "字"})
    rules_tn = {it["rule"] for it in issues_tn}
    assert "ruby_syntax" in rules_tn
    assert "options_invalid" in rules_tn
    assert "scope_kanji" in rules_tn


def test_audit_question_rules_passes_clean_question():
    q = {
        "id": 12,
        "code": "N5-012",
        "qtype": "DT",
        "content": "きょうは駅へ___。",
        "options": ["行きます", "来ます", "見ます", "食べます"],
    }
    assert ptc_client.audit_question_rules(q) == []


def test_audit_question_rules_catches_extended_qc_rules():
    q_leak = {
        "qtype": "TN",
        "task": "kanji-doc",
        "content": "**重要**な<u>{約束|やくそく}</u>",
        "options": ["A. やくそく", "すべて正しい", "やくそく", "やくそく"],
    }
    rules = {it["rule"] for it in ptc_client.audit_question_rules(q_leak)}
    assert "markdown_bold" in rules
    assert "kanji_doc_leak" in rules
    assert "option_prefix" in rules
    assert "position_dependent_option" in rules

    q_tfng = {
        "qtype": "TN",
        "task": "doc-tfng",
        "content": "本文の内容と合っているものを選びなさい。",
        "options": ["正", "誤", "情報なし", "余分"],
    }
    assert any(it["rule"] == "task_option_count" for it in ptc_client.audit_question_rules(q_tfng))

    q_ds = {
        "qtype": "DS",
        "task": "np-dungsai",
        "content": "次の文は正しいですか。(Đ/S)",
        "options": ["りんごを食べます。"],
        "answer": "XX",
    }
    assert any(it["rule"] == "ds_format" for it in ptc_client.audit_question_rules(q_ds))


def test_create_questions_batch_and_listening_bridge(monkeypatch):
    import ptc_listening_bridge as bridge

    calls = []

    def fake_create(args):
        calls.append(args)
        return {"ok": True, "id": 100 + len(calls), "code": f"C-{len(calls)}"}

    monkeypatch.setitem(mcp_server.TOOL_BY_NAME["create_question"], "handler", fake_create)
    qb = ptc_client.QBankClient()
    res = qb.create_questions_batch([
        {"chapter_id": 1, "qtype": "TN", "content": "Q1", "audio_script": "[1] A", "audio_engine": "voicevox"},
        {"chapter_id": 1, "qtype": "TN", "content": "Q2"},
    ])
    assert len(res["created"]) == 2
    assert res["errors"] == []
    assert calls[0]["audio_engine"] == "aivis"
    assert calls[0]["status"] == "nhap"

    assert bridge.qbank_ruby_to_textts("{駅|えき}へ{行|い}きます。") == "駅{えき}へ行{い}きます。"
    assert bridge.textts_ruby_to_qbank("駅{えき}へ行{い}きます。") == "{駅|えき}へ{行|い}きます。"


def test_auto_fix_safe_and_balance_batch_answers():
    raw = {
        "qtype": "TN",
        "task": "np-chon",
        "content": "**重要**な日 本 語",
        "options": ["A. い く", "B. くる", "C. みる", "D. たべる"],
        "answer": "A",
    }
    fixed = ptc_client.auto_fix_safe(raw)
    assert fixed["content"] == "<u>重要</u>な日本語"
    assert fixed["options"] == ["いく", "くる", "みる", "たべる"]

    batch = [
        {"qtype": "TN", "task": "np-chon", "content": f"Q{i}", "options": ["A1", "B1", "C1", "D1"], "answer": "A"}
        for i in range(4)
    ]
    batch.append({"qtype": "TN", "task": "doc-tfng", "content": "TFNG", "options": ["正", "誤", "情報なし"], "answer": "A"})
    balanced = ptc_client.balance_batch_answers(batch, seed=1)
    assert [x["answer"] for x in balanced[:4]] == ["A", "B", "C", "D"]
    assert balanced[4]["answer"] == "A"
    for item in balanced[:4]:
        idx = ord(item["answer"]) - ord("A")
        assert item["options"][idx] == "A1"


def test_extended_audit_and_delta_audit(tmp_path, monkeypatch):
    q_bad = {
        "qtype": "TN",
        "task": "np-sapxep",
        "content": "＿＿＿ ＿＿＿ ＿＿＿ ＿＿＿",
        "options": ["とても長い正しい答えの文章です", "短い", "短い2", "短い3"],
        "answer": "A",
    }
    rules = {i["rule"] for i in ptc_client.audit_question_rules(q_bad)}
    assert "sapxep_missing_star" in rules
    assert "answer_length_outlier" in rules

    q_doc = {"qtype": "TN", "task": "doc-noidung", "content": "Q", "options": ["1", "2", "3", "4"], "passage": ""}
    assert any(i["rule"] == "cross_check_links" for i in ptc_client.audit_question_rules(q_doc, check_links=True))

    pages = [
        {"id": 1, "code": "Q1", "qtype": "TN", "task": "np-chon", "status": "da_duyet", "content": "きれいな花", "options": ["1", "2", "3", "4"], "answer": "A"},
        {"id": 2, "code": "Q2", "qtype": "TN", "task": "np-chon", "status": "nhap", "content": "日本 語", "options": ["1", "2", "3", "4"], "answer": "A"},
    ]
    monkeypatch.setattr(ptc_client.QBankClient, "iter_questions", lambda self, **kw: iter(pages))
    snap = tmp_path / "audit_snap.json"
    r1 = ptc_client.audit_bank_delta(ptc_client.QBankClient(), snap)
    assert r1["scanned"] == 2 and r1["skipped_unchanged"] == 0 and r1["audited"] == 2 and r1["flagged_count"] == 1

    r2 = ptc_client.audit_bank_delta(ptc_client.QBankClient(), snap)
    assert r2["scanned"] == 2 and r2["skipped_unchanged"] == 1 and r2["audited"] == 1


def test_auto_heal_readings_and_scope_ingest(monkeypatch):
    import ptc_listening_bridge as bridge
    import ptc_scope_ingest as ingest

    script = "[0] 駅{えき}へ。\n[1] 毎日{まいにち}行{い}きます。"
    qc = {"suspicious": [{"id": "L2", "score": 0.65, "heard": "まいにちいきます"}]}
    healed = bridge.auto_heal_readings(script, qc, apply=False)
    assert healed["suspicious_count"] == 1
    words = {c["word"] for c in healed["candidates"]}
    assert "毎日" in words and "行" in words

    seen = {}
    monkeypatch.setitem(mcp_server.TOOL_BY_NAME["import_chapter_scopes"], "handler", lambda a: seen.update(a) or {"ok": True})
    ingest.ingest_chapter_scopes(1, [{"code": "B01", "jlpt_level": "N5", "grammar_points": ["は/です"]}])
    assert seen["dry_run"] is True and seen["textbook_id"] == 1



def test_audit_forbidden_phrase_and_ruby_sync_strict():
    q = {"qtype": "TN", "task": "np-chon", "content": "{駅|えき}の学校はどこですか。なぜですか。",
         "options": ["{右|みぎ}", "{左|ひだり}", "{前|まえ}", "後ろ"], "answer": "A"}
    rules = {i["rule"] for i in ptc_client.audit_question_rules(q, require_ruby_sync=True)}
    assert "linguistic_term" in rules and "furigana_sync" in rules


def test_audit_kanji_doc_target_exempt_from_ruby_sync():
    q = {"qtype": "TN", "task": "kanji-doc", "content": "{駅|えき}の<u>近く</u>に{銀行|ぎんこう}があります。",
         "options": ["ちかく", "とおく", "ちがく", "ちかい"], "answer": "A"}
    rules = {i["rule"] for i in ptc_client.audit_question_rules(q, require_ruby_sync=True)}
    assert "furigana_sync" not in rules


def test_balance_batch_answers_lock_tasks():
    q = {"qtype": "TN", "task": "np-sapxep", "content": "＿＿＿ ＿＿＿ ★ ＿＿＿",
         "options": ["あ", "い", "う", "え"], "answer": "C"}
    out = ptc_client.balance_batch_answers([q], lock_tasks=("np-sapxep",))
    assert out[0]["options"] == q["options"] and out[0]["answer"] == "C"


def test_infer_course_code_and_bracket_kanji_doc():
    assert ptc_client.infer_course_code("MN1", "B08") == "TN1"
    assert ptc_client.infer_course_code("MN2", "B26") == "TN2"
    assert ptc_client.infer_course_code("MN2", "B37") == "TN3"
    assert ptc_client.infer_course_code("TRY3", "TRY312") == "TN4"
    assert ptc_client.infer_course_code("TRY3", "TRY313") == "TN5"
    assert ptc_client.infer_course_code("TG3", "B06") == "TN4"
    assert ptc_client.infer_course_code("TG3", "B07") == "TN5"
    assert ptc_client.infer_course_code("KJN3", "SM03") == "TN4"
    assert ptc_client.infer_course_code("KJN3", "SM04") == "TN5"

    q_ok = {"qtype": "TN", "task": "kanji-doc", "content": "{雨|あめ}で【外出】をやめた。",
            "options": ["がいしゅつ", "がいしゅう", "げしゅつ", "がいじゅつ"], "answer": "A"}
    assert {i["rule"] for i in ptc_client.audit_question_rules(q_ok, require_ruby_sync=True)} == set()

    q_leak = {"qtype": "TN", "task": "kanji-doc", "content": "{雨|あめ}で【{外出|がいしゅつ}】をやめた。",
              "options": ["がいしゅつ", "がいしゅう", "げしゅつ", "がいじゅつ"], "answer": "A"}
    assert "kanji_doc_leak" in {i["rule"] for i in ptc_client.audit_question_rules(q_leak, require_ruby_sync=True)}


def test_validate_listening_item_and_cross_import():
    import ptc_listening_bridge as bridge

    # Nạp đồng thời QBankClient và TexttsClient không bị xung đột sys.modules["mcp_server"].
    # Chỉ chạy khi máy có textts (đường dẫn mặc định hoặc biến TEXTTS_TOOLS_DIR).
    if (bridge._TEXTTS_TOOLS_DIR / "ptc_client.py").exists():
        TexttsClient = bridge._load_textts_client_cls()
        assert TexttsClient is not None

    bad_sokuji = {
        "task": "nghe-sokuji",
        "options": ["1", "2", "3", "4"],
        "answer": "D",
        "script": "[1] こんにちは。\n[2] こんにちは　元気ですか。",
    }
    errs = bridge.validate_listening_item(bad_sokuji)
    assert any("3 lựa chọn" in e for e in errs)
    assert any("vai dẫn '[0] '" in e for e in errs)
    assert any("dấu cách tách từ" in e for e in errs)

    good_sokuji = {
        "task": "nghe-sokuji",
        "options": ["ええ、ぜひ。", "はい、そうです。", "いいえ、ちがいます。"],
        "answer": "A",
        "script": "[0] いちばんいいへんじはどれですか。\n[pause=600]\n[1] {写真|しゃしん}を{見|み}ますか。\n[0] 1。ええ、ぜひ。",
    }
    assert bridge.validate_listening_item(good_sokuji) == []


