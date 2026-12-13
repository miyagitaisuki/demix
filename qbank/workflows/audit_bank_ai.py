"""Workflow mẫu tái sử dụng: Quét lỗi cứng bằng Python PTC + Kiểm định "Giải mù" (Blind-Solve Audit).

Chống thiên kiến đồng thuận (sycophancy) của LLM:
- Phase 1: Python chạy ``audit_bank_delta`` / ``audit_question_rules`` lọc toàn bộ lỗi kỹ thuật.
- Phase 2: Ẩn hoàn toàn đáp án gốc (``prepare_blind_solve_batch``), bắt các agent song song tự giải đề
  và báo độ tự tin ``confidence`` + ``ambiguous``.
- Phase 3: Python đối chiếu với đáp án gốc (``evaluate_blind_solve_results``) để phát hiện câu sai đáp án
  hoặc có >= 2 phương án đúng.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from exam_psychometrics import (
    BLIND_SOLVE_SCHEMA,
    evaluate_blind_solve_results,
    prepare_blind_solve_batch,
)
from ptc_client import QBankClient, audit_bank_delta, audit_question_rules

course_id = (args or {}).get("course_id")
status_filter = (args or {}).get("status")
blind_limit = int((args or {}).get("blind_solve_limit") or 40)
snapshot_path = (args or {}).get("snapshot_path")

phase("Phase 1: Python PTC rule audit")
qb = QBankClient()
hard_flagged = []
candidates_for_blind = []
scanned = 0
skipped_unchanged = 0

all_questions_by_id = {}
for q in qb.iter_questions(course_id=course_id, status=status_filter, full=True):
    if q.get("id") is not None:
        all_questions_by_id[int(q["id"])] = q

if snapshot_path:
    delta = audit_bank_delta(qb, snapshot_path, course_id=course_id, status=status_filter)
    scanned = delta["scanned"]
    skipped_unchanged = delta["skipped_unchanged"]
    for item in delta["flagged"]:
        errs = [i for i in item["issues"] if i["severity"] == "error"]
        full_q = all_questions_by_id.get(int(item["id"]), item)
        if errs:
            hard_flagged.append(item)
        elif str(full_q.get("qtype") or "").upper() == "TN":
            candidates_for_blind.append(full_q)
else:
    for q in all_questions_by_id.values():
        scanned += 1
        issues = audit_question_rules(q, check_links=True)
        errs = [i for i in issues if i["severity"] == "error"]
        if errs:
            hard_flagged.append({"id": q.get("id"), "code": q.get("code"), "issues": issues})
        elif str(q.get("qtype") or "").upper() == "TN":
            candidates_for_blind.append(q)

log(f"Scanned={scanned}, skipped_unchanged={skipped_unchanged}, hard_errors={len(hard_flagged)}, blind_pool={len(candidates_for_blind)}")

phase("Phase 2: Blind-Solve Audit (LLM solves without seeing answer key)")
pool = candidates_for_blind[:blind_limit]
chunks = [pool[i : i + 10] for i in range(0, len(pool), 10)]

ai_solutions = []
if chunks:
    chunk_results = await parallel(
        chunks,
        lambda ch: agent(
            "Bạn là thí sinh thi JLPT. Hãy tự giải các câu hỏi sau (KHÔNG được biết trước đáp án). "
            "Với mỗi câu, chọn đáp án đúng nhất ('A'..'E'), chấm confidence (0.0..1.0), ghi second_best nếu có phương án nhiễu dễ nhầm, "
            "và đặt ambiguous=true nếu có từ 2 phương án trở lên cùng đúng hoặc câu thiếu ngữ cảnh:\n"
            + json.dumps(prepare_blind_solve_batch(ch), ensure_ascii=False),
            schema=BLIND_SOLVE_SCHEMA,
            role=f"Blind-Solve ({len(ch)}q)",
            model="flash",
        ),
    )
    for sublist in chunk_results:
        ai_solutions.extend(sublist)

phase("Phase 3: Evaluate Blind-Solve vs Answer Key")
blind_report = evaluate_blind_solve_results(pool, ai_solutions)
log(f"Blind-Solve checked={blind_report['total_checked']}, flagged={blind_report['flagged_count']}")

print(json.dumps({
    "scanned": scanned,
    "skipped_unchanged": skipped_unchanged,
    "hard_error_count": len(hard_flagged),
    "hard_errors_sample": hard_flagged[:20],
    "blind_solve_report": blind_report,
}, ensure_ascii=False, indent=2))
