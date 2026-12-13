"""Danh mục dạng bài + kỹ năng (tách từ app.py — R3a bước 3, module lá).

Gọi CSDL qua `import db` + `db.q(...)` — không from-import để test patch `db.q` ăn chắc.
State đường dẫn đọc qua `runtime.*` tại thời điểm gọi.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from contextlib import closing

import db
import runtime
from config import *  # noqa: F401,F403  hằng nghiệp vụ (không phải hàm bị patch)

SKILLS = {"kanji": "Chữ Hán", "tuvung": "Từ vựng", "nguphap": "Ngữ pháp", "hoithoai": "Hội thoại",
          "doc": "Đọc hiểu", "nghe": "Nghe hiểu", "viet": "Viết", "chuyennganh": "Chuyên ngành", "khac": "Khác"}
# (mã, kỹ năng, tên, hình thức mặc định, thẻ đi kèm)
BUILTIN_TASKS = [
    ("kanji-doc", "kanji", "漢字読み – Chọn cách đọc chữ Hán", "TN", ""),
    ("kanji-viet", "kanji", "表記 – Chọn cách viết chữ Hán", "TN", ""),
    ("tv-ngucanh", "tuvung", "文脈規定 – Chọn từ hợp ngữ cảnh", "TN", ""),
    ("tv-dongnghia", "tuvung", "言い換え類義 – Chọn từ/câu đồng nghĩa", "TN", ""),
    ("tv-cachdung", "tuvung", "用法 – Chọn câu dùng từ đúng", "TN", ""),
    ("tv-taotu", "tuvung", "語形成 – Tạo từ (tiền tố, hậu tố)", "TN", ""),
    ("np-chon", "nguphap", "文法形式の判断 – Chọn mẫu ngữ pháp điền chỗ trống", "TN", ""),
    ("np-trotu", "nguphap", "Chọn trợ từ", "TN", ""),
    ("np-ynghia", "nguphap", "Ý nghĩa / cách dùng mẫu câu", "TN", ""),
    ("np-sapxep", "nguphap", "文の組み立て – Sắp xếp câu (★)", "TN", ""),
    ("np-doanvan", "nguphap", "文章の文法 – Ngữ pháp trong đoạn văn", "TN", ""),
    ("np-timloi", "nguphap", "Tìm lỗi sai", "TN", ""),
    ("np-dungsai", "nguphap", "Phán đoán câu đúng / sai", "DS", ""),
    ("ht-dap", "hoithoai", "Chọn câu đáp phù hợp", "TN", ""),
    ("doc-noidung", "doc", "内容理解 – Hiểu nội dung", "TN", ""),
    ("doc-thongtin", "doc", "情報検索 – Tìm thông tin (thông báo, bảng biểu)", "TN", ""),
    ("doc-tieude", "doc", "Chọn tiêu đề cho đoạn", "TN", MATCH_TAG),
    ("doc-tfng", "doc", "Đúng / Sai / Không có thông tin", "TN", "TFNG"),
    ("doc-tonghop", "doc", "統合理解 – So sánh hai bài", "TN", ""),
    ("doc-chutruong", "doc", "主張理解 – Luận điểm tác giả", "TN", ""),
    ("doc-dungsai", "doc", "Đúng / sai theo bài đọc", "DS", ""),
    ("doc-dien", "doc", "Điền tóm tắt / bảng theo bài", "DT", ""),
    ("doc-ghinhan", "doc", "Ghi nhãn sơ đồ", "DT", LABEL_TAG),
    ("nghe-kadai", "nghe", "課題理解 – Hiểu nhiệm vụ", "TN", ""),
    ("nghe-point", "nghe", "ポイント理解 – Nắm ý chính", "TN", ""),
    ("nghe-gaiyo", "nghe", "概要理解 – Hiểu khái quát", "TN", ""),
    ("nghe-hatsuwa", "nghe", "発話表現 – Chọn cách nói", "TN", ""),
    ("nghe-sokuji", "nghe", "即時応答 – Đáp lời ngay", "TN", ""),
    ("nghe-tonghop", "nghe", "統合理解 – Nghe tổng hợp", "TN", ""),
    ("viet-sakubun", "viet", "作文 – Viết đoạn văn", "TL", ""),
    ("viet-traloi", "viet", "Trả lời câu hỏi", "TL", ""),
    ("viet-vietlai", "viet", "Viết lại câu (kính ngữ, sửa lỗi)", "TL", ""),
    ("cn-kienthuc", "chuyennganh", "Kiến thức chuyên ngành", "TN", ""),
]
TASK_TAGS = {c: (t, tag) for c, _, _, t, tag in BUILTIN_TASKS if tag}  # dạng bài -> (hình thức, thẻ quy định cách in/chấm)
TASK_CODE = re.compile(r"[a-z0-9][a-z0-9-]{1,29}")


def task_catalog():
    """Danh mục dạng bài: dựng sẵn + do giáo viên thêm. [{code, skill, skill_name, name, qtype, tag, builtin}]"""
    out = [{"code": c, "skill": s, "skill_name": SKILLS[s], "name": n, "qtype": t, "tag": tag, "builtin": True}
           for c, s, n, t, tag in BUILTIN_TASKS]
    for r in db.q("SELECT code, skill, name, qtype FROM task_types ORDER BY id", fetch=True):
        out.append({"code": r["code"], "skill": r["skill"], "skill_name": SKILLS.get(r["skill"], r["skill"]),
                    "name": r["name"], "qtype": r["qtype"], "tag": "", "builtin": False})
    return out


def task_map():
    return {t["code"]: t for t in task_catalog()}


def add_task_type(body):
    """Thêm dạng bài riêng. Mã tự sinh từ kỹ năng nếu không nhập."""
    name = re.sub(r"\s+", " ", str(body.get("name", ""))).strip()[:80]
    skill = str(body.get("skill", "khac"))
    qtype = str(body.get("qtype", "TN")).upper()
    if not name:
        raise ValueError("Thiếu tên dạng bài")
    if skill not in SKILLS:
        raise ValueError("Kỹ năng không hợp lệ")
    if qtype not in QTYPES:
        raise ValueError("Hình thức phải là TN, DS, DT hoặc TL")
    tasks = task_map()
    if any(t["name"].lower() == name.lower() for t in tasks.values()):
        raise ValueError("Đã có dạng bài cùng tên")
    code = str(body.get("code", "")).strip().lower()
    if code:
        if not TASK_CODE.fullmatch(code):
            raise ValueError("Mã dạng bài chỉ gồm chữ thường không dấu, số và gạch nối (2–30 ký tự)")
        if code in tasks:
            raise ValueError("Mã dạng bài đã có")
    else:
        n = 1
        while f"{skill}-rieng{n}" in tasks:
            n += 1
        code = f"{skill}-rieng{n}"
    db.q("INSERT INTO task_types(code, skill, name, qtype) VALUES(?,?,?,?)", (code, skill, name, qtype))
    return code


def delete_task_type(code):
    if code in {t[0] for t in BUILTIN_TASKS}:
        raise ValueError("Dạng bài dựng sẵn không xóa được")
    n = db.q("SELECT COUNT(*) AS n FROM questions WHERE task=?", (code,), True)[0]["n"]
    if n:
        raise ValueError(f"Còn {n} câu thuộc dạng bài này; đổi dạng bài của các câu đó trước")
    db.q("DELETE FROM task_types WHERE code=?", (code,))


def resolve_task(value):
    """Mã hoặc tên dạng bài (không phân biệt hoa thường) -> mã; '' nếu để trống."""
    v = re.sub(r"\s+", " ", str(value or "")).strip()
    if not v:
        return ""
    tasks = task_map()
    if v.lower() in tasks:
        return v.lower()
    for t in tasks.values():
        if t["name"].lower() == v.lower() or t["name"].split(" – ")[0].lower() == v.lower():
            return t["code"]
    raise ValueError(f"Dạng bài '{v}' không có trong danh mục")


_RUBY = re.compile(r"\{([^|{}]*)\|[^{}]*\}")
_KANA_ONLY = re.compile(r"^[぀-ヿ\s・ー〜～（）()]+$")
_BLANK = re.compile(r"（\s*）|\(\s*\)|＿|_{2,}|★")


def guess_task(qtype, content, options, tags="", passage="", textbook="", has_audio=False):
    """Đoán dạng bài từ câu lệnh, phương án, đoạn văn, thẻ và giáo trình. '' = không đoán được.
    Dùng khi nâng cấp CSDL và khi lưu câu chưa chọn dạng bài; giáo viên sửa lại được."""
    text = _RUBY.sub(r"\1", content or "")
    opts = [_RUBY.sub(r"\1", str(o)) for o in options or []]
    p = _RUBY.sub(r"\1", passage or "")
    t = (tags or "").lower()
    if qtype == "TN" and ",tfng," in t:
        return "doc-tfng"
    if qtype == "TN" and f",{MATCH_TAG}," in t:
        return "doc-tieude"
    if qtype == "DT" and f",{LABEL_TAG}," in t:
        return "doc-ghinhan"
    listening = has_audio or "nghe" in (textbook or "").lower() or "ra-de-nghe" in t or "聴解" in p
    if listening and qtype == "TN":
        if "へんじ" in text or "返事" in text:
            return "nghe-sokuji"
        if "なんと" in text and "いいますか" in text.replace("言", "い"):
            return "nghe-hatsuwa"
        if "まず" in text or "このあと" in text or "この後" in text:
            return "nghe-kadai"
        return "nghe-point"
    if qtype == "TL":
        if re.search(r"\d+\s*[〜~～-]?\s*\d*\s*字", text):
            return "viet-sakubun"
        if re.search(r"書き換え|書きかえ|直し|言い換え", text):
            return "viet-vietlai"
        return "viet-traloi"
    if qtype == "DT":
        return "doc-dien" if passage else "doc-dien"
    if qtype == "DS":
        return "doc-dungsai" if passage else "np-dungsai"
    # TN
    if passage:
        if re.search(r"[（(]\s*\d+\s*[）)]\s*に入る", text):
            return "np-doanvan"
        if p.lstrip("「『 ").startswith("■") or (re.search(r"料金|いくら", text) and re.search(r"料金|円", p)):
            return "doc-thongtin"
        return "doc-noidung"
    filled = [o for o in opts if o.strip()]
    if re.search(r"読み方|読みを|訓読み|音読み", text) or \
            ("<u>" in text and filled and all(_KANA_ONLY.match(o) for o in filled)):
        return "kanji-doc"
    if "漢字で書" in text or ("<u>" in text and filled and not any(_KANA_ONLY.match(o) for o in filled)):
        return "kanji-viet"
    if re.search(r"じゅんばん|順番|ならべ|並べ|sắp xếp", text, re.I) or len(re.findall(r"\s/\s", text)) >= 2:
        return "np-sapxep"
    if re.search(r"間違|まちがい", text):
        return "np-timloi"
    if re.search(r"chọn cách (chào|nói|trả lời|đáp)", text, re.I):
        return "ht-dap"
    if re.search(r"意味|気持ち|どんな(時|とき|場合|場面)|言い換え|同じ", text) or \
            re.search(r"câu nào|chọn câu|đúng ngữ pháp|diễn đạt|cùng nghĩa|nghĩa là", text, re.I):
        return "np-ynghia"
    if "chuyên ngành" in (textbook or "").lower() or "thương mại" in (textbook or "").lower():
        return "cn-kienthuc"
    if "kanji" in (textbook or "").lower() and _BLANK.search(text):
        return "tv-ngucanh"
    if _BLANK.search(text):
        if filled and all(len(o.strip()) <= 2 for o in filled):
            return "np-trotu"
        return "np-chon"
    if "どれ" in text:  # 「…」について正しいものはどれですか: hỏi về câu/mẫu câu
        return "np-ynghia"
    if re.search(r"(^|\n)\s*[AＡ]\s*[:：]", text) or re.search(r"(か|ですか|ますか)。?\s*$", text):
        return "ht-dap"
    return ""


def classify_all(only_empty=True):
    """Gán dạng bài cho câu chưa có (only_empty) hoặc mọi câu. Trả về số câu đã gán."""
    rows = db.q("""SELECT qs.id, qs.qtype, qs.content, qs.options, qs.tags, qs.media, qs.task, t.name AS textbook,
                COALESCE(p.content, qs.passage, '') AS ptext, COALESCE(p.media, '[]') AS pmedia
                FROM questions qs JOIN chapters ch ON ch.id = qs.chapter_id JOIN textbooks t ON t.id = ch.textbook_id
                LEFT JOIN passages p ON p.id = qs.passage_id""" + (" WHERE qs.task = ''" if only_empty else ""), fetch=True)
    guessed = {}
    for r in rows:
        audio = any(m.get("kind") == "audio" for m in json.loads(r["media"] or "[]") + json.loads(r["pmedia"] or "[]"))
        guessed[r["id"]] = guess_task(r["qtype"], r["content"], json.loads(r["options"] or "[]"), r["tags"], r["ptext"],
                                      r["textbook"], audio)
    # một đoạn văn là một dạng bài: đoạn thông báo/bảng biểu có câu tra thông tin thì mọi câu hỏi nội dung của đoạn cũng là tra thông tin
    by_passage = {}
    for r in db.q("SELECT id, passage_id, task FROM questions WHERE passage_id IS NOT NULL", fetch=True):
        by_passage.setdefault(r["passage_id"], []).append((r["id"], guessed.get(r["id"], r["task"])))
    for items in by_passage.values():
        if any(t == "doc-thongtin" for _, t in items):
            for qid, t in items:
                if t == "doc-noidung" and qid in guessed:
                    guessed[qid] = "doc-thongtin"
    done = [(code, r["id"]) for r in rows for code in [guessed[r["id"]]] if code and code != r["task"]]
    if done:
        with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
            conn.executemany("UPDATE questions SET task=? WHERE id=?", done)
            conn.commit()
    return len(done)


__all__ = ['BUILTIN_TASKS', 'SKILLS', 'TASK_CODE', 'TASK_TAGS', '_BLANK', '_KANA_ONLY', '_RUBY', 'add_task_type', 'classify_all', 'delete_task_type', 'guess_task', 'resolve_task', 'task_catalog', 'task_map']  # R3a: chỉ tên do module định nghĩa (không re-export import)
