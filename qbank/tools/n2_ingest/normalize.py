"""Chuẩn hoá nguồn N2 thành hàng IMPORT_HEADERS.

Đầu vào có cấu trúc (đã OCR xong hoặc gốc số):
a) MCQ JSON (kiểu OpenJLPT): list[{"question","choices"[>=4],"answer"(index 0-based
   hoặc chữ A–D),"explanation"?,"passage"?,"task"?}] → ứng viên insert.
b) Parallel CSV/JSON (cặp ja/zh): {"ja","zh","note"?} → KHÔNG insert thành câu
   (R2 đã bỏ TL, cấm bịa PA — P0#2) mà xuất ``parallel_reference.json`` để
   thầy tự soạn; báo số lượng.

Hàng MCQ map đúng thứ tự IMPORT_HEADERS (exporter.py):
Mã chương, Nội dung, Đáp án, Mức, Đoạn văn, Lời giải, Transcript, Dịch,
CLO, Thẻ, Số từ, Dạng bài, JLPT, Phần thi.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from .sources import refuse_url

HEADERS = ["Mã chương", "Nội dung", "Đáp án", "Mức", "Đoạn văn", "Lời giải",
           "Transcript", "Dịch", "CLO", "Thẻ", "Số từ", "Dạng bài", "JLPT", "Phần thi"]
ANKI_LETTERS = "ABCD"


def _letter(ans, n: int) -> str:
    if isinstance(ans, int) and 0 <= ans < n:
        return ANKI_LETTERS[ans] if ans < 4 else ""
    s = str(ans or "").strip().upper()
    return s if s in ANKI_LETTERS[: max(n, 1)] else ""


def load_mcq_json(path: Path) -> list[dict]:
    refuse_url(str(path))
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    items = data if isinstance(data, list) else data.get("items", [])
    rows, review = [], []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            review.append({"index": i, "reason": "item không phải object"})
            continue
        q = str(it.get("question") or "").strip()
        choices = [str(c).strip() for c in (it.get("choices") or []) if str(c).strip()]
        if not q or len(choices) < 4:
            review.append({"index": i, "reason": f"thiếu nội dung hoặc <4 PA ({len(choices)} PA)"})
            continue  # P0#2: loại, cấm bịa
        letter = _letter(it.get("answer"), len(choices))
        if not letter and len(choices) != 4:
            review.append({"index": i, "reason": f"{len(choices)} PA vượt A–D"})
            continue
        if not letter:
            review.append({"index": i, "reason": "đáp án không map được A–D"})
            continue
        body = q + "\n" + "\n".join(f"{ANKI_LETTERS[k]}. {c}" for k, c in enumerate(choices[:4]))
        rows.append({
            "Mã chương": "", "Nội dung": body, "Đáp án": letter,
            "Mức": str(it.get("bloom") or 2), "Đoạn văn": str(it.get("passage") or ""),
            "Lời giải": str(it.get("explanation") or ""), "Transcript": "",
            "Dịch": str(it.get("translation_zh") or ""), "CLO": "",
            "Thẻ": str(it.get("tags") or ""), "Số từ": "",
            "Dạng bài": str(it.get("task") or ""), "JLPT": "N2", "Phần thi": "",
            "_source": f"{Path(path).name}#{i}",
        })
    return rows, review


def load_parallel(path: Path) -> tuple[list, list]:
    """Cặp ja/zh → reference (không insert). Trả (reference, review)."""
    refuse_url(str(path))
    text = Path(path).read_text(encoding="utf-8-sig")
    pairs: list[dict] = []
    if path.suffix.lower() == ".json":
        data = json.loads(text)
        items = data if isinstance(data, list) else data.get("items", [])
        for i, it in enumerate(items):
            if isinstance(it, dict) and str(it.get("ja") or "").strip():
                pairs.append({"ja": str(it["ja"]).strip(), "zh": str(it.get("zh") or "").strip(),
                              "note": str(it.get("note") or ""), "_source": f"{path.name}#{i}"})
    else:
        for i, row in enumerate(csv.DictReader(text.splitlines())):
            ja = str((row.get("ja") or row.get("Japanese") or "")).strip()
            if ja:
                pairs.append({"ja": ja, "zh": str(row.get("zh") or row.get("Chinese") or "").strip(),
                              "note": str(row.get("note") or ""), "_source": f"{path.name}#{i}"})
    return pairs, []
