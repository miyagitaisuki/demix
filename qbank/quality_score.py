"""Quality Scoring (0-100 điểm) cho QBank với cơ chế Hard Gating / Veto Power (Đã vá Lỗ hổng 2)."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from ptc_client import (  # noqa: E402
    _RE_KANJI,
    _strip_ruby_tags,
    audit_question_rules,
)

DEFAULT_DB_PATH = _HERE / "data" / "assessment_platform.db"
DEFAULT_QBANK_DB_PATH = _HERE / "data" / "qbank.db"

# Các lỗi loại 1 (Critical Veto): vi phạm 1 lỗi là ép trần điểm xuống tối đa 55 (Grade D)
VETO_ERROR_RULES = frozenset({
    "kanji_doc_leak",
    "linguistic_term",
    "options_invalid",
    "task_option_count",
    "dt_blank",
    "ds_format",
    "cross_check_links",
    "ruby_syntax",
    "position_dependent_option",
    "sapxep_missing_star",
})


def score_question(
    question: dict[str, Any],
    *,
    allowed_kanji: set[str] | None = None,
    require_ruby_sync: bool = False,
    check_links: bool = False,
) -> dict[str, Any]:
    """Chấm điểm chất lượng câu hỏi theo thang 0-100 kèm cơ chế Hard Gating (Veto Power).

    Trọng số cơ sở:
    - ``rule_score``: 35%
    - ``language_score``: 25%
    - ``distractor_score``: 25%
    - ``scope_score``: 15%

    Hard Gating (Quyền phủ quyết):
    - Nếu có bất kỳ lỗi loại 1 (``VETO_ERROR_RULES``), hoặc ``distractor_score < 60``,
      hoặc ``rule_score < 60``, hoặc ``scope_score < 50``:
      -> Ép trần ``final_score <= 55`` và ``grade = "D"`` để không bao giờ lọt qua ``only_score_below=75``.
    """
    issues = audit_question_rules(
        question,
        allowed_kanji=allowed_kanji,
        require_ruby_sync=require_ruby_sync,
        check_links=check_links,
    )

    # 1. Rule Score (35%)
    rule_score = 100
    for it in issues:
        if it["severity"] == "error":
            rule_score -= 30
        elif it["severity"] == "warning":
            rule_score -= 10
    rule_score = max(0, rule_score)

    # 2. Language Score (25%)
    language_score = 100
    for it in issues:
        if it["rule"] in ("jp_space", "linguistic_term", "markdown_bold"):
            language_score -= 30
        elif it["rule"] == "ambiguous_pronoun":
            language_score -= 15
    plain_content = _strip_ruby_tags(str(question.get("content") or ""))
    if len(plain_content.strip()) < 4:
        language_score -= 25
    language_score = max(0, language_score)

    # 3. Distractor Score (25%)
    distractor_score = 100
    for it in issues:
        if it["rule"] in ("options_invalid", "task_option_count", "option_prefix", "position_dependent_option"):
            distractor_score -= 45
        elif it["rule"] == "answer_length_outlier":
            distractor_score -= 20
    qtype = str(question.get("qtype") or "").upper()
    options = question.get("options") or []
    if qtype == "TN" and isinstance(options, list) and len(options) >= 3:
        has_jp = [
            bool(_RE_KANJI.search(_strip_ruby_tags(str(o))) or any("\u3040" <= ch <= "\u30ff" for ch in str(o)))
            for o in options
        ]
        if any(has_jp) and not all(has_jp):
            distractor_score -= 25
    distractor_score = max(0, distractor_score)

    # 4. Scope & Completeness Score (15%)
    scope_score = 100
    for it in issues:
        if it["rule"] in ("scope_kanji", "furigana_sync"):
            scope_score -= 30
        elif it["rule"] == "cross_check_links":
            scope_score -= 55
    if not str(question.get("solution") or "").strip():
        scope_score -= 15
    scope_score = max(0, scope_score)

    raw_score = round(
        0.35 * rule_score + 0.25 * language_score + 0.25 * distractor_score + 0.15 * scope_score
    )

    # Hard Gating (Veto Power)
    veto_reasons: list[str] = []
    for it in issues:
        if it["severity"] == "error" and it["rule"] in VETO_ERROR_RULES:
            veto_reasons.append(f"critical_rule:{it['rule']}")
    if distractor_score < 60:
        veto_reasons.append(f"distractor_score_low:{distractor_score}")
    if rule_score < 60:
        veto_reasons.append(f"rule_score_low:{rule_score}")
    if scope_score < 50:
        veto_reasons.append(f"scope_score_low:{scope_score}")

    vetoed = bool(veto_reasons)
    final_score = min(raw_score, 55) if vetoed else raw_score

    if vetoed or final_score < 60:
        grade = "D"
    elif final_score >= 90:
        grade = "A"
    elif final_score >= 75:
        grade = "B"
    else:
        grade = "C"

    return {
        "question_id": question.get("id"),
        "code": question.get("code"),
        "rule_score": rule_score,
        "language_score": language_score,
        "distractor_score": distractor_score,
        "scope_score": scope_score,
        "raw_score": raw_score,
        "final_score": final_score,
        "grade": grade,
        "vetoed": vetoed,
        "veto_reasons": veto_reasons,
        "issues": issues,
    }


def save_quality_scores(scores: list[dict[str, Any]], db_path: str | Path = DEFAULT_DB_PATH) -> int:
    """Lưu điểm chất lượng vào bảng ``question_quality_scores`` trong SQLite sidecar."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    saved = 0
    with sqlite3.connect(str(path)) as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS question_quality_scores (
                question_id INTEGER PRIMARY KEY,
                code TEXT,
                rule_score INTEGER,
                language_score INTEGER,
                distractor_score INTEGER,
                scope_score INTEGER,
                final_score INTEGER,
                grade TEXT,
                issues_json TEXT,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        for s in scores:
            if s.get("question_id") is None:
                continue
            con.execute(
                """
                INSERT INTO question_quality_scores (
                    question_id, code, rule_score, language_score, distractor_score,
                    scope_score, final_score, grade, issues_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(question_id) DO UPDATE SET
                    code=excluded.code,
                    rule_score=excluded.rule_score,
                    language_score=excluded.language_score,
                    distractor_score=excluded.distractor_score,
                    scope_score=excluded.scope_score,
                    final_score=excluded.final_score,
                    grade=excluded.grade,
                    issues_json=excluded.issues_json,
                    updated_at=CURRENT_TIMESTAMP
                """,
                (
                    int(s["question_id"]),
                    s.get("code"),
                    s["rule_score"],
                    s["language_score"],
                    s["distractor_score"],
                    s["scope_score"],
                    s["final_score"],
                    s["grade"],
                    json.dumps(s.get("issues") or [], ensure_ascii=False),
                ),
            )
            saved += 1
    return saved


def precheck_qr_session(
    session_id: int,
    *,
    qbank_db_path: str | Path = DEFAULT_QBANK_DB_PATH,
    only_score_below: int = 75,
) -> dict[str, Any]:
    """Pre-flight QC toàn bộ câu hỏi thuộc phòng thi QR trước khi phát mã cho sinh viên."""
    db_file = Path(qbank_db_path)
    if not db_file.is_file():
        raise FileNotFoundError(f"Không tìm thấy qbank.db: {db_file}")

    with sqlite3.connect(str(db_file)) as con:
        con.row_factory = sqlite3.Row
        sess = con.execute("SELECT id, code, title, sections_json FROM exam_sessions WHERE id=?", (int(session_id),)).fetchone()
        if not sess:
            raise ValueError(f"Không tìm thấy phòng thi QR id={session_id}")
        sections = json.loads(sess["sections_json"] or "[]")
        qids: list[int] = []
        chapter_ids: list[int] = []
        for sec in sections:
            for qid in sec.get("question_ids") or []:
                qids.append(int(qid))
            for cid in sec.get("chapter_ids") or []:
                chapter_ids.append(int(cid))
            if sec.get("chapter_id"):
                chapter_ids.append(int(sec["chapter_id"]))

        rows = []
        if qids:
            ph = ",".join("?" * len(qids))
            rows = con.execute(
                f"SELECT id, code, qtype, task, content, options, answer, solution, transcript, media, passage_id "
                f"FROM questions WHERE id IN ({ph})",
                tuple(qids),
            ).fetchall()
        elif chapter_ids:
            ph = ",".join("?" * len(chapter_ids))
            rows = con.execute(
                f"SELECT id, code, qtype, task, content, options, answer, solution, transcript, media, passage_id "
                f"FROM questions WHERE chapter_id IN ({ph}) AND status='da_duyet'",
                tuple(set(chapter_ids)),
            ).fetchall()

    flagged: list[dict[str, Any]] = []
    for r in rows:
        opts = json.loads(r["options"] or "[]") if isinstance(r["options"], str) else (r["options"] or [])
        media = json.loads(r["media"] or "[]") if isinstance(r["media"], str) else (r["media"] or [])
        q_dict = {
            "id": r["id"],
            "code": r["code"],
            "qtype": r["qtype"],
            "task": r["task"],
            "content": r["content"],
            "options": opts,
            "answer": r["answer"],
            "solution": r["solution"],
            "transcript": r["transcript"],
            "media": media,
            "passage_id": r["passage_id"],
        }
        sc = score_question(q_dict, check_links=True)
        if sc["final_score"] < only_score_below or sc["vetoed"]:
            flagged.append(sc)

    return {
        "session_id": int(session_id),
        "session_code": sess["code"],
        "title": sess["title"],
        "checked_count": len(rows),
        "ready": len(flagged) == 0,
        "flagged_count": len(flagged),
        "flagged": flagged,
    }
