"""Text-to-speech: gọi textts tạo file nghe (tách từ app.py — R3b bước 1, module lá).

Gọi kiểm tra qua `validation.*`, hằng qua `config.*`, state qua `runtime.*` tại call time.
"""
from __future__ import annotations

import json
import os
import re
import sys
from urllib.error import HTTPError, URLError
from urllib import request as urlreq

import runtime
import validation
from config import *  # noqa: F401,F403  hằng nghiệp vụ (MEDIA_MAX...)

TEXTTS_URL = os.environ.get("TEXTTS_API_URL", "http://127.0.0.1:8000").rstrip("/")  # API của textts (python server.py)

_textts = urlreq.build_opener(urlreq.ProxyHandler({}))

def textts_call(path, body=None, timeout=10):
    """Gọi API textts; trả về JSON (hoặc bytes nếu không phải JSON). Lỗi kết nối thành ValueError dễ hiểu."""
    url = path if path.startswith("http") else TEXTTS_URL + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urlreq.Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
    try:
        with _textts.open(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if "json" in r.headers.get("Content-Type", "") else raw
    except HTTPError as e:
        try:
            detail = json.loads(e.read()).get("detail")
        except Exception:
            detail = None
        raise ValueError(f"textts báo lỗi: {detail or e.reason}")
    except (URLError, TimeoutError, OSError) as e:
        raise ValueError(f"Không kết nối được textts tại {TEXTTS_URL}. Hãy bật textts (python server.py) rồi thử lại. ({e})")

def to_textts_script(text):
    """Furigana của qbank {漢字|かな} thành cú pháp textts 漢字{かな}; dòng chưa có vai thì gán vai [1]."""
    text = re.sub(r"\{([^{}|]+)\|([^{}]+)\}", r"\1{\2}", text or "")
    lines = []
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        lines.append(ln if re.match(r"^(\[[^\]]+\]|\d+[\s.:：])", ln) else f"[1] {ln}")
    return "\n".join(lines)

def textts_audio(script, engine="aivis", level=None):
    """Nhờ textts đọc kịch bản, lưu mp3 vào thư mục media; trả về {kind, file, name} để gắn vào câu."""
    raw_script = script
    script = to_textts_script(script)
    if not script:
        raise ValueError("Kịch bản trống")
    if engine not in TEXTTS_ENGINES:
        raise ValueError("Engine không hợp lệ")
    stem = f"qbank_{datetime.now():%Y%m%d_%H%M%S}_{os.urandom(3).hex()}"
    res = textts_call("/api/v1/dialogue", {
        "title": stem, "filename": stem, "script": script, "engine": engine,
        "options": {"format": "mp3", "slow": False, "srt": False, "worksheet": False,
                    "level": level if level in ("N5", "N4", "N3", "N2", "N1") else None},
    }, timeout=600)
    url = (res.get("files") or {}).get("audio_url") if isinstance(res, dict) else None
    if not url:
        raise ValueError("textts không trả về file âm thanh")
    audio = textts_call(url, timeout=120)
    if not isinstance(audio, bytes) or not audio:
        raise ValueError("Không tải được file âm thanh từ textts")
    if len(audio) > MEDIA_MAX["audio"]:
        raise ValueError("File âm thanh quá lớn (tối đa 15 MB)")
    os.makedirs(runtime.MEDIA_DIR, exist_ok=True)
    fname = f"{os.urandom(16).hex()}.mp3"
    with open(os.path.join(runtime.MEDIA_DIR, fname), "wb") as f:
        f.write(audio)
    return {"kind": "audio", "file": fname, "name": f"{stem}.mp3", "duration_s": res.get("duration_s"),
            "tts": validation.norm_tts({"script": raw_script, "engine": engine, "level": level})}


__all__ = ['TEXTTS_URL', 'textts_audio', 'textts_call', 'to_textts_script']  # R3a: chỉ tên do module định nghĩa (không re-export import)
