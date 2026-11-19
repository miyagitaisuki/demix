"""3 mảnh ghép Khảo thí chuyên sâu cho QBank Assessment Platform:
1. Blind-Solve Audit (Kiểm định "Giải mù" chống thiên kiến đồng thuận sycophancy của LLM).
2. Enemy Items / Cross-Clueing Detector (Phát hiện lộ đáp án chữ Hán / cách đọc chéo giữa các câu trong cùng đề thi).
3. Automated Test Assembly / Blueprint Engine (Lắp ráp đề tự động theo ma trận độ khó Rasch/Bloom,
   độ phủ chương, giới hạn tần suất xuất hiện ``used_count`` và loại trừ cặp câu thù nghịch).
"""
from __future__ import annotations

from collections import Counter
import re
import sys
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from ptc_client import _RE_RUBY, _strip_ruby_tags  # noqa: E402
from quality_score import score_question  # noqa: E402
from semantic_dedup import extract_target_unit  # noqa: E402

_RE_UNDERLINE = re.compile(r"<u>(.*?)</u>|【(.*?)】|「(.*?)」")

# ==============================================================================
# 1. BLIND-SOLVE AUDIT (GIẢI MÙ)
# ==============================================================================

BLIND_SOLVE_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "id": {"type": "integer"},
            "chosen_answer": {"type": "string"},
            "confidence": {"type": "number"},
            "second_best": {"type": "string"},
            "ambiguous": {"type": "boolean"},
            "reason": {"type": "string"},
        },
        "required": ["id", "chosen_answer", "confidence", "ambiguous", "reason"],
    },
}


def prepare_blind_solve_batch(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ẩn hoàn toàn ``answer`` và ``solution`` trước khi gửi cho LLM giải mù."""
    blind_items: list[dict[str, Any]] = []
    for q in questions:
        item: dict[str, Any] = {
            "id": q.get("id"),
            "code": q.get("code"),
            "qtype": q.get("qtype", "TN"),
            "task": q.get("task", ""),
            "content": q.get("content", ""),
            "options": q.get("options") or [],
        }
        if q.get("passage"):
            item["passage"] = q["passage"]
        if q.get("transcript"):
            item["transcript"] = q["transcript"]
        blind_items.append(item)
    return blind_items


def evaluate_blind_solve_results(
    originals: list[dict[str, Any]],
    ai_solutions: list[dict[str, Any]],
    *,
    min_confidence: float = 0.78,
) -> dict[str, Any]:
    """Đối chiếu bài giải mù của AI với đáp án gốc để bắt câu sai đáp án hoặc có >= 2 phương án đúng."""
    orig_map = {int(q["id"]): q for q in originals if q.get("id") is not None}
    mismatches: list[dict[str, Any]] = []
    passed = 0

    for sol in ai_solutions:
        qid = int(sol["id"])
        orig = orig_map.get(qid)
        if not orig:
            continue
        expected = str(orig.get("answer") or "").strip().upper()
        chosen = str(sol.get("chosen_answer") or "").strip().upper()
        conf = float(sol.get("confidence") or 0.0)
        amb = bool(sol.get("ambiguous"))

        flags: list[str] = []
        if chosen != expected:
            flags.append(f"answer_mismatch(expected={expected},ai={chosen})")
        if conf < min_confidence:
            flags.append(f"low_confidence({conf:.2f})")
        if amb:
            flags.append(f"ambiguous_second_best({sol.get('second_best') or '?'})")

        if flags:
            mismatches.append({
                "id": qid,
                "code": orig.get("code"),
                "task": orig.get("task"),
                "expected_answer": expected,
                "ai_chosen": chosen,
                "confidence": round(conf, 3),
                "second_best": sol.get("second_best"),
                "flags": flags,
                "reason": sol.get("reason", ""),
            })
        else:
            passed += 1

    return {
        "total_checked": len(ai_solutions),
        "passed": passed,
        "flagged_count": len(mismatches),
        "flagged": mismatches,
    }


# ==============================================================================
# 2. ENEMY ITEMS / CROSS-CLUEING DETECTOR (CÂU THÙ NGHỊCH)
# ==============================================================================

def _extract_question_surface_info(q: dict[str, Any]) -> dict[str, Any]:
    """Trích xuất tập cặp ruby ``(kanji, kana)``, toàn bộ văn bản bề mặt và từ mục tiêu của câu."""
    task = str(q.get("task") or "").strip()
    qtype = str(q.get("qtype") or "TN").upper()
    content = str(q.get("content") or "")
    passage = str(q.get("passage") or "")
    opts = [str(o) for o in (q.get("options") or [])]
    all_raw = "\n".join([content, passage] + opts)

    ruby_pairs: set[tuple[str, str]] = set()
    for m in _RE_RUBY.finditer(all_raw):
        inner = m.group(1)
        if "|" in inner:
            k, r = inner.split("|", 1)
            if k.strip() and r.strip():
                ruby_pairs.add((k.strip(), r.strip()))

    plain_all = _strip_ruby_tags(all_raw)
    ans = str(q.get("answer") or "").strip().upper()
    correct_opt = ""
    if qtype == "TN" and len(ans) == 1 and "A" <= ans <= "E":
        idx = ord(ans) - ord("A")
        if 0 <= idx < len(opts):
            correct_opt = _strip_ruby_tags(opts[idx]).strip()

    underlined = ""
    m_u = _RE_UNDERLINE.search(_strip_ruby_tags(content))
    if m_u:
        underlined = (m_u.group(1) or m_u.group(2) or m_u.group(3) or "").strip()

    return {
        "task": task,
        "underlined": underlined,
        "correct_opt": correct_opt,
        "target_unit": extract_target_unit(q),
        "ruby_pairs": ruby_pairs,
        "plain_all": plain_all,
    }


def is_enemy_pair(q1: dict[str, Any], q2: dict[str, Any]) -> list[dict[str, Any]]:
    """Kiểm tra 2 câu hỏi có xung đột / lộ đáp án chéo (Enemy Items) với nhau không."""
    if q1.get("id") is not None and q1.get("id") == q2.get("id"):
        return []
    i1 = _extract_question_surface_info(q1)
    i2 = _extract_question_surface_info(q2)
    conflicts: list[dict[str, Any]] = []

    # 1. Lộ cách đọc chữ Hán (kanji-doc ở câu này bị lộ bởi ruby {Kanji|kana} ở câu kia)
    for src, other, s_q, o_q in ((i1, i2, q1, q2), (i2, i1, q2, q1)):
        if src["task"] == "kanji-doc" and src["underlined"]:
            target_kanji = src["underlined"]
            for k, r in other["ruby_pairs"]:
                if target_kanji in k or k in target_kanji:
                    conflicts.append({
                        "type": "kanji_reading_leak",
                        "q1_id": s_q.get("id"),
                        "q2_id": o_q.get("id"),
                        "detail": f"Câu {s_q.get('code') or s_q.get('id')} hỏi đọc '{target_kanji}', nhưng câu {o_q.get('code') or o_q.get('id')} có ruby {{{k}|{r}}}",
                    })

        # 2. Lộ mặt chữ Hán (kanji-viet có đáp án đúng là chữ Hán X xuất hiện nguyên chữ ở câu kia)
        if src["task"] == "kanji-viet" and src["correct_opt"] and len(src["correct_opt"]) >= 2:
            ans_kanji = src["correct_opt"]
            if ans_kanji in other["plain_all"]:
                conflicts.append({
                    "type": "kanji_writing_leak",
                    "q1_id": s_q.get("id"),
                    "q2_id": o_q.get("id"),
                    "detail": f"Câu {s_q.get('code') or s_q.get('id')} hỏi viết chữ Hán '{ans_kanji}', nhưng chữ này xuất hiện trong câu {o_q.get('code') or o_q.get('id')}",
                })

    # 3. Kiểm tra trùng đơn vị mục tiêu trong cùng bài kiểm tra
    if i1["target_unit"] and len(i1["target_unit"]) >= 2 and i1["target_unit"] == i2["target_unit"]:
        if i1["task"] == i2["task"]:
            conflicts.append({
                "type": "duplicate_target_unit",
                "q1_id": q1.get("id"),
                "q2_id": q2.get("id"),
                "detail": f"Hai câu cùng kiểm tra một đơn vị mục tiêu '{i1['target_unit']}' ở cùng dạng '{i1['task']}'",
            })

    return conflicts


def detect_enemy_items(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Quét toàn bộ các cặp câu trong một đề thi để tìm các cặp câu thù nghịch / lộ đáp án chéo."""
    all_conflicts: list[dict[str, Any]] = []
    n = len(questions)
    for i in range(n):
        for j in range(i + 1, n):
            all_conflicts.extend(is_enemy_pair(questions[i], questions[j]))
    return all_conflicts


# ==============================================================================
# 3. AUTOMATED TEST ASSEMBLY / BLUEPRINT ENGINE (LẮP RÁP ĐỀ THEO MA TRẬN)
# ==============================================================================

def _classify_difficulty_band(q: dict[str, Any], cal_map: dict[int, dict[str, Any]] | None) -> str:
    qid = q.get("id")
    if cal_map and qid is not None and int(qid) in cal_map:
        cal = cal_map[int(qid)]
        if cal.get("calibration_status") == "calibrated" and cal.get("rasch_b") is not None:
            b = float(cal["rasch_b"])
            if b < -0.4:
                return "easy"
            if b <= 0.6:
                return "medium"
            return "hard"
    bloom = int(q.get("bloom") or 2)
    if bloom <= 1:
        return "easy"
    if bloom == 2:
        return "medium"
    return "hard"


def assemble_exam_blueprint(
    candidates: list[dict[str, Any]],
    *,
    num_questions: int,
    difficulty_ratios: dict[str, float] | None = None,
    min_quality_score: int = 75,
    max_exposure: int = 5,
    calibration_map: dict[int, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Lắp ráp đề thi tự động tối ưu theo ma trận độ khó, phủ đều chương, giới hạn lộ đề và chặn Enemy Items."""
    ratios = difficulty_ratios or {"easy": 0.30, "medium": 0.50, "hard": 0.20}
    target_counts = {
        "easy": round(num_questions * ratios.get("easy", 0.3)),
        "medium": round(num_questions * ratios.get("medium", 0.5)),
    }
    target_counts["hard"] = max(0, num_questions - target_counts["easy"] - target_counts["medium"])

    # Lọc ứng viên đạt chuẩn Quality Score (không bị Veto)
    eligible: list[dict[str, Any]] = []
    rejected_quality = 0
    for q in candidates:
        sc = score_question(q)
        if sc["vetoed"] or sc["final_score"] < min_quality_score:
            rejected_quality += 1
            continue
        band = _classify_difficulty_band(q, calibration_map)
        used = int(q.get("used_count") or 0)
        eligible.append({
            "q": q,
            "quality": sc["final_score"],
            "band": band,
            "used": used,
            "over_exposed": used > max_exposure,
        })

    # Sắp xếp ưu tiên: chưa vượt ngưỡng exposure -> ít dùng nhất -> điểm chất lượng cao nhất
    eligible.sort(key=lambda x: (x["over_exposed"], x["used"], -x["quality"], int(x["q"].get("id") or 0)))

    selected: list[dict[str, Any]] = []
    chapter_counts: Counter[int] = Counter()
    band_counts: Counter[str] = Counter()
    enemy_skipped = 0

    def _can_add(cand_q: dict[str, Any]) -> bool:
        nonlocal enemy_skipped
        for prev in selected:
            if is_enemy_pair(prev, cand_q):
                enemy_skipped += 1
                return False
        return True

    # Vòng 1: Chọn đúng quota từng bậc độ khó, ưu tiên chương đang có ít câu trong đề nhất
    remaining_pool = list(eligible)
    for band in ("easy", "medium", "hard"):
        need = target_counts[band]
        while band_counts[band] < need:
            band_cands = [x for x in remaining_pool if x["band"] == band]
            if not band_cands:
                break
            # Ưu tiên chương ít xuất hiện nhất trong đề để phủ đều scope
            band_cands.sort(
                key=lambda x: (
                    x["over_exposed"],
                    chapter_counts[int(x["q"].get("chapter_id") or 0)],
                    x["used"],
                    -x["quality"],
                )
            )
            picked = None
            for item in band_cands:
                remaining_pool.remove(item)
                if _can_add(item["q"]):
                    picked = item
                    break
            if not picked:
                break
            selected.append(picked["q"])
            band_counts[band] += 1
            chapter_counts[int(picked["q"].get("chapter_id") or 0)] += 1

    # Vòng 2: Nếu một bậc độ khó thiếu nguồn, bù từ các bậc còn lại để đủ tổng câu
    while len(selected) < num_questions and remaining_pool:
        remaining_pool.sort(
            key=lambda x: (
                x["over_exposed"],
                chapter_counts[int(x["q"].get("chapter_id") or 0)],
                x["used"],
                -x["quality"],
            )
        )
        item = remaining_pool.pop(0)
        if _can_add(item["q"]):
            selected.append(item["q"])
            band_counts[item["band"]] += 1
            chapter_counts[int(item["q"].get("chapter_id") or 0)] += 1

    return {
        "requested": num_questions,
        "selected_count": len(selected),
        "target_bands": target_counts,
        "actual_bands": dict(band_counts),
        "chapter_coverage": dict(chapter_counts),
        "rejected_quality": rejected_quality,
        "enemy_conflicts_avoided": enemy_skipped,
        "questions": selected,
    }
