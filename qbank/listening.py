"""Trang luyện nghe (tách từ app.py — R3b bước 2).

Gọi CSDL qua `import db` + `db.q(...)`, TTS qua `textts.*`, kiểm tra qua `validation.*`
— không from-import hàm bị patch. State qua `runtime.*` tại call time.
"""
from __future__ import annotations

import json
import os
import re
import sys

import db
import runtime
import tasks
import textts
import validation

IMG_OPT = re.compile(r"\[(?:hình|hinh)\s*:\s*([^\]]+?)\s*\]", re.I)  # phương án ảnh: [hình: tên ảnh] (tên ảnh đã đính kèm câu)
def option_image(opt, media):
    """Phương án chỉ gồm [hình: tên] thì trả về file ảnh đính kèm câu có tên đó; "" nếu không tìm thấy; None nếu là chữ."""
    m = IMG_OPT.fullmatch(str(opt).strip())
    if not m:
        return None
    want = m.group(1).strip().lower()
    for x in media or []:
        if x.get("kind") == "image" and str(x.get("name", "")).lower() == want:
            return x["file"]
    return ""


_LEVEL_ORDER = {"N5": 0, "N4": 1, "N3": 2, "N2": 3, "N1": 4, "Khác": 5}  # R3b: thứ tự level (chuyển từ app.py)

def _app():
    """Truy cập app tại call time (tránh circular import top-level)."""
    import sys
    mod = sys.modules.get("app") or sys.modules.get("qbank.app")
    if mod is None:
        import app as mod  # noqa: E402
    return mod

from config import *  # noqa: F401,F403  hằng nghiệp vụ

def _audio_of(media):
    return [m for m in media or [] if m["kind"] == "audio" and os.path.isfile(os.path.join(runtime.MEDIA_DIR, m["file"]))]

def listening_segments(flat, repeat=1, answer_s=10, gap_ms=1500):
    """Kịch bản ghép đề nghe của một mã đề, theo đúng thứ tự câu trong đề:
    đọc số câu (n番), phát file của đoạn văn và của câu (lặp `repeat` lần), chừa thời gian làm bài.
    Câu không có file nghe (và đoạn của nó cũng không có) thì bỏ qua. Trả về [] nếu đề không có file nghe nào."""
    def speech(text):
        return {"type": "speech", "text": text}

    def _speech_text(text):
        t = re.sub(r"\{([^{}|]+)\|([^{}]+)\}", r"\1{\2}", (text or "").strip())
        return re.sub(r"[\u3000 ]+", "", t)

    def _option_segs(item):
        if item.get("task") not in ("nghe-hatsuwa", "nghe-sokuji"):
            return []
        if re.search(r"(^|\n)\s*\[?\d+\]?\s*(1番|１番|1[\.。、])", item.get("transcript") or ""):
            return []
        out = []
        for idx, opt in enumerate(item.get("options") or [], 1):
            clean = _speech_text(re.sub(r"^\s*#?\s*(?:[A-Da-d]\.\s*)?", "", opt or ""))
            if clean:
                out += [speech(f"{idx}。"), pause(400), speech(clean), pause(800)]
        return out

    def _speech_text(text):
        return re.sub(r"\{([^{}|]+)\|([^{}]+)\}", r"\1{\2}", (text or "").strip())

    def pause(ms):
        return {"type": "pause", "ms": int(ms)}

    def play(files):
        out = []
        for r in range(repeat):
            for m in files:
                with open(os.path.join(runtime.MEDIA_DIR, m["file"]), "rb") as f:
                    out.append({"type": "audio", "format": m["file"].rsplit(".", 1)[1],
                                "audio_b64": base64.b64encode(f.read()).decode()})
                out.append(pause(gap_ms))
        return out

    segs, i = [], 0
    while i < len(flat):
        n, _, it = flat[i]
        p_audio = _audio_of(it.get("passage_media")) if it.get("passage") else []
        if p_audio:  # nhóm câu liền nhau cùng đoạn văn: phát đoạn một lần rồi đến từng câu
            group = [flat[i]]
            while i + len(group) < len(flat) and flat[i + len(group)][2].get("passage") == it["passage"]:
                group.append(flat[i + len(group)])
            last = group[-1][0]
            segs += [speech(f"{n}番{{ばん}}から{last}番{{ばん}}。" if last > n else f"{n}番{{ばん}}。"), pause(gap_ms)]
            segs += play(p_audio)
            for k, _, g in group:
                q_audio = _audio_of(g.get("media"))
                if q_audio:
                    q_text = _speech_text(g.get("content"))
                    segs += [speech(f"{k}番{{ばん}}。"), pause(800)]
                    if q_text:
                        segs += [speech(q_text), pause(1000)]
                    segs += play(q_audio) + _option_segs(g)
            segs.append(pause(answer_s * 1000 * len(group)))
            i += len(group)
            continue
        q_audio = _audio_of(it.get("media"))
        if q_audio:
            q_text = _speech_text(it.get("content"))
            segs += [speech(f"{n}番{{ばん}}。"), pause(800)]
            if q_text:
                segs += [speech(q_text), pause(1000)]
            segs += play(q_audio) + _option_segs(it) + [pause(answer_s * 1000)]
        i += 1
    return segs

def listening_only(exam, flags):
    """Các câu của phần được đánh dấu "Phần nghe", giữ nguyên số thứ tự toàn đề (n) như trong _app().flatten(exam)."""
    keep = {id(it) for (_, items), flag in zip(exam, flags) if flag for it in items}
    return [x for x in _app().flatten(exam) if id(x[2]) in keep]

def listening_track(code, flat, opts):
    """Nhờ textts ghép đề nghe của một mã đề; trả về bytes mp3, hoặc None nếu đề không có file nghe."""
    repeat = 2 if str(opts.get("repeat", 1)) == "2" else 1
    try:
        answer_s = max(0, min(120, int(opts.get("answer_s", 10))))
    except (TypeError, ValueError):
        raise ValueError("Thời gian làm mỗi câu nghe phải là số giây")
    segs = listening_segments(flat, repeat, answer_s)
    if not segs:
        return None
    engine = opts.get("engine") if opts.get("engine") in TEXTTS_ENGINES else "aivis"
    level = opts.get("level") if opts.get("level") in ("N5", "N4", "N3", "N2", "N1") else None
    if not level:
        for _, _, it in flat:
            lv = (it.get("tts") or {}).get("level") if isinstance(it.get("tts"), dict) else None
            if lv in ("N5", "N4", "N3", "N2", "N1"):
                level = lv
                break
            m = re.search(r"(?:NGHE|N)([1-5])", str(it.get("code") or "") + " " + str(it.get("chapter") or ""), re.I)
            if m:
                level = f"N{m.group(1)}"
                break
    stem = f"qbank_de_{re.sub(r'[^\w-]', '_', code)}_{os.urandom(3).hex()}"
    payload = {"filename": stem, "engine": engine, "segments": segs, "format": "mp3"}
    if level:
        payload["level"] = level
    res = textts.textts_call("/api/v1/assemble", payload, timeout=1800)
    url = (res.get("files") or {}).get("audio_url") if isinstance(res, dict) else None
    if not url:
        raise ValueError("textts không trả về file đề nghe")
    data = textts.textts_call(url, timeout=300)
    if not isinstance(data, bytes) or not data:
        raise ValueError("Không tải được file đề nghe từ textts")
    return data

def _audio_files(media):
    """File nghe còn tồn tại trong media: [{file, url, name, script}] (script = kịch bản textts nếu có)."""
    out = []
    for m in media or []:
        if m.get("kind") == "audio" and os.path.isfile(os.path.join(runtime.MEDIA_DIR, m["file"])):
            out.append({"file": m["file"], "url": f"/media/{m['file']}", "name": m.get("name", m["file"]),
                        "script": (m.get("tts") or {}).get("script", "")})
    return out

def listening_item(r):
    """Một câu của bài nghe: audio của câu (hoặc của đoạn văn), kịch bản, phương án, đáp án, lời giải."""
    it = _app().row_to_api(r)
    own, shared = _audio_files(it["media"]), _audio_files(it["passage_media"])
    audio = own + shared
    seen_files, all_media = set(), []
    for m in (it["media"] or []) + (it["passage_media"] or []):
        if m.get("file") not in seen_files:
            seen_files.add(m.get("file"))
            all_media.append(m)
    opts, opt_imgs = [], []
    for o in it["options"]:
        f = option_image(o, all_media)
        opts.append("" if f else o)  # phương án ảnh: để chữ trống, ảnh gửi riêng
        opt_imgs.append(f or None)
    used_opt = set(filter(None, opt_imgs))
    images = [{"file": m["file"], "name": m["name"]} for m in all_media
              if m.get("kind") == "image" and m.get("file") not in used_opt]
    return {"id": it["id"], "code": it["code"], "qtype": it["qtype"], "content": it["content"],
            "options": opts, "option_images": opt_imgs, "images": images,
            "answer": it["answer"], "solution": it["solution"],
            "passage": it.get("passage") or "", "audio": audio,
            "transcript": it.get("transcript") or chr(10).join(a["script"] for a in audio if a["script"]),
            "translation": it.get("translation") or ""}

def _infer_listening_level(row, media):
    """Suy ra cấp độ JLPT (N5..N1) từ tên giáo trình/chương/học phần hoặc metadata tts."""
    for field in (row["textbook"], row["chapter_title"], row["chapter_code"], row["course"]):
        m = re.search(r"\bN([1-5])\b", field or "", re.IGNORECASE)
        if m:
            return f"N{m.group(1)}"
    for item in media or []:
        lv = str((item.get("tts") or {}).get("level") or "").strip().upper()
        if lv in ("N1", "N2", "N3", "N4", "N5"):
            return lv
    text_all = f"{row['textbook']} {row['course']}".lower()
    if re.search(r"(minna\s+no\s+nihongo\s*[12]\b|tiếng\s*nhật\s*[12]\b)", text_all):
        return "N5"
    if re.search(r"(minna\s+no\s+nihongo\s*[34]\b|tiếng\s*nhật\s*[34]\b)", text_all):
        return "N4"
    if re.search(r"tiếng\s*nhật\s*5\b", text_all):
        return "N3"
    return "Khác"

def listening_sets():
    """Các chương có ít nhất một câu có file nghe (của câu hoặc của đoạn văn); bài thiếu audio bị ẩn."""
    sets = {}
    for r in db.q(db.QUESTION_SQL + " ORDER BY t.name, ch.code, qs.id", fetch=True):
        own_media = json.loads(r["media"] or "[]")
        shared_media = _app().passage_media(r["passage_id"])
        if not _audio_files(own_media) and not _audio_files(shared_media):
            continue
        s = sets.get(r["chapter_id"])
        if s is None:
            level = _infer_listening_level(r, own_media + shared_media)
            s = sets[r["chapter_id"]] = {
                "chapter_id": r["chapter_id"], "chapter": r["chapter_label"],
                "chapter_code": r["chapter_code"], "chapter_title": r["chapter_title"],
                "textbook_id": r["textbook_id"], "textbook": r["textbook"],
                "course_id": r["course_id"], "course": r["course"],
                "level": level, "count": 0,
            }
        s["count"] += 1
    return sorted(sets.values(), key=lambda x: (_LEVEL_ORDER.get(x["level"], 9), x["textbook"].lower(), x["chapter_code"]))

def listening_set(chapter_id):
    """Toàn bộ câu của chương theo thứ tự nghe; chỉ giữ câu có audio."""
    rows = db.q(db.QUESTION_SQL + " WHERE qs.chapter_id=? ORDER BY qs.id", (chapter_id,), fetch=True)
    items = [listening_item(r) for r in rows]
    items = [i for i in items if i["audio"]]
    if not items:
        raise ValueError("Bài này không có file nghe")
    return {"chapter_id": chapter_id, "chapter": rows[0]["chapter_label"], "items": items}


__all__ = ['IMG_OPT', '_LEVEL_ORDER', '_app', '_audio_files', '_audio_of', '_infer_listening_level', 'listening_item', 'listening_only', 'listening_segments', 'listening_set', 'listening_sets', 'listening_track', 'option_image']  # R3a: chỉ tên do module định nghĩa (không re-export import)
