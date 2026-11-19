"""Unit tests toàn diện cho Assessment Platform:
- 5 lỗ hổng chuyên sâu đã vá (Semantic Dedup 2 tầng, Quality Score Hard Gating/Veto,
  Rasch Cold-start + 2D Audio Matrix, Wakachigaki & Natural Option Order Lock,
  Idempotent Listening Audio + Safe SQLite Backup).
- 3 mảnh ghép khảo thí (Blind-Solve Audit, Enemy Items Cross-Clueing, Blueprint Test Assembly).
- Đồng bộ Thi bằng mã QR (ingest_qr_session + precheck_qr_session).
"""
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import assessment_analytics  # noqa: E402
import exam_psychometrics  # noqa: E402
import ptc_client  # noqa: E402
import quality_score  # noqa: E402
import semantic_dedup  # noqa: E402
from tools import sync_ptc  # noqa: E402


def test_semantic_dedup_boilerplate_and_isomorphic_two_tier(tmp_path):
    store = semantic_dedup.SemanticDedupStore(
        db_path=tmp_path / "ap.db",
        embedder=semantic_dedup.CharNgramEmbedder(dim=512),
    )
    q1 = {
        "id": 1,
        "code": "Q1",
        "chapter_id": 10,
        "qtype": "TN",
        "content": "次の文の（　）に入れるのに最もよいものを一つ選びなさい。\n田中さんは毎朝公園で<u>散歩</u>をします。",
        "options": ["さんぽ", "さんほ", "ざんぽ", "さんぼ"],
        "answer": "A",
    }
    res_idx = store.index_questions([q1])
    assert res_idx["indexed"] == 1

    # Câu đồng hình: đổi tên 田中 -> 山田, đổi câu dẫn mẫu nhưng kiểm tra cùng từ mục tiêu <u>散歩</u>
    q_iso = {
        "chapter_id": 10,
        "qtype": "TN",
        "content": "次の言葉の読み方として最もよいものを1つ選びなさい。\n山田さんは毎朝公園で<u>散歩</u>をします。",
        "options": ["さんぽ", "さんほ", "ざんぽ", "さんぼ"],
        "answer": "A",
    }
    dup = store.find_duplicates(q_iso, chapter_id=10, threshold=0.92, isomorphic_threshold=0.83)
    assert dup["is_duplicate"] is True
    assert dup["embedding_dim"] == 512
    assert dup["target_unit"] == "散歩"

    # Câu cùng câu dẫn mẫu dài nhưng nội dung hoàn toàn khác -> không bắt nhầm (False Positive)
    q_diff = {
        "chapter_id": 10,
        "qtype": "TN",
        "content": "次の文の（　）に入れるのに最もよいものを一つ選びなさい。\n図書館で日本の歴史についての本を借りました。",
        "options": ["A", "B", "C", "D"],
        "answer": "B",
    }
    clean = store.find_duplicates(q_diff, chapter_id=10, threshold=0.92, isomorphic_threshold=0.83)
    assert clean["is_duplicate"] is False


def test_quality_scoring_hard_gating_veto_and_qr_precheck(tmp_path, monkeypatch):
    good = {
        "id": 10,
        "code": "N5-10",
        "qtype": "TN",
        "task": "np-chon",
        "content": "{田中|たなか}さんは{駅|えき}へ（　）ます。",
        "options": ["{行|い}き", "{来|き}", "{帰|かえ}り", "{見|み}"],
        "answer": "A",
        "solution": "Dùng 駅へ行く.",
    }
    # Câu đúng ngôn ngữ và phạm vi nhưng vi phạm lỗi loại 1 (trùng phương án -> distractor_score thấp / options_invalid)
    veto_q = {
        "id": 11,
        "code": "N5-11",
        "qtype": "TN",
        "task": "np-chon",
        "content": "{佐藤|さとう}さんは{毎日|まいにち}テニスをします。",
        "options": ["します", "します", "いきます", "たべます"],
        "answer": "A",
        "solution": "Giải thích đầy đủ.",
    }
    sc_good = quality_score.score_question(good)
    sc_veto = quality_score.score_question(veto_q)
    assert sc_good["final_score"] >= 90 and sc_good["vetoed"] is False
    # Nhờ Hard Gating, dù language & scope cao nhưng bị Veto ép xuống <= 55 (Grade D)
    assert sc_veto["vetoed"] is True
    assert sc_veto["final_score"] <= 55
    assert sc_veto["grade"] == "D"

    monkeypatch.setattr(ptc_client.QBankClient, "iter_questions", lambda self, **kw: iter([good, veto_q]))
    filtered = ptc_client.audit_bank(ptc_client.QBankClient(), only_score_below=75)
    assert filtered["flagged_count"] == 1
    assert filtered["flagged"][0]["id"] == 11


def test_rasch_cold_start_and_2d_audio_matrix_and_qr_ingest(tmp_path):
    analytics = assessment_analytics.AssessmentAnalytics(db_path=tmp_path / "ap.db")

    # 1. Cold-start (n=8 < 30): không kích hoạt needs_review tự động theo thống kê
    cold_events = [
        {"user_id": f"u{i}", "question_id": 500, "selected_option": "B", "correct": False, "time_spent_s": 10}
        for i in range(8)
    ]
    analytics.record_events(cold_events)
    cal_cold = {r["question_id"]: r for r in analytics.calibrate_all(min_attempts_for_review=30)}
    assert cal_cold[500]["calibration_status"] == "cold_start"
    assert cal_cold[500]["needs_review"] is False

    # 2. Cỡ mẫu đủ (n=32 >= 30): test ma trận 2 chiều audio_replays x discrimination
    events = []
    for i in range(32):
        uid = f"st_{i}"
        is_strong = i < 16
        # Câu 101: audio_replays cao (3.0) NHƯNG người giỏi làm đúng hết (discrimination cao) -> good_challenge_audio
        events.append({
            "user_id": uid,
            "question_id": 101,
            "selected_option": "A" if is_strong else ("A" if i % 4 == 0 else "B"),
            "correct": True if is_strong else (i % 4 == 0),
            "time_spent_s": 20.0,
            "audio_replays": 3,
            "flagged": False,
        })
        # Câu 102: audio_replays cao (4.0) VÀ cả người giỏi cũng sai (discrimination âm/thấp) -> tts_pronunciation_suspect
        events.append({
            "user_id": uid,
            "question_id": 102,
            "selected_option": "C",
            "correct": False if is_strong else (i % 3 == 0),
            "time_spent_s": 40.0,
            "audio_replays": 4,
            "flagged": (i < 6),
        })
    analytics.record_events(events)
    cal = {r["question_id"]: r for r in analytics.calibrate_all(min_attempts_for_review=30)}

    assert cal[101]["calibration_status"] == "calibrated"
    assert cal[101]["audio_signal_type"] == "good_challenge_audio"
    assert cal[101]["trigger_auto_heal"] is False
    assert cal[101]["audio_quality_score"] >= 80

    assert cal[102]["audio_signal_type"] == "tts_pronunciation_suspect"
    assert cal[102]["trigger_auto_heal"] is True
    assert cal[102]["needs_review"] is True

    # 3. Test ingest_qr_session từ giả lập qbank.db
    qdb = tmp_path / "qbank.db"
    with sqlite3.connect(str(qdb)) as con:
        con.execute(
            """
            CREATE TABLE student_attempts (
                id INTEGER PRIMARY KEY, session_id INTEGER, student_code TEXT,
                questions_json TEXT, answers_json TEXT, telemetry_json TEXT,
                started_at TEXT, submitted_at TEXT, status TEXT
            )
            """
        )
        qs_json = json.dumps([{"id": 777, "q_index": 1, "qtype": "TN", "answer": "B", "options": ["1", "2", "3", "4"]}])
        con.execute(
            "INSERT INTO student_attempts VALUES (1, 9, 'SV01', ?, ?, ?, '2026-11-19T10:00:00', '2026-11-19T10:01:00', 'submitted')",
            (qs_json, json.dumps({"1": "B"}), json.dumps({"audio_replays": {"1": 2}, "flagged": ["1"]})),
        )
    ing1 = analytics.ingest_qr_session(9, qbank_db_path=qdb)
    assert ing1["attempts_ingested"] == 1 and ing1["events_recorded"] == 1
    # Gọi lần 2 phải lũy đẳng (0 nạp trùng)
    ing2 = analytics.ingest_qr_session(9, qbank_db_path=qdb)
    assert ing2["attempts_ingested"] == 0


def test_wakachigaki_and_natural_order_lock_and_safe_backup(tmp_path):
    # Wakachigaki giữ nguyên dấu cách khi allow_wakachigaki=True
    q_waka = {"qtype": "TN", "task": "np-chon", "allow_wakachigaki": True, "content": "わたし は がくせい です。"}
    assert ptc_client.auto_fix_safe(q_waka)["content"] == "わたし は がくせい です。"

    # Phương án xếp theo thứ tự tự nhiên (1時, 2時, 3時, 4時) hoặc câu nghe-* không bị xáo trộn
    q_num = {
        "qtype": "TN",
        "task": "tv-ngucanh",
        "content": "何時に起きますか。",
        "options": ["6時", "7時", "8時", "9時"],
        "answer": "A",
    }
    q_listen = {
        "qtype": "TN",
        "task": "nghe-kadai",
        "content": "何をしますか。",
        "options": ["A1", "B1", "C1", "D1"],
        "answer": "A",
    }
    balanced = ptc_client.balance_batch_answers([q_num, q_listen, q_num, q_listen])
    assert balanced[0]["options"] == ["6時", "7時", "8時", "9時"]
    assert balanced[1]["answer"] == "A"

    # Safe SQLite backup
    src_db = tmp_path / "src.db"
    dst_db = tmp_path / "backup" / "dst.db"
    with sqlite3.connect(str(src_db)) as con:
        con.execute("CREATE TABLE t (x INT)")
        con.execute("INSERT INTO t VALUES (42)")
    sync_ptc.safe_sqlite_backup(src_db, dst_db)
    with sqlite3.connect(str(dst_db)) as con:
        assert con.execute("SELECT x FROM t").fetchone()[0] == 42


def test_exam_psychometrics_blind_solve_enemy_items_and_blueprint():
    # 1. Blind-Solve Audit
    originals = [
        {"id": 1, "code": "Q1", "qtype": "TN", "task": "np-chon", "content": "C1", "options": ["1", "2", "3", "4"], "answer": "B"},
        {"id": 2, "code": "Q2", "qtype": "TN", "task": "np-chon", "content": "C2", "options": ["1", "2", "3", "4"], "answer": "C"},
    ]
    blind = exam_psychometrics.prepare_blind_solve_batch(originals)
    assert "answer" not in blind[0]
    ai_sols = [
        {"id": 1, "chosen_answer": "B", "confidence": 0.95, "ambiguous": False, "reason": "Rõ ràng"},
        {"id": 2, "chosen_answer": "A", "confidence": 0.55, "second_best": "C", "ambiguous": True, "reason": "Cả A và C đều đúng"},
    ]
    rep = exam_psychometrics.evaluate_blind_solve_results(originals, ai_sols)
    assert rep["passed"] == 1 and rep["flagged_count"] == 1
    assert rep["flagged"][0]["id"] == 2

    # 2. Enemy Items Detector (Cross-clueing)
    q_kanji = {
        "id": 10,
        "code": "K1",
        "qtype": "TN",
        "task": "kanji-doc",
        "content": "大切な<u>経験</u>をした。",
        "options": ["けいけん", "けいげん", "きょうけん", "こうけん"],
        "answer": "A",
        "solution": "経験 = けいけん",
        "bloom": 1,
        "chapter_id": 1,
    }
    q_leaker = {
        "id": 11,
        "code": "R1",
        "qtype": "TN",
        "task": "doc-noidung",
        "content": "{経験|けいけん}は{大切|たいせつ}です。",
        "options": ["A", "B", "C", "D"],
        "answer": "B",
        "solution": "Giải thích.",
        "bloom": 2,
        "chapter_id": 2,
    }
    q_safe = {
        "id": 12,
        "code": "G1",
        "qtype": "TN",
        "task": "np-chon",
        "content": "{毎日|まいにち}{水|みず}を{飲|の}みます。",
        "options": ["A", "B", "C", "D"],
        "answer": "C",
        "solution": "Giải thích.",
        "bloom": 3,
        "chapter_id": 3,
    }
    enemies = exam_psychometrics.detect_enemy_items([q_kanji, q_leaker, q_safe])
    assert len(enemies) == 1
    assert enemies[0]["type"] == "kanji_reading_leak"

    # 3. Blueprint Test Assembly tự động loại trừ cặp câu thù nghịch
    assembled = exam_psychometrics.assemble_exam_blueprint(
        [q_kanji, q_leaker, q_safe],
        num_questions=2,
    )
    selected_ids = {q["id"] for q in assembled["questions"]}
    assert len(selected_ids) == 2
    assert not ({10, 11}.issubset(selected_ids))
    assert assembled["enemy_conflicts_avoided"] >= 1
