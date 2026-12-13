"""Parser cho trang HTML đã duyệt (không cào sâu, không vượt login).

- pipiwaiyu `/exam/...`: đề server-render, đáp án ẩn sau 会员/解析 → chỉ trích
  câu hỏi + 4 PA, đáp án để trống → review (cấm bịa, P0#2).
- xdf bản nhớ lại: bảng đáp án số theo từng 問題 → kho đáp án để đối chiếu.
"""
from __future__ import annotations

import re

_Q_HEAD = re.compile(r"^Q(\d+)$")
_OPT = re.compile(r"^[①②③④]$")
_OPT_MAP = {"①": 0, "②": 1, "③": 2, "④": 3}
_STOP = ("选择一项以作答", "查看翻译", "查看解析", "开通会员解锁更多内容",
        "48 小时免费体验已结束", "立即开通", "回到 top", "分享", "试卷列表")
_XDF_Q = re.compile(r"问题\s*(\d+)\s*([1234]{2,})")


def parse_pipiwaiyu(text: str, source: str) -> tuple[list, list]:
    """Trả (items, notes). items: {n, question, choices[4]} — chưa có đáp án."""
    lines = [ln.strip() for ln in text.splitlines()]
    items, notes = [], []
    n, stem, choices, opt = 0, [], [], None

    def flush():
        if n and len(choices) == 4 and stem:
            items.append({"n": n, "question": "\n".join(stem),
                          "choices": list(choices), "source": source})
        elif n:
            notes.append({"n": n, "reason": "khối thiếu stem/PA"})

    for ln in lines:
        if not ln or ln in _STOP or ln.startswith("←"):
            continue
        m = _Q_HEAD.fullmatch(ln)
        if m:
            flush()
            n, stem, choices, opt = int(m.group(1)), [], [], None
            continue
        if not n:
            continue
        if _OPT.fullmatch(ln):
            opt = _OPT_MAP[ln]
            continue
        if opt is not None:
            choices.append(ln)
            opt = None
        else:
            stem.append(ln)
    flush()
    return items, notes


def parse_xdf_answers(text: str) -> dict[int, list[int]]:
    """Trích {số 問題全局?: digits} — xdf ghi theo từng 問題 (1-based)."""
    out: dict[int, list[int]] = {}
    for m in _XDF_Q.finditer(text):
        out[int(m.group(1))] = [int(c) for c in m.group(2)]
    return out


# mondai N2 phần 文字・語彙・文法 → dải số câu toàn cục (đối chiếu okjlpt structure)
MONDAI_RANGES = {1: (1, 5), 2: (6, 10), 3: (11, 13), 4: (14, 20), 5: (21, 25),
                 6: (26, 30), 7: (31, 42), 8: (43, 47), 9: (48, 51)}


def attach_xdf(items: list, xdf: dict[int, list[int]]) -> tuple[list, list]:
    """Gán đáp án xdf theo số câu toàn cục. Trả (có_đáp_án, thiếu_đáp_án)."""
    flat: dict[int, int] = {}
    for mondai, (a, b) in MONDAI_RANGES.items():
        digits = xdf.get(mondai, [])
        for i, d in enumerate(digits):
            flat[a + i] = d
    ok, missing = [], []
    for it in items:
        ans = flat.get(it["n"])
        if ans and 1 <= ans <= 4:
            it["answer"] = "ABCD"[ans - 1]
            ok.append(it)
        else:
            missing.append({"n": it["n"], "reason": "thiếu đáp án xdf (cần đối chiếu thêm)"})
    return ok, missing
