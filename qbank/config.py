"""Hằng số nghiệp vụ dùng chung (tách từ app.py — R3a bước 1, module lá).

KHÔNG chứa state đường dẫn (DB_PATH/TPL_DIR/MEDIA_DIR…) — state sẽ do runtime.py giữ.
"""
from __future__ import annotations

import os
import re
import sys

STATUSES = {"nhap": "Nháp", "da_duyet": "Đã duyệt", "ngung": "Ngưng dùng"}  # chỉ câu "da_duyet" được ra đề

MEDIA_EXT = {"png": "image", "jpg": "image", "jpeg": "image", "gif": "image", "webp": "image",
             "mp3": "audio", "wav": "audio", "ogg": "audio", "m4a": "audio"}

MEDIA_MAX = {"image": 5 * 1024 * 1024, "audio": 15 * 1024 * 1024}

MEDIA_NAME = re.compile(r"[a-f0-9]{32}\.(png|jpe?g|gif|webp|mp3|wav|ogg|m4a)")

BLOOM = {1: "Biết", 2: "Hiểu", 3: "Vận dụng", 4: "Phân tích", 5: "Đánh giá"}

LETTERS = "ABCDEFGHIJKL"  # tối đa 12 phương án (nối tiêu đề); TN thường vẫn tối đa 8

QTYPES = ("TN", "DS", "DT", "TL")  # trắc nghiệm, đúng/sai, điền từ, tự luận

JLPT_LEVELS = ("N5", "N4", "N3", "N2", "N1")  # R2: phân loại JLPT trên câu hỏi (rỗng = chưa phân loại)

TFNG_TAG = ",tfng,"

TFNG_OPTIONS = ("正（真）", "誤（偽）", "情報なし（書かれていない）")

MATCH_TAG = "noitieude"

MATCH_MAX_OPTIONS = 12

def has_tag(it, name):
    return name in [str(t).lower() for t in (it.get("tags") or [])]

def is_match(it):
    return it.get("qtype") == "TN" and has_tag(it, MATCH_TAG)

LABEL_TAG = "ghinhan"

DEFAULT_COURSE = "Chưa phân loại"  # R3a: khoá học mặc định (chuyển từ app.py)

LABEL_HINT = "Nhìn hình và ghi tên đúng cho vị trí được đánh số."

def is_label(it):
    return it.get("qtype") == "DT" and has_tag(it, LABEL_TAG)


__all__ = ['BLOOM', 'DEFAULT_COURSE', 'JLPT_LEVELS', 'LABEL_HINT', 'LABEL_TAG', 'LETTERS', 'MATCH_MAX_OPTIONS', 'MATCH_TAG', 'MEDIA_EXT', 'MEDIA_MAX', 'MEDIA_NAME', 'QTYPES', 'STATUSES', 'TFNG_OPTIONS', 'TFNG_TAG', 'has_tag', 'is_label', 'is_match']  # R3a: chỉ tên do module định nghĩa (không re-export import)
