"""Kiểm thử tab & API audit cơ học (không dùng AI) trong QBank."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app  # noqa: E402
import stats  # noqa: E402
import db  # noqa: E402
import runtime  # noqa: E402


@pytest.fixture
def bank(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "DB_PATH", str(tmp_path / "data" / "qbank.db"))
    monkeypatch.setattr(runtime, "TPL_DIR", str(tmp_path / "tpl"))
    monkeypatch.setattr(stats, "BACKUP_DIR", str(tmp_path / "data" / "backup"))
    os.makedirs(tmp_path / "data")
    app.init_storage()
    c1 = app.ensure_chapter(["Tiếng Nhật 1"], "Minna 1", "B01", "Bài 1")

    # 1. Câu chuẩn không lỗi
    app.insert_q(app.clean_question({
        "chapter_id": c1,
        "bloom": 1,
        "qtype": "TN",
        "task": "np-chon",
        "status": "da_duyet",
        "content": "{田中|たなか}さんは{会社員|かいしゃいん}です。",
        "options": ["はい", "いいえ", "そう", "だれ"],
        "answer": "A",
        "solution": "Câu chuẩn",
    }))

    # 2. Câu lỗi nặng: dùng thuật ngữ ngôn ngữ học cấm + markdown bold
    app.insert_q(app.clean_question({
        "chapter_id": c1,
        "bloom": 2,
        "qtype": "TN",
        "task": "np-chon",
        "status": "da_duyet",
        "content": "**主語**はどれですか。",
        "options": ["田中さん", "山田さん", "木村さん", "佐藤さん"],
        "answer": "A",
    }))

    # 3. Câu nghe thiếu audio (check_links)
    app.insert_q(app.clean_question({
        "chapter_id": c1,
        "bloom": 2,
        "qtype": "TN",
        "task": "nghe-kadai",
        "status": "nhap",
        "content": "{田中|たなか}さんはどこへ{行|い}きますか。",
        "options": ["{学校|がっこう}", "{病院|びょういん}", "{銀行|ぎんこう}", "{図書館|としょかん}"],
        "answer": "A",
        "transcript": "[0] 問題1",
    }))

    # 4. Câu đã ngưng dùng (mặc định không quét)
    app.insert_q(app.clean_question({
        "chapter_id": c1,
        "bloom": 1,
        "qtype": "TN",
        "task": "np-sapxep",
        "status": "ngung",
        "content": "＿＿＿ ＿＿＿ ＿＿＿ です。",
        "options": ["これ", "は", "本", "の"],
        "answer": "C",
    }))
    return {"c1": c1}


def test_mechanical_audit_filters_errors_and_skips_ngung(bank):
    res = app.mechanical_audit({
        "chapter_id": bank["c1"],
        "only_errors": True,
        "check_links": True,
    })
    assert res["scanned"] == 3  # bỏ qua câu ngung
    assert res["flagged"] == 2
    assert res["error_questions"] == 2
    codes_and_rules = {
        rule["rule"]
        for item in res["items"]
        for rule in item["issues"]
    }
    assert "linguistic_term" in codes_and_rules
    assert "markdown_bold" in codes_and_rules
    assert "cross_check_links" in codes_and_rules


def test_mechanical_audit_can_include_ngung(bank):
    res = app.mechanical_audit({
        "chapter_id": bank["c1"],
        "statuses": ["ngung"],
        "only_errors": True,
    })
    assert res["scanned"] == 1
    assert res["flagged"] == 1
    assert res["items"][0]["issues"][0]["rule"] == "sapxep_missing_star"
