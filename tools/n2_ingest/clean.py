"""5 bước làm sạch lỗi TQ + furigana. Không bao giờ bịa chữ (P0#2)."""
from __future__ import annotations

import re
import unicodedata

from .jis import in_jis_x0208, is_cjk
from .seed_map import AMBIGUOUS, SEED_SIMPLIFIED_TO_JP

# ngoặc về chuẩn Nhật: () → （）, [] → ［］ giữ nguyên ý, chuẩn khoảng trắng
_BRACKET_MAP = str.maketrans({")": "）", "(": "（", "]": "］", "[": "［",
                              "〈": "「", "〉": "」"})
_FURIGANA_RE = re.compile(r"\{([^{}|]{1,10})\|([぀-ヿー]{1,20})\}")
_STAR_RE = re.compile(r"★(.{1,60}?)★|★(.{1,30})")


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text or "")


def brackets(text: str) -> str:
    s = nfc(text).translate(_BRACKET_MAP)
    s = re.sub(r"[ \t]{2,}", " ", s)
    return re.sub(r" +\n", "\n", s)


def stars(text: str) -> tuple[str, list[str]]:
    """Tách đoạn ★...★ / ★ đầu dòng thành notes, không lẫn content."""
    notes = []
    def _take(m):
        seg = (m.group(1) if m.group(1) is not None else m.group(2)).strip()
        if seg:
            notes.append(seg)
        return ""
    return _STAR_RE.sub(_take, text).strip(), notes


def furigana_spans(text: str) -> tuple[str, list, list]:
    """Chuẩn {漢字|かな}: giữ nguyên chuỗi, trả spans; sai mẫu → disputed."""
    spans, bad = [], []
    for m in _FURIGANA_RE.finditer(text):
        spans.append({"kanji": m.group(1), "kana": m.group(2),
                      "start": m.start(), "end": m.end()})
    for m in re.finditer(r"\{[^{}]*\}", text):
        if not _FURIGANA_RE.fullmatch(m.group(0)):
            bad.append(m.group(0)[:20])
    return text, spans, bad


def kanji_audit(text: str) -> tuple[str, list[str], list[str]]:
    """Soát chữ Hán: seed → map; đa nghĩa / ngoài JIS X 0208 → disputed.

    Trả (text_mới, mapped[(简→日)], disputed[chữ]).
    Cấm OpenCC mù: chỉ map đúng seed 1–1, còn lại gắn disputed.
    """
    mapped, disputed, out = [], [], []
    for ch in text:
        if not is_cjk(ch):
            out.append(ch)
            continue
        if ch in SEED_SIMPLIFIED_TO_JP:
            jp = SEED_SIMPLIFIED_TO_JP[ch]
            mapped.append(f"{ch}→{jp}")
            out.append(jp)
            continue
        if ch in AMBIGUOUS or not in_jis_x0208(ch):
            if ch not in disputed:
                disputed.append(ch)
            out.append(ch)
            continue
        out.append(ch)  # kanji Nhật chuẩn (JIS X 0208) giữ nguyên
    return "".join(out), mapped, disputed


def clean_text(text: str) -> dict:
    """Chạy đủ 5 bước + furigana. Trả {text, stars_notes, furigana, bad_furigana,
    mapped, disputed}."""
    s = brackets(text)
    s, star_notes = stars(s)
    s, mapped, disputed = kanji_audit(s)
    _, spans, bad_furi = furigana_spans(s)
    disputed = disputed + [f"furigana sai mẫu: {b}" for b in bad_furi]
    return {"text": s, "stars_notes": star_notes, "furigana": spans,
            "mapped": mapped, "disputed": disputed}
