"""PR-R1: hợp đồng mã chương, migration cột mới, chặn fail-open và bảo mật repo PUBLIC."""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

import pytest  # noqa: E402

import app  # noqa: E402
import db  # noqa: E402
import runtime  # noqa: E402
from chapter_code import normalize_chapter_code  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# --- 1. Chuẩn hoá mã chương -------------------------------------------------

def test_normalize_accepts_api_name():
    assert normalize_chapter_code({"chapter_code": " kj51 "}) == "KJ51"


def test_normalize_accepts_db_name():
    """Payload chỉ có 'code' (tên cột CSDL) phải cho ra đúng mã, không rỗng."""
    assert normalize_chapter_code({"code": "KJ51"}) == "KJ51"


def test_normalize_prefers_chapter_code_when_both_present():
    assert normalize_chapter_code({"chapter_code": "B02", "code": "B01"}) == "B02"


@pytest.mark.parametrize("payload", [{}, {"chapter_code": "  "}, {"code": None}, None])
def test_normalize_missing_is_empty_by_default(payload):
    assert normalize_chapter_code(payload) == ""


@pytest.mark.parametrize("payload", [{}, {"chapter_code": "   "}, None])
def test_normalize_missing_strict_raises(payload):
    with pytest.raises(ValueError):
        normalize_chapter_code(payload, strict=True)


def test_scope_ingest_uses_shared_normalizer():
    """ptc_scope_ingest không còn tự ghép 'chapter_code or code' riêng."""
    with open(os.path.join(REPO, "ptc_scope_ingest.py"), encoding="utf-8") as f:
        src = f.read()
    assert "normalize_chapter_code(it)" in src
    assert 'it.get("chapter_code") or it.get("code")' not in src


# --- 2. Migration jlpt_level / section idempotent ---------------------------

def _columns(db_path, table="questions"):
    with sqlite3.connect(db_path) as conn:
        return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def test_ensure_column_is_idempotent(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE questions(id INTEGER PRIMARY KEY)")
    monkeypatch.setattr(runtime, "DB_PATH", str(db))

    assert app.ensure_column("questions", "jlpt_level", "TEXT NOT NULL DEFAULT ''") is True
    assert app.ensure_column("questions", "jlpt_level", "TEXT NOT NULL DEFAULT ''") is False
    assert app.ensure_column("questions", "section", "TEXT NOT NULL DEFAULT ''") is True
    cols = _columns(str(db))
    assert cols.count("jlpt_level") == 1 and cols.count("section") == 1


def test_app_declares_new_columns():
    with open(os.path.join(REPO, "app.py"), encoding="utf-8") as f:
        src = f.read()
    assert 'ensure_column("questions", "jlpt_level"' in src
    assert 'ensure_column("questions", "section"' in src


# --- 3. Chặn fail-open + bảo mật repo PUBLIC --------------------------------

def test_root_gitignore_covers_artifacts():
    path = os.path.join(os.path.dirname(REPO), ".gitignore")
    assert os.path.isfile(path), "thiếu .gitignore gốc"
    with open(path, encoding="utf-8") as f:
        body = f.read()
    for pattern in ("*.db", "__pycache__/", "build/", ".env", "client_secret*.json"):
        assert pattern in body, pattern


def test_pre_commit_never_fails_open():
    path = os.path.join(os.path.dirname(REPO), ".githooks", "pre-commit")
    with open(path, encoding="utf-8") as f:
        body = f.read()
    assert "|| exit 0" not in body
    assert "exit 1" in body
    assert 'if [ ! -d "$QB" ]' in body


def test_security_policy_present():
    path = os.path.join(os.path.dirname(REPO), "SECURITY.md")
    assert os.path.isfile(path)


def test_workflow_declares_minimal_permissions():
    path = os.path.join(os.path.dirname(REPO), ".github", "workflows", "qbank-exe.yml")
    with open(path, encoding="utf-8") as f:
        body = f.read()
    assert "permissions:" in body
    assert "contents: read" in body
