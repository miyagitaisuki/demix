"""Workflow mẫu tái sử dụng: Sinh câu hỏi hàng loạt qua PTC + tự động bù nếu thiếu.

Chạy qua ``run_workflow`` với ``Args`` (tùy chọn):
  {
    "courses": ["TN1", "TN2", "TN3", "TN4", "TN5"],
    "per_course": 20,
    "max_topup_rounds": 1
  }
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from ptc_client import QBankClient, audit_question_rules, auto_fix_safe, balance_batch_answers

QUESTION_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "chapter_id": {"type": "integer"},
            "qtype": {"type": "string", "enum": ["TN", "DT", "DS"]},
            "task": {"type": "string"},
            "bloom": {"type": "integer"},
            "content": {"type": "string"},
            "options": {"type": "array", "items": {"type": "string"}},
            "answer": {"type": "string"},
            "solution": {"type": "string"},
        },
        "required": ["chapter_id", "qtype", "task", "bloom", "content", "options", "answer", "solution"],
    },
}

COURSE_LEVELS = {
    "TN1": ("N5 (Minna 1-18)", "auto-generated,n5-standard"),
    "TN2": ("N5/đầu N4 (Minna 19-36)", "auto-generated,n5-standard"),
    "TN3": ("N4 (Minna 37-50)", "auto-generated,n4-standard"),
    "TN4": ("N3 nửa đầu", "auto-generated,n3-standard"),
    "TN5": ("N3 nửa sau", "auto-generated,n3-standard"),
}


def map_chapters(qb: QBankClient, target_courses: list[str]) -> dict[str, list[dict]]:
    tree = qb.list_tree(include_scope=False)
    tb_map = {b["id"]: b for b in tree["textbooks"]}
    groups: dict[str, list[dict]] = {c: [] for c in target_courses}
    for ch in tree["chapters"]:
        tb = tb_map.get(ch["textbook_id"], {})
        tb_code = tb.get("code", "")
        code = ch["code"]
        if code == "Mã bài":
            continue
        item = {"id": ch["id"], "tb": tb_code, "code": code, "title": ch["title"], "q": ch["questions"]}
        num = int("".join(filter(str.isdigit, code)) or 0)
        bucket = None
        if tb_code == "MN1":
            bucket = "TN1" if 1 <= num <= 18 else ("TN2" if 19 <= num <= 25 else None)
        elif tb_code == "KJ5":
            bucket = "TN1"
        elif tb_code == "MN2":
            bucket = "TN2" if 26 <= num <= 36 else ("TN3" if 37 <= num <= 50 else None)
        elif tb_code == "KJ4":
            bucket = "TN3"
        elif tb_code == "TG3":
            bucket = "TN4" if 1 <= num <= 6 else ("TN5" if 7 <= num <= 12 else None)
        elif tb_code == "TRY3":
            bucket = "TN4" if (31 <= num <= 312 or 1 <= num <= 12) else "TN5"
        elif tb_code == "KJN3":
            bucket = "TN4" if any(code.startswith(p) for p in ("W1", "W2", "W3", "KJN31", "KJN32", "KJN33")) else "TN5"
        if bucket in groups:
            groups[bucket].append(item)
    return groups


def make_batches(groups: dict[str, list[dict]], needs: dict[str, int], batch_cap: int = 40) -> list[dict]:
    batches = []
    for course, total_need in needs.items():
        if total_need <= 0 or not groups.get(course):
            continue
        chs = sorted(groups[course], key=lambda x: (x["q"], x["id"]))[:20]
        base, rem = divmod(total_need, len(chs))
        allocs = [{**ch, "need": base + (1 if i < rem else 0)} for i, ch in enumerate(chs) if base + (1 if i < rem else 0) > 0]
        n_batches = max(1, math.ceil(total_need / batch_cap))
        chunk = math.ceil(len(allocs) / n_batches)
        for bi in range(n_batches):
            sub = allocs[bi * chunk : (bi + 1) * chunk]
            if sub:
                batches.append({"course": course, "batch_no": bi + 1, "total_need": sum(x["need"] for x in sub), "chapters": sub})
    return batches


def build_prompt(b: dict) -> str:
    lvl, _ = COURSE_LEVELS.get(b["course"], ("JLPT", "auto-generated"))
    ch_lines = "\n".join(f"- chapter_id={c['id']} ({c['tb']}/{c['code']} - {c['title']}): {c['need']} câu" for c in b["chapters"])
    return f"""Tạo đúng {b['total_need']} câu hỏi JLPT mới cho học phần {b['course']} ({lvl}):
{ch_lines}

QUY TẮC BẮT BUỘC:
- Không dùng dấu cách (' '/'　') giữa chữ tiếng Nhật; dùng <u>...</u> (không dùng **...**).
- Không dùng thuật ngữ ngôn ngữ học (主語, 目的語, 修飾語, 品詞, 活用形, 機能語, 受け手, 話し手, 反対語) và không dùng đại từ mơ hồ (私, 彼, 彼女, 筆者).
- TN1-TN3: gắn {{漢字|かな}} đồng bộ ở content và options (trừ kanji-doc không gắn lên từ đang hỏi).
- TN có 4 options khác nhau, không ghi 'A. '/'B. ' ở đầu; DT có đúng 1 '___'; DS có answer 'D'/'S'.
Trả về JSON array qua `finish`."""


target_courses = list((args or {}).get("courses") or ["TN1", "TN2", "TN3", "TN4", "TN5"])
per_course = int((args or {}).get("per_course") or 10)
max_topup = int((args or {}).get("max_topup_rounds") or 1)

qb = QBankClient()
groups = map_chapters(qb, target_courses)
remaining = {c: per_course for c in target_courses}
all_saved = []
seen_keys = set()

for round_idx in range(1 + max_topup):
    batches = make_batches(groups, remaining)
    if not batches:
        break
    phase(f"Round {round_idx + 1}: Generate {sum(remaining.values())} questions")
    res_lists = await parallel(
        batches,
        lambda b: agent(build_prompt(b), schema=QUESTION_SCHEMA, role=f"{b['course']} R{round_idx+1} B{b['batch_no']}", model="flash"),
    )
    raw = []
    for b, items in zip(batches, res_lists):
        _, tag = COURSE_LEVELS.get(b["course"], ("JLPT", "auto-generated"))
        for it in items:
            it["course_tag"] = b["course"]
            it["tags"] = tag
            raw.append(it)
    fixed = [auto_fix_safe(q) for q in raw]
    clean = [q for q in fixed if not [i for i in audit_question_rules(q) if i["severity"] == "error"]]
    balanced = balance_batch_answers(clean)
    unique = []
    for i in range(0, len(balanced), 100):
        chunk = balanced[i : i + 100]
        dup = qb.check_duplicates([{"chapter_id": q["chapter_id"], "qtype": q["qtype"], "content": q["content"]} for q in chunk])
        for q, r in zip(chunk, dup["results"]):
            key = (q["chapter_id"], q["content"].strip())
            if r["status"] == "mới" and key not in seen_keys:
                seen_keys.add(key)
                unique.append(q)
    payloads = [{k: v for k, v in q.items() if k != "course_tag"} for q in unique]
    batch_out = qb.create_questions_batch(payloads, status="nhap", max_workers=4)
    for q, saved in zip(unique, batch_out["created"]):
        c = q["course_tag"]
        remaining[c] = max(0, remaining[c] - 1)
        all_saved.append({"course": c, "id": saved.get("id"), "code": saved.get("code")})
    log(f"Round {round_idx + 1} saved={len(batch_out['created'])}, remaining={remaining}")

print(json.dumps({"total_saved": len(all_saved), "remaining": remaining}, ensure_ascii=False))
