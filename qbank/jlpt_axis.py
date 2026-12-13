"""Trục phân loại JLPT của QBank (R2).

Ba tầng, từ thô đến mịn:

    JLPT level (N5..N1)
        └── 3 phần thi:  moji_goi · bunpou_dokkai · choukai
                └── 20 dạng bài (task code) — tất cả đều TRẮC NGHIỆM A–D

Module này là **nguồn sự thật duy nhất** cho trục đó: UI, bộ nhập liệu, mẫu Word,
bộ rút đề và migration đều đọc từ đây. Không nơi nào được tự khai lại danh sách phần/dạng.
"""

from __future__ import annotations

#: Ba phần thi JLPT (thứ tự chuẩn của đề).
PARTS = ("moji_goi", "bunpou_dokkai", "choukai")

PART_LABELS = {
    "moji_goi": "文字・語彙 (Chữ Hán & Từ vựng)",
    "bunpou_dokkai": "文法・読解 (Ngữ pháp & Đọc hiểu)",
    "choukai": "聴解 (Nghe hiểu)",
}

PART_ORDER = {p: i for i, p in enumerate(PARTS)}

#: 20 dạng bài trắc nghiệm, nhóm theo phần. (code, tên hiển thị, phần)
TASKS = (
    ("kanji-doc", "漢字読み – Chọn cách đọc chữ Hán", "moji_goi"),
    ("kanji-viet", "表記 – Chọn cách viết chữ Hán", "moji_goi"),
    ("tv-ngucanh", "文脈規定 – Chọn từ hợp ngữ cảnh", "moji_goi"),
    ("tv-dongnghia", "言い換え類義 – Chọn từ/câu đồng nghĩa", "moji_goi"),
    ("tv-cachdung", "用法 – Chọn câu dùng từ đúng", "moji_goi"),
    ("np-chon", "文法形式の判断 – Chọn mẫu ngữ pháp điền chỗ trống", "bunpou_dokkai"),
    ("np-sapxep", "文の組み立て – Sắp xếp câu (★)", "bunpou_dokkai"),
    ("np-doanvan", "文章の文法 – Ngữ pháp trong đoạn văn", "bunpou_dokkai"),
    ("np-timloi", "Tìm lỗi sai", "bunpou_dokkai"),
    ("doc-noidung", "内容理解 – Hiểu nội dung", "bunpou_dokkai"),
    ("doc-thongtin", "情報検索 – Tìm thông tin (thông báo, bảng biểu)", "bunpou_dokkai"),
    ("doc-tieude", "Chọn tiêu đề cho đoạn", "bunpou_dokkai"),
    ("doc-tonghop", "統合理解 – So sánh hai bài", "bunpou_dokkai"),
    ("doc-chutruong", "主張理解 – Luận điểm tác giả", "bunpou_dokkai"),
    ("nghe-kadai", "課題理解 – Hiểu nhiệm vụ", "choukai"),
    ("nghe-point", "ポイント理解 – Nắm ý chính", "choukai"),
    ("nghe-gaiyo", "概要理解 – Hiểu khái quát", "choukai"),
    ("nghe-hatsuwa", "発話表現 – Chọn cách nói", "choukai"),
    ("nghe-sokuji", "即時応答 – Đáp lời ngay", "choukai"),
    ("nghe-tonghop", "統合理解 – Nghe tổng hợp", "choukai"),
)

TASK_TO_PART = {code: part for code, _, part in TASKS}
TASK_NAME = {code: name for code, name, _ in TASKS}
TASKS_BY_PART = {p: tuple(c for c, _, part in TASKS if part == p) for p in PARTS}

#: Dạng bài đã bỏ khỏi trục mới (không trắc nghiệm A–D) -> trạng thái xử lý khi chuyển dữ liệu.
REMOVED_TASKS = {
    "np-dungsai": "đúng/sai (DS) — không còn trong trục mới",
    "doc-dungsai": "đúng/sai theo bài đọc (DS)",
    "doc-dien": "điền tóm tắt/bảng (DT)",
    "doc-ghinhan": "ghi nhãn sơ đồ (DT)",
    "viet-sakubun": "tự luận (TL)",
    "viet-traloi": "tự luận trả lời ngắn (TL)",
    "viet-vietlai": "tự luận viết lại câu (TL)",
}

#: Dạng cũ bị gộp vào dạng mới (giữ nội dung, chỉ đổi nhãn).
LEGACY_TASK_MAP = {
    "np-trotu": "np-chon",
    "np-ynghia": "np-chon",
    "tv-taotu": "tv-ngucanh",
    "doc-tfng": "doc-noidung",
    "ht-dap": "nghe-hatsuwa",
}

#: Khung câu theo cấp độ: {level: {part: {task: số câu}}}. Dùng để rút đề và cho UI cấu hình.
JLPT_BLUEPRINTS = {
    "N5": {
        "moji_goi": {"kanji-doc": 7, "kanji-viet": 5, "tv-ngucanh": 6, "tv-dongnghia": 3, "tv-cachdung": 4},
        "bunpou_dokkai": {"np-chon": 9, "np-sapxep": 4, "np-doanvan": 3, "doc-noidung": 6, "doc-thongtin": 4},
        "choukai": {"nghe-kadai": 8, "nghe-point": 6, "nghe-hatsuwa": 5, "nghe-sokuji": 5},
    },
    "N4": {
        "moji_goi": {"kanji-doc": 9, "kanji-viet": 6, "tv-ngucanh": 8, "tv-dongnghia": 4, "tv-cachdung": 8},
        "bunpou_dokkai": {"np-chon": 12, "np-sapxep": 5, "np-doanvan": 4, "doc-noidung": 5,
                          "doc-thongtin": 5, "doc-chutruong": 4},
        "choukai": {"nghe-kadai": 8, "nghe-point": 7, "nghe-gaiyo": 4, "nghe-hatsuwa": 4, "nghe-sokuji": 5},
    },
    "N3": {
        "moji_goi": {"kanji-doc": 8, "kanji-viet": 6, "tv-ngucanh": 11, "tv-dongnghia": 5, "tv-cachdung": 5},
        "bunpou_dokkai": {"np-chon": 13, "np-sapxep": 5, "np-doanvan": 5, "doc-noidung": 6,
                          "doc-thongtin": 4, "doc-chutruong": 6, "doc-tonghop": 3},
        "choukai": {"nghe-kadai": 6, "nghe-point": 6, "nghe-gaiyo": 3, "nghe-hatsuwa": 4,
                    "nghe-sokuji": 8, "nghe-tonghop": 2},
    },
    "N2": {
        "moji_goi": {"kanji-doc": 5, "kanji-viet": 5, "tv-ngucanh": 12, "tv-dongnghia": 5, "tv-cachdung": 5},
        "bunpou_dokkai": {"np-chon": 12, "np-sapxep": 5, "np-doanvan": 5, "doc-noidung": 9,
                          "doc-thongtin": 4, "doc-chutruong": 6, "doc-tonghop": 3},
        "choukai": {"nghe-kadai": 5, "nghe-point": 6, "nghe-gaiyo": 5, "nghe-hatsuwa": 4,
                    "nghe-sokuji": 8, "nghe-tonghop": 4},
    },
    "N1": {
        "moji_goi": {"kanji-doc": 6, "kanji-viet": 5, "tv-ngucanh": 10, "tv-dongnghia": 6, "tv-cachdung": 6},
        "bunpou_dokkai": {"np-chon": 12, "np-sapxep": 5, "np-doanvan": 5, "doc-noidung": 9,
                          "doc-thongtin": 2, "doc-chutruong": 8, "doc-tonghop": 4},
        "choukai": {"nghe-kadai": 6, "nghe-point": 7, "nghe-gaiyo": 6, "nghe-hatsuwa": 3,
                    "nghe-sokuji": 6, "nghe-tonghop": 4},
    },
}

LEVELS = tuple(JLPT_BLUEPRINTS.keys())


def task_to_part(task: str) -> str:
    """Mã dạng bài -> phần thi; rỗng nếu dạng đã bỏ (cần chuyển dữ liệu)."""
    return TASK_TO_PART.get((task or "").strip(), "")


def part_of_level(level: str) -> tuple[str, ...]:
    return PARTS


def blueprint(level: str) -> dict:
    """Khung câu của một cấp độ (copy, tránh người gọi sửa dữ liệu gốc)."""
    lvl = (level or "").strip().upper()
    if lvl not in JLPT_BLUEPRINTS:
        raise ValueError(f"JLPT level không hợp lệ: {level!r} (chỉ N1..N5)")
    return {p: dict(JLPT_BLUEPRINTS[lvl].get(p, {})) for p in PARTS}


def blueprint_total(level: str) -> int:
    return sum(sum(tasks.values()) for tasks in blueprint(level).values())


def part_total(level: str, part: str) -> int:
    if part not in PARTS:
        raise ValueError(f"phần thi không hợp lệ: {part!r}")
    return sum(blueprint(level).get(part, {}).values())


def tasks_of_part(part: str) -> tuple[str, ...]:
    if part not in PARTS:
        raise ValueError(f"phần thi không hợp lệ: {part!r}")
    return TASKS_BY_PART[part]


def is_mcq_task(task: str) -> bool:
    """Dạng còn dùng trong trục mới (tất cả đều A–D)."""
    return task_to_part(task) != ""


def removed_task_reason(task: str) -> str:
    return REMOVED_TASKS.get((task or "").strip(), "")
