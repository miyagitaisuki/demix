"""Kiểm tra Kanji thuộc JIS X 0208 bằng codec euc_jp (không cần bảng ngoài).

euc_jp mã hoá JIS X 0208 (2 byte 0xA1–0xFE) + JIS X 0212 (dấu hiệu byte đầu
0x8F). Quy tắc: 1 byte (ASCII/halfwidth) → True; 2 byte không 0x8F → X 0208;
3 byte trở lên / bắt đầu 0x8F / lỗi encode → ngoài X 0208.
"""
from __future__ import annotations


def in_jis_x0208(ch: str) -> bool:
    if len(ch) != 1:
        raise ValueError("chỉ kiểm tra 1 ký tự")
    try:
        b = ch.encode("euc_jp")
    except UnicodeEncodeError:
        return False
    if len(b) == 1:
        return True
    if len(b) == 2 and not b.startswith(b"\x8f"):
        return True
    return False


def is_cjk(ch: str) -> bool:
    o = ord(ch)
    return (0x4E00 <= o <= 0x9FFF) or (0x3400 <= o <= 0x4DBF) or (0xF900 <= o <= 0xFAFF)
