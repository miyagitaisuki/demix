"""Kiểm tra dữ liệu, trùng lặp, câu gần giống (tách từ app.py — R3a bước 4).

Gọi CSDL qua `import db` + `db.q(...)`, dạng bài qua `import tasks` + `tasks.*(...)`
— không from-import hàm bị patch. State đọc qua `runtime.*` tại call time.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from contextlib import closing
from difflib import SequenceMatcher

import db
import runtime
import tasks

# --- hằng validation (chuyển từ app.py để validation tự đủ, R3a bước 4) ---
TEXTTS_ENGINES = ("voicevox", "aivis", "edge")

SPEAKER_LINE = re.compile(r"(?m)^\s*([^\n:：]{1,12})\s*[:：]")

DUP_IGNORE = re.compile(r"[\s。、，．,.!?！？「」『』“”\"'()（）]+")

_COMMON_NAME_KANJI = set("田中山田木村佐藤鈴木小川高橋渡部伊藤")

_FORBIDDEN_LINGUISTIC_TERMS = (
    "主語", "目的語", "修飾語", "修飾", "品詞", "活用形", "機能語", "終助詞",
    "敬体", "常体", "受け手", "話し手", "媒介", "反対語", "同義語",
    "違いは何ですか", "文法の誤り", "文法的に正しい", "文法的に誤っている",
    "説明しなさい", "なぜですか",
)

_AMBIGUOUS_PRONOUNS = ("筆者", "話し手", "その人", "この人", "あの人", "彼女")

_N5_OVERLEVEL_HINTS = ("いらっしゃる", "おっしゃる", "まいる", "いたす", "ざるをえない", "ことになっている")

SIMILAR_THRESHOLD = 0.9  # R3a: ngưỡng trùng gần giống (giữ nguyên giá trị app.py)
from config import *  # noqa: F401,F403  hằng nghiệp vụ

def normalize_ds(ans, n):
    """Đáp án đúng/sai: 'Đ S Đ' / 'DSD' / 'Đ,S,Đ' -> 'DSD' (D = Đúng, S = Sai), đủ n ý."""
    letters = [("D" if c in "ĐD" else "S") for c in ans.upper() if c in "ĐDS"]
    if len(letters) != n:
        raise ValueError(f"Đáp án đúng/sai cần đủ {n} ý (Đ hoặc S)")
    return "".join(letters)

def norm_tags(value):
    """Thẻ từ chuỗi "a, b" hoặc danh sách -> chuỗi lưu ",a,b,". Bỏ trùng (không phân biệt hoa thường), tối đa 15 thẻ."""
    if isinstance(value, str):
        parts = re.split(r"[,;，]", value)
    else:
        parts = [str(x) for x in (value or [])]
    out, seen = [], set()
    for t in parts:
        t = re.sub(r"\s+", " ", t).strip()[:30]
        if not t or t.lower() in seen:
            continue
        if len(out) >= 15:
            raise ValueError("Mỗi câu tối đa 15 thẻ")
        seen.add(t.lower())
        out.append(t)
    return "," + ",".join(out) + "," if out else ""

def norm_media(value):
    """Danh sách file đính kèm câu: chỉ nhận file đã có trong thư mục media."""
    out = []
    for m in value or []:
        f = str((m or {}).get("file", ""))
        if not MEDIA_NAME.fullmatch(f) or not os.path.isfile(os.path.join(runtime.MEDIA_DIR, f)):
            raise ValueError("File đính kèm không còn tồn tại, hãy tải lên lại")
        item = {"kind": MEDIA_EXT[f.rsplit(".", 1)[1]], "file": f, "name": str(m.get("name", f))[:120]}
        tts = norm_tts(m.get("tts"))
        if tts and item["kind"] == "audio":
            item["tts"] = tts
        out.append(item)
    if len(out) > 4:
        raise ValueError("Mỗi câu tối đa 4 file đính kèm")
    return out

def norm_tts(value):
    """Kịch bản đã dùng để tạo file nghe bằng textts (lưu kèm file để sửa và tạo lại)."""
    if not isinstance(value, dict) or not str(value.get("script", "")).strip():
        return None
    engine = value.get("engine") if value.get("engine") in TEXTTS_ENGINES else "aivis"
    level = value.get("level") if value.get("level") in ("N5", "N4", "N3", "N2", "N1") else ""
    return {"script": str(value["script"]).strip()[:5000], "engine": engine, "level": level}

def tags_list(stored):
    return [t for t in (stored or "").split(",") if t]

def is_dialogue(*texts):
    labels = set()
    for t in texts:
        for m in SPEAKER_LINE.finditer(t or ""):
            lab = m.group(1).strip().lower()
            if lab and not re.match(r"^(câu|bài|đáp|phần|\d)", lab):
                labels.add(lab)
    return len(labels) >= 2

def clean_question(data):
    try:
        chapter_id = int(data.get("chapter_id", 0))
    except (TypeError, ValueError):
        raise ValueError("Thiếu chương của câu hỏi")
    if not db.q("SELECT id FROM chapters WHERE id=?", (chapter_id,), True):
        raise ValueError("Chương không tồn tại")
    content = str(data.get("content", "")).strip()
    qtype = str(data.get("qtype", "TN")).upper()
    try:
        bloom = int(data.get("bloom", 1))
    except (TypeError, ValueError):
        raise ValueError("Mức Bloom phải là số 1-5")
    options = [str(o).strip() for o in data.get("options", []) if str(o).strip()]
    answer = str(data.get("answer", "")).strip()
    if qtype == "TN":
        answer = answer.upper()
    solution = str(data.get("solution", "")).strip()
    transcript = str(data.get("transcript") or "").strip()[:8000]
    translation = str(data.get("translation") or "").strip()[:8000]
    if not content:
        raise ValueError("Thiếu nội dung câu hỏi")
    if not 1 <= bloom <= 5:
        raise ValueError("Mức Bloom phải từ 1 đến 5")
    if qtype not in QTYPES:
        raise ValueError("Loại câu phải là TN, DS, DT hoặc TL")
    tags_norm = norm_tags(data.get("tags", ""))
    passage = str(data.get("passage", "")).strip()
    media = norm_media(data.get("media") or [])
    jlpt_level = str(data.get("jlpt_level") or "").strip().upper()
    if jlpt_level and jlpt_level not in JLPT_LEVELS:
        raise ValueError("JLPT phải là N5, N4, N3, N2, N1 hoặc để trống")
    section = str(data.get("section") or "").strip().lower()[:32]
    task = tasks.resolve_task(data.get("task"))
    if not task:  # chưa chọn dạng bài: đoán từ câu lệnh, phương án, đoạn văn, giáo trình
        tb = db.q("SELECT t.name FROM chapters ch JOIN textbooks t ON t.id = ch.textbook_id WHERE ch.id=?", (chapter_id,), True)
        audio = any(m["kind"] == "audio" for m in media) or \
            any(m.get("kind") == "audio" for m in (data.get("passage_media") or []) if isinstance(m, dict))
        task = tasks.guess_task(qtype, content, options, tags_norm, passage, (tb[0].get("name") or "") if tb else "", audio)
    t_qtype, t_tag = tasks.TASK_TAGS.get(task, ("", ""))
    if t_tag and t_qtype == qtype and f",{t_tag.lower()}," not in tags_norm.lower():
        tags_norm = norm_tags(tags_list(tags_norm) + [t_tag])  # dạng bài có thẻ đi kèm (TFNG, nối tiêu đề, ghi nhãn)
    try:
        word_limit = int(data.get("word_limit") or 0)
    except (TypeError, ValueError):
        raise ValueError("Giới hạn số từ phải là số nguyên")
    if qtype != "DT":
        word_limit = 0  # chỉ điền từ mới có giới hạn số từ
    if qtype == "TN" and TFNG_TAG in tags_norm.lower():
        # Đúng / sai / không có thông tin (kiểu IELTS): 3 phương án cố định, đáp án là A, B hoặc C
        options = list(TFNG_OPTIONS)
        if answer not in LETTERS[:3]:
            raise ValueError("Đúng/Sai/Không có thông tin: đáp án là A (正), B (誤) hoặc C (情報なし)")
    if qtype == "TN":
        if len(options) < 2:
            raise ValueError("Trắc nghiệm cần ít nhất 2 phương án")
        limit = MATCH_MAX_OPTIONS if MATCH_TAG in tags_norm.lower() else 4  # R3c: A–D (nối tiêu đề giữ 12, chấm tay)
        if len(options) > limit:
            raise ValueError(f"Trắc nghiệm tối đa {limit} phương án (A–D, riêng nối tiêu đề {MATCH_MAX_OPTIONS})")
        if answer not in LETTERS[:len(options)]:
            raise ValueError("Đáp án không hợp lệ")
    elif qtype == "DS":
        if not 1 <= len(options) <= 8:
            raise ValueError("Đúng/sai cần từ 1 đến 8 ý")
        answer = normalize_ds(answer, len(options))
    elif qtype == "DT":
        if not answer:
            raise ValueError("Thiếu đáp án điền từ (nhiều đáp án chấp nhận cách nhau bằng |)")
        if word_limit and not 1 <= word_limit <= 20:
            raise ValueError("Giới hạn số từ điền từ phải từ 1 đến 20 (0 = không giới hạn)")
        options = []
    else:  # TL: giữ đáp án/gợi ý chấm nếu có
        options = []
    clo = str(data.get("clo", "")).strip()[:20]
    if not clo and is_dialogue(content, passage):  # câu đối đáp mặc định là CLO3
        clo = "CLO3"
    tags = tags_norm
    status = str(data.get("status") or "nhap")
    if status not in STATUSES:
        raise ValueError("Trạng thái phải là Nháp, Đã duyệt hoặc Ngưng dùng")
    raw = data.get("points")
    points = None
    if raw not in (None, ""):
        try:
            points = float(str(raw).replace(",", "."))
        except ValueError:
            raise ValueError("Điểm phải là số, ví dụ 0,5 hoặc 2")
        if not 0 < points <= 10:
            raise ValueError("Điểm của câu phải từ 0 đến 10")
    rubric = []  # tự luận: mỗi tiêu chí có điểm và mô tả cho mức 0-4
    if qtype == "TL":
        for crit in data.get("rubric") or []:
            text = str(crit.get("text", "")).strip()
            if not text:
                continue
            raw = crit.get("points")
            pts = None
            if raw not in (None, ""):
                try:
                    pts = float(str(raw).replace(",", "."))
                except ValueError:
                    raise ValueError("Điểm tiêu chí phải là số")
            levels = [str(x).strip() for x in (crit.get("levels") or [])][:5]
            levels += [""] * (5 - len(levels))
            rubric.append({"text": text, "points": pts, "levels": levels})
    return dict(chapter_id=chapter_id, bloom=bloom, qtype=qtype, content=content,
                options=json.dumps(options, ensure_ascii=False), answer=answer, solution=solution,
                transcript=transcript, translation=translation, passage=passage, points=points, clo=clo, tags=tags, media=json.dumps(media, ensure_ascii=False),
                status=status, rubric=json.dumps(rubric, ensure_ascii=False), word_limit=word_limit, task=task,
                jlpt_level=jlpt_level, section=section)

def dup_key(content, options):
    """Khóa so trùng: bỏ hoa/thường, khoảng trắng và dấu câu thông thường.
    Giữ ký hiệu toán học và chữ Nhật, chữ Hán (1+1 và 1-1 không còn bị coi là trùng)."""
    return DUP_IGNORE.sub("", (content + "".join(options)).lower())

def dup_index():
    """key -> [(id, chapter_id, nội dung)] cho toàn bộ ngân hàng."""
    index = {}
    for r in db.q("SELECT id, chapter_id, content, options FROM questions", fetch=True):
        key = dup_key(r["content"], json.loads(r["options"]))
        index.setdefault(key, []).append((r["id"], r["chapter_id"], r["content"]))
    return index

def check_duplicate(index, payload):
    """Trả về (trùng cùng chương, trùng chương khác) dựa trên chỉ mục."""
    key = dup_key(payload["content"], json.loads(payload["options"]))
    hits = index.get(key, [])
    same = [h for h in hits if h[1] == payload["chapter_id"]]
    other = [h for h in hits if h[1] != payload["chapter_id"]]
    return same, other, key

def similar_pairs(threshold=SIMILAR_THRESHOLD):
    """Các cặp câu cùng dạng có nội dung gần giống (không tính cặp trùng y hệt đã có mục riêng).
    Ứng viên lấy từ chỉ mục 3-ký-tự (chỉ cặp chung nhiều cụm 3 ký tự mới được so chi tiết),
    thay vì so mọi cặp; mỗi cụm quá phổ biến (> 300 câu) bị bỏ qua để tránh bùng nổ tổ hợp."""
    from difflib import SequenceMatcher
    from collections import defaultdict
    rows = db.q(db.QUESTION_SQL + " ORDER BY qs.id", fetch=True)
    keys = {r["id"]: dup_key(r["content"], json.loads(r["options"])) for r in rows}
    by_id = {r["id"]: r for r in rows}
    index = defaultdict(set)
    for r in rows:
        k = keys[r["id"]]
        if len(k) < 3:
            continue
        for g in {k[i:i + 3] for i in range(len(k) - 2)}:
            index[(r["qtype"], g)].add(r["id"])
    shared = defaultdict(int)
    for ids in index.values():
        if 2 <= len(ids) <= 300:
            ordered = sorted(ids)
            for i, a in enumerate(ordered):
                for b in ordered[i + 1:]:
                    shared[(a, b)] += 1
    pairs = []
    for (ia, ib), n in shared.items():
        a, b = by_id[ia], by_id[ib]
        ka, kb = keys[ia], keys[ib]
        if n < 3 or ka == kb or not ka or not kb:
            continue
        sm = SequenceMatcher(None, ka, kb, autojunk=False)
        if sm.real_quick_ratio() < threshold or sm.quick_ratio() < threshold:
            continue
        ratio = sm.ratio()
        if ratio >= threshold:
            pairs.append((ratio, a, b))
    pairs.sort(key=lambda t: -t[0])
    return [{"ratio": round(r, 3),
             "items": [{"id": a["id"], "code": a["code"], "chapter": a["chapter_label"],
                        "content": a["content"][:160]},
                       {"id": b["id"], "code": b["code"], "chapter": b["chapter_label"],
                        "content": b["content"][:160]}]} for r, a, b in pairs]

def similar_passage(chapter_id, text, threshold=SIMILAR_THRESHOLD):
    """Đoạn văn khác trong chương có nội dung gần giống nhất (>= threshold). Trả về (mã đoạn, tỷ lệ) hoặc None."""
    ka = dup_key(text, [])
    best = None
    for r in db.q("SELECT code, content FROM passages WHERE chapter_id=?", (int(chapter_id),), True):
        kb = dup_key(r["content"], [])
        if not ka or not kb:
            continue
        sm = SequenceMatcher(None, ka, kb, autojunk=False)
        if sm.real_quick_ratio() < threshold or sm.quick_ratio() < threshold:
            continue
        ratio = sm.ratio()
        if ratio >= threshold and (best is None or ratio > best[1]):
            best = (r["code"], ratio)
    return best

def _parse_scope(raw):
    """Đọc JSON phạm vi kiến thức của chương về cấu trúc chuẩn."""
    base = {"jlpt_level": "", "grammar_points": [], "vocab_whitelist": [],
            "kanji_list": [], "forbidden_patterns": [], "notes": ""}
    if not raw:
        return base
    try:
        data = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (ValueError, TypeError):
        return base
    if not isinstance(data, dict):
        return base
    out = dict(base)
    out["jlpt_level"] = str(data.get("jlpt_level") or "").strip().upper()
    for k in ("grammar_points", "vocab_whitelist", "kanji_list", "forbidden_patterns"):
        val = data.get(k) or []
        if isinstance(val, str):
            val = [x.strip() for x in re.split(r"[\n,;，、]+", val) if x.strip()]
        out[k] = [str(x).strip() for x in val if str(x).strip()]
    out["notes"] = str(data.get("notes") or "").strip()
    return out

def _clean_scope(data):
    """Chuẩn hóa scope từ request thành chuỗi JSON lưu DB."""
    if not isinstance(data, dict):
        raise ValueError("Phạm vi chương phải là đối tượng JSON")
    parsed = _parse_scope(data)
    if parsed["jlpt_level"] and parsed["jlpt_level"] not in ("N5", "N4", "N3", "N2", "N1"):
        raise ValueError("jlpt_level phải là N5, N4, N3, N2 hoặc N1")
    return json.dumps(parsed, ensure_ascii=False)

def _cumulative_scope(chapter_id):
    """Gom Kanji và từ vựng lũy tiến từ đầu giáo trình đến chương hiện tại (theo thứ tự code)."""
    row = db.q("SELECT textbook_id, code FROM chapters WHERE id=?", (int(chapter_id),), fetch=True)
    if not row:
        return {"kanji_list": [], "vocab_whitelist": []}
    tb_id, cur_code = row[0]["textbook_id"], row[0]["code"]
    prevs = db.q("SELECT code, scope FROM chapters WHERE textbook_id=? AND code<=? ORDER BY code",
              (tb_id, cur_code), fetch=True)
    kanjis, vocabs, seen_k, seen_v = [], [], set(), set()
    for r in prevs:
        sc = _parse_scope(r.get("scope"))
        for item in sc.get("kanji_list") or []:
            for ch in re.findall(r"[\u4e00-\u9faf\u3400-\u4dbf]", item):
                if ch not in seen_k:
                    seen_k.add(ch); kanjis.append(ch)
        for v in sc.get("vocab_whitelist") or []:
            if v not in seen_v:
                seen_v.add(v); vocabs.append(v)
    return {"kanji_list": kanjis, "vocab_whitelist": vocabs}

def validate_question_rules(item, scope=None, cumulative=None):
    """Kiểm định quy chuẩn JLPT (GEMINI.md) + định dạng kỹ thuật + Kanji lũy tiến.
    violations: lỗi nghiêm trọng (AI cần sửa ngay trước khi lưu); warnings: cảnh báo cần lưu ý."""
    violations, warnings = [], []
    qtype = str(item.get("qtype") or "TN").upper()
    content = str(item.get("content") or "")
    passage = str(item.get("passage") or "")
    raw_opts = item.get("options") or []
    if isinstance(raw_opts, str):
        try:
            raw_opts = json.loads(raw_opts) or []
        except ValueError:
            raw_opts = []
    opts = [str(o).strip() for o in raw_opts]
    full_text = "\n".join([passage, content] + opts)

    for term in _FORBIDDEN_LINGUISTIC_TERMS:
        if term in full_text:
            violations.append(f"Vi phạm GEMINI.md: chứa thuật ngữ/dạng hỏi ngôn ngữ học cấm '{term}'.")

    jlpt = (scope or {}).get("jlpt_level", "")
    for pron in _AMBIGUOUS_PRONOUNS:
        if pron in full_text:
            msg = f"Cảnh báo GEMINI.md: tránh đại từ mơ hồ '{pron}', nên dùng tên riêng (田中さん, 山田さん...)."
            (violations if jlpt == "N5" else warnings).append(msg)
    if re.search(r"(?<![私公])私(?![立学])", full_text):
        warnings.append("Lưu ý GEMINI.md: cân nhắc thay '私' bằng tên riêng cụ thể (田中さん, 山田さん...) để tránh mơ hồ.")

    if jlpt == "N5":
        for pat in _N5_OVERLEVEL_HINTS:
            if pat in full_text:
                warnings.append(f"Cảnh báo vượt chuẩn N5: phát hiện biểu thức '{pat}'.")

    for forb in (scope or {}).get("forbidden_patterns") or []:
        if forb and forb in full_text:
            violations.append(f"Vượt phạm vi chương: chứa mẫu/từ chưa học '{forb}'.")

    cum_kanji = set((cumulative or {}).get("kanji_list") or [])
    if cum_kanji:
        used_k = _extract_unannotated_kanji(full_text) - cum_kanji - _COMMON_NAME_KANJI
        if used_k:
            sample_k = "".join(sorted(used_k)[:10])
            warnings.append(f"Kanji vượt bài chưa gắn furigana: '{sample_k}' chưa có trong danh sách Kanji đến chương này.")

    # Kiểm tra cân đối ngoặc furigana {漢|かな}
    if content.count("{") != content.count("}") or re.search(r"\{\s*\|", content) or re.search(r"\|\s*\}", content):
        violations.append("Lỗi cú pháp furigana {漢字|かな}: dấu ngoặc không cân đối hoặc rỗng.")

    # Kiểm tra ô trống câu Điền từ (DT)
    if qtype == "DT":
        if "____" in content or "＿＿" in content:
            violations.append("Lỗi định dạng DT: ô trống phải dùng đúng 3 gạch dưới ASCII '___'.")
        elif content.count("___") != 1:
            warnings.append("Lưu ý định dạng DT: nên có duy nhất 1 ô trống '___' trong câu hỏi.")

    # Kiểm tra phương án Trắc nghiệm (TN)
    if qtype == "TN" and opts:
        non_empty = [o for o in opts if o]
        if len(non_empty) != len(opts):
            violations.append("Lỗi phương án TN: có phương án bị để trống.")
        elif len(set(non_empty)) != len(non_empty):
            violations.append("Lỗi phương án TN: có phương án bị trùng nhau.")

    return {"violations": violations, "warnings": warnings}

def check_candidates(items, threshold=SIMILAR_THRESHOLD, limit=3):
    """Kiểm trùng hàng loạt trước khi tạo câu: mỗi câu dự định (chapter_id, qtype, content, options) được đối chiếu với
    ngân hàng (trùng y hệt theo dup_key; gần giống >= threshold, cùng dạng) và với các câu khác trong cùng lô.
    Dùng chỉ mục 3-ký-tự như similar_pairs nên một lô vài chục câu chỉ mất một lần quét ngân hàng."""
    from difflib import SequenceMatcher
    from collections import defaultdict
    rows = db.q(db.QUESTION_SQL + " ORDER BY qs.id", fetch=True)
    keys = {r["id"]: dup_key(r["content"], json.loads(r["options"])) for r in rows}
    by_key = defaultdict(list)
    grams = defaultdict(set)
    for r in rows:
        k = keys[r["id"]]
        by_key[k].append(r)
        for g in {k[i:i + 3] for i in range(len(k) - 2)}:
            grams[(r["qtype"], g)].add(r["id"])
    by_id = {r["id"]: r for r in rows}
    cands = []
    for it in items:
        opts = [str(o).strip() for o in (it.get("options") or []) if str(o).strip()]
        cands.append({"chapter_id": int(it.get("chapter_id") or 0), "qtype": str(it.get("qtype") or "TN").upper(),
                      "content": str(it.get("content") or ""), "key": dup_key(str(it.get("content") or ""), opts)})

    def ratio_of(a, b):
        sm = SequenceMatcher(None, a, b, autojunk=False)
        if sm.real_quick_ratio() < threshold or sm.quick_ratio() < threshold:
            return 0.0
        return sm.ratio()

    out = []
    for i, c in enumerate(cands):
        k = c["key"]
        exact = [{"code": r["code"], "chapter": r["chapter_label"], "same_chapter": r["chapter_id"] == c["chapter_id"]}
                 for r in by_key.get(k, [])]
        shared = defaultdict(int)
        for g in {k[j:j + 3] for j in range(len(k) - 2)}:
            ids = grams.get((c["qtype"], g), ())
            if len(ids) <= 300:
                for rid in ids:
                    shared[rid] += 1
        similar = []
        for rid, n in shared.items():
            if n < 3 or keys[rid] == k or not keys[rid]:
                continue
            ratio = ratio_of(k, keys[rid])
            if ratio >= threshold:
                r = by_id[rid]
                similar.append({"code": r["code"], "ratio": round(ratio, 3), "chapter": r["chapter_label"],
                                "content": (r["content"] or "")[:120]})
        similar.sort(key=lambda x: -x["ratio"])
        in_batch = [{"index": j, "ratio": 1.0 if cands[j]["key"] == k else round(ratio_of(k, cands[j]["key"]), 3)}
                    for j in range(len(cands)) if j != i and cands[j]["qtype"] == c["qtype"] and k and cands[j]["key"]
                    and (cands[j]["key"] == k or ratio_of(k, cands[j]["key"]) >= threshold)]
        same_ch = any(e["same_chapter"] for e in exact)
        status = "trùng" if same_ch else ("trùng chương khác" if exact else ("gần giống" if similar or in_batch else "mới"))
        ch_scope, cum_scope = None, None
        if c["chapter_id"]:
            srow = db.q("SELECT scope FROM chapters WHERE id=?", (c["chapter_id"],), fetch=True)
            if srow:
                ch_scope = _parse_scope(srow[0].get("scope"))
                cum_scope = _cumulative_scope(c["chapter_id"])
        lint = validate_question_rules(items[i], ch_scope, cum_scope)
        out.append({"index": i, "status": status, "exact": exact[:limit], "similar": similar[:limit],
                    "in_batch": in_batch[:limit], "violations": lint["violations"], "warnings": lint["warnings"]})
    return out

def _norm_dt(val):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(val or "")).strip()).lower()

def _norm_ds(val):
    s = unicodedata.normalize("NFKC", str(val or "")).strip().upper()
    if s in ("Đ", "D", "TRUE", "T", "1"):
        return "Đ"
    if s in ("S", "FALSE", "F", "0"):
        return "S"
    return s


__all__ = ['DUP_IGNORE', 'SIMILAR_THRESHOLD', 'SPEAKER_LINE', 'TEXTTS_ENGINES', '_AMBIGUOUS_PRONOUNS', '_COMMON_NAME_KANJI', '_FORBIDDEN_LINGUISTIC_TERMS', '_N5_OVERLEVEL_HINTS', '_clean_scope', '_cumulative_scope', '_norm_ds', '_norm_dt', '_parse_scope', 'check_candidates', 'check_duplicate', 'clean_question', 'dup_index', 'dup_key', 'is_dialogue', 'norm_media', 'norm_tags', 'norm_tts', 'normalize_ds', 'similar_pairs', 'similar_passage', 'tags_list', 'validate_question_rules']  # R3a: chỉ tên do module định nghĩa (không re-export import)
