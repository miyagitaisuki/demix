"""Chuẩn hoá nguồn → dòng MCQ + đối chiếu 2–3 nguồn (disputed)."""
from __future__ import annotations

import csv
import json
from pathlib import Path

from .clean import clean_text

TASKS_20 = ("kanji-doc", "kanji-viet", "tv-ngucanh", "tv-dongnghia", "tv-cachdung",
            "np-chon", "np-sapxep", "np-doanvan", "np-timloi", "doc-noidung",
            "doc-thongtin", "doc-tieude", "doc-tonghop", "doc-chutruong",
            "nghe-kadai", "nghe-point", "nghe-gaiyo", "nghe-hatsuwa", "nghe-sokuji",
            "nghe-tonghop")
LETTERS = "ABCD"


def _letter(ans, n: int) -> str:
    if isinstance(ans, int) and 0 <= ans < n:
        return LETTERS[ans] if ans < 4 else ""
    s = str(ans or "").strip().upper()
    return s if s in LETTERS[: max(n, 1)] else ""


def normalize_mcq(items: list, source: str) -> tuple[list, list]:
    """items: [{question, choices, answer, explanation?, passage?, task?}].

    Trả (rows, review). Thiếu 4 PA / đáp án lạ → review, cấm bịa (P0#2).
    Row: {task, question, choices[4], answer, explanation, passage,
    stars_notes, furigana, mapped, disputed[], sources[]}.
    """
    rows, review = [], []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            review.append({"source": source, "index": i, "reason": "item không phải object"})
            continue
        q = str(it.get("question") or "").strip()
        choices = [str(c).strip() for c in (it.get("choices") or []) if str(c).strip()]
        if not q or len(choices) < 4:
            review.append({"source": source, "index": i,
                           "reason": f"thiếu nội dung hoặc <4 PA ({len(choices)} PA)"})
            continue
        letter = _letter(it.get("answer"), len(choices))
        if not letter:
            review.append({"source": source, "index": i, "reason": "đáp án không map được A–D"})
            continue
        task = str(it.get("task") or "").strip()
        if task not in TASKS_20:
            review.append({"source": source, "index": i, "reason": f"dạng bài lạ: {task!r}"})
            continue
        cq = clean_text(q)
        cc = [clean_text(c)["text"] for c in choices[:4]]
        disputed = list(cq["disputed"])
        for j, c in enumerate(cc):
            if c != choices[j]:
                disputed.append(f"PA{LETTERS[j]} làm sạch")
        rows.append({"task": task, "question": cq["text"], "choices": cc, "answer": letter,
                     "explanation": clean_text(str(it.get("explanation") or ""))["text"],
                     "passage": clean_text(str(it.get("passage") or ""))["text"],
                     "stars_notes": cq["stars_notes"], "furigana": cq["furigana"],
                     "mapped": cq["mapped"], "disputed": sorted(set(disputed)),
                     "sources": [source]})
    return rows, review


def crosscheck(rows: list) -> list:
    """Đối chiếu 2–3 nguồn cùng câu (key = question đã chuẩn hoá).

    Cùng key mà choices/answer khác → disputed thêm + gộp sources."""
    by_key: dict[str, dict] = {}
    for r in rows:
        k = r["question"]
        if k not in by_key:
            by_key[k] = r
            continue
        old = by_key[k]
        if old["choices"] != r["choices"] or old["answer"] != r["answer"]:
            old["disputed"] = sorted(set(old["disputed"]) | {"lệch nguồn"})
        for s in r["sources"]:
            if s not in old["sources"]:
                old["sources"].append(s)
        old["disputed"] = sorted(set(old["disputed"]) | set(r["disputed"]))
    return list(by_key.values())


def load_local_json(path: Path, source: str) -> tuple[list, list]:
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    items = data if isinstance(data, list) else data.get("items", [])
    return normalize_mcq(items, source)


def load_local_csv(path: Path, source: str) -> tuple[list, list]:
    """CSV cột ja,zh,note → parallel reference (không thành câu hỏi)."""
    pairs = []
    for i, row in enumerate(csv.DictReader(Path(path).read_text(encoding="utf-8-sig").splitlines())):
        ja = str(row.get("ja") or row.get("Japanese") or "").strip()
        if ja:
            c = clean_text(ja)
            pairs.append({"ja": c["text"], "zh": str(row.get("zh") or row.get("Chinese") or "").strip(),
                          "note": str(row.get("note") or ""), "disputed": c["disputed"],
                          "source": f"{source}#{i}"})
    return pairs, []
