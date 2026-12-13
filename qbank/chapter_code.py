"""Chuẩn hoá mã chương giữa hai lớp tên gọi.

CSDL (bảng ``chapters``) dùng cột ``code``. Lớp API/JSON lại quen gọi ``chapter_code``.
Trước đây mỗi chỗ đọc một kiểu, có chỗ nhận mờ ``chapter_code or code`` và có chỗ đọc
cứng ``chapter_code`` khiến payload gửi ``code`` bị mất chương mà không báo lỗi.

Từ PR-R1: mọi nơi đọc mã chương từ dict đều đi qua :func:`normalize_chapter_code`.
- ``strict=False`` (mặc định): không có mã thì trả ``""`` (giữ tương thích dữ liệu cũ).
- ``strict=True``: không có mã thì ném ``ValueError`` để lỗi lộ ra thay vì bị che.
"""

from __future__ import annotations

from typing import Any, Mapping

#: Các khoá được chấp nhận, theo thứ tự ưu tiên.
CHAPTER_CODE_KEYS = ("chapter_code", "code")


def normalize_chapter_code(item: Mapping[str, Any] | None, *, strict: bool = False) -> str:
    """Trả về mã chương đã chuẩn hoá (strip, upper) từ dict bất kỳ.

    Nhận cả ``chapter_code`` và ``code``; giá trị rỗng/None được coi là thiếu.
    """
    if not item:
        if strict:
            raise ValueError("Thiếu mã chương: cần 'chapter_code' hoặc 'code'")
        return ""
    for key in CHAPTER_CODE_KEYS:
        raw = item.get(key)
        if raw is None:
            continue
        value = str(raw).strip()
        if value:
            return value.upper()
    if strict:
        raise ValueError("Thiếu mã chương: cần 'chapter_code' hoặc 'code'")
    return ""
