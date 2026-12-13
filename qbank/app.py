#!/usr/bin/env python3
"""QBank - ngân hàng câu hỏi offline, giao diện web nhẹ chạy trên máy cục bộ.

Cấu trúc phân loại: Học phần -> Giáo trình -> Chương (mã duy nhất trong giáo trình) -> Câu hỏi.

Chạy:  python3 app.py   rồi mở http://127.0.0.1:8765
Phụ thuộc: python-docx (đọc bảng câu hỏi và xuất đề .docx).
Dữ liệu: data/qbank.db (SQLite). Template Word: templates/*.docx
"""
import base64
import csv
import hashlib
import io
import statistics
import json
import os
import random
import re
import secrets
import socket
import sqlite3
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
import webbrowser
import zipfile
from contextlib import closing
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, quote
from urllib import request as urlreq
from urllib.error import HTTPError, URLError

from docx import Document
from html import escape as hesc
from xml.sax.saxutils import escape
from docx.shared import Pt, Cm
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
import omr
from chapter_code import normalize_chapter_code



from config import *  # noqa: F401,F403  (R3a: hằng số nghiệp vụ)
# Câu TN có thẻ "TFNG" là dạng Đúng / Sai / Không có thông tin (IELTS Reading), dùng phương án cố định
# Câu TN có thẻ "noitieude" là nối tiêu đề (matching headings): nhiều đoạn dùng chung một danh sách tiêu đề,
# danh sách in một lần trước nhóm câu và không xáo thứ tự phương án






# Ghi nhãn sơ đồ: câu DT có thẻ "ghinhan" kèm hình (ảnh có các vị trí đánh số); mỗi vị trí là một câu




# ---------------------------------------------------------------- dạng bài
# Hình thức (qtype: TN/DS/DT/TL) chỉ quyết định cách in và chấm; dạng bài cho biết câu kiểm tra kỹ năng gì.
# Danh mục dựng sẵn theo cấu trúc đề JLPT (問題の構成) và các dạng đọc kiểu IELTS mà app hỗ trợ.
# Giáo viên thêm được dạng riêng (bảng task_types). Mã dạng bài không đổi sau khi tạo.
import tasks  # R3a: danh mục dạng bài (gọi db.q qua module)
from tasks import *  # noqa: F401,F403  (R3a: SKILLS/BUILTIN_TASKS/task_*)
DEFAULT_COURSE = "Chưa phân loại"
PORT = int(os.environ.get("QBANK_PORT", "8765"))
TEXTTS_URL = os.environ.get("TEXTTS_API_URL", "http://127.0.0.1:8000").rstrip("/")  # API của textts (python server.py)
TEXTTS_ENGINES = ("voicevox", "aivis", "edge")


# ---------------------------------------------------------------- database
import runtime  # R3a: state đường dẫn (đọc tại call time)
from runtime import (BASE, DATA_DIR, DB_PATH, MEDIA_DIR, RES_DIR, STATIC, TPL_DIR)  # noqa: F401  giá trị khởi tạo; code đọc runtime.*
import db  # R3a: lớp CSDL
from db import *  # noqa: F401,F403  (R3a: q/ensure_column/migrate_*)


def needs_migration():
    """CSDL cũ: questions còn cột chapter dạng chữ, hoặc textbooks còn cột course_id (một giáo trình chỉ thuộc một học phần)."""
    if not os.path.exists(runtime.DB_PATH):
        return False
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        qcols = [r[1] for r in conn.execute("PRAGMA table_info(questions)")]
        tcols = [r[1] for r in conn.execute("PRAGMA table_info(textbooks)")]
    return "chapter" in qcols or "course_id" in tcols






def init_storage():
    os.makedirs(os.path.dirname(runtime.DB_PATH), exist_ok=True)
    os.makedirs(runtime.TPL_DIR, exist_ok=True)
    if needs_migration():
        db.backup_before_migration()
    db.migrate_if_needed()
    db.migrate_textbook_links()
    db.q("""CREATE TABLE IF NOT EXISTS courses(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            code TEXT NOT NULL DEFAULT '')""")
    db.q("""CREATE TABLE IF NOT EXISTS textbooks(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            code TEXT NOT NULL DEFAULT '')""")
    db.q("""CREATE TABLE IF NOT EXISTS course_textbooks(
            course_id INTEGER NOT NULL REFERENCES courses(id),
            textbook_id INTEGER NOT NULL REFERENCES textbooks(id),
            PRIMARY KEY(course_id, textbook_id))""")
    db.q("""CREATE TABLE IF NOT EXISTS chapters(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            textbook_id INTEGER NOT NULL REFERENCES textbooks(id),
            code TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '',
            UNIQUE(textbook_id, code))""")
    db.q("""CREATE TABLE IF NOT EXISTS questions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT,
            chapter_id INTEGER NOT NULL REFERENCES chapters(id),
            bloom INTEGER NOT NULL,
            qtype TEXT NOT NULL DEFAULT 'TN',
            content TEXT NOT NULL,
            options TEXT NOT NULL DEFAULT '[]',
            answer TEXT NOT NULL DEFAULT '',
            solution TEXT NOT NULL DEFAULT '')""")
    db.q("""CREATE TABLE IF NOT EXISTS exam_usage(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            question_id INTEGER NOT NULL,
            exam_code TEXT NOT NULL,
            exam_name TEXT NOT NULL DEFAULT '',
            used_at TEXT NOT NULL)""")
    db.q("""CREATE TABLE IF NOT EXISTS exam_configs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            config TEXT NOT NULL DEFAULT '{}',
            updated_at TEXT NOT NULL DEFAULT '')""")
    db.q("""CREATE TABLE IF NOT EXISTS exam_exports(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '',
            codes TEXT NOT NULL DEFAULT '',
            config TEXT NOT NULL DEFAULT '{}',
            data BLOB NOT NULL)""")
    db.q("""CREATE TABLE IF NOT EXISTS question_results(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            question_id INTEGER NOT NULL,
            exam_code TEXT NOT NULL DEFAULT '',
            correct_pct REAL NOT NULL,
            recorded_at TEXT NOT NULL)""")
    db.q("""CREATE TABLE IF NOT EXISTS passages(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            chapter_id INTEGER NOT NULL REFERENCES chapters(id),
            content TEXT NOT NULL)""")
    db.ensure_column("courses", "code", "TEXT NOT NULL DEFAULT ''")
    db.ensure_column("questions", "passage_id", "INTEGER REFERENCES passages(id)")
    db.ensure_column("questions", "word_limit", "INTEGER NOT NULL DEFAULT 0")  # điền từ: số từ tối đa (0 = không giới hạn)
    db.ensure_column("courses", "exam_meta", "TEXT NOT NULL DEFAULT '{}'")
    db.ensure_column("textbooks", "code", "TEXT NOT NULL DEFAULT ''")
    db.ensure_column("chapters", "scope", "TEXT NOT NULL DEFAULT '{}'")  # phạm vi từ vựng/ngữ pháp/Kanji/JLPT của chương
    db.ensure_column("questions", "code", "TEXT")
    db.ensure_column("questions", "passage", "TEXT NOT NULL DEFAULT ''")
    db.ensure_column("questions", "points", "REAL")  # điểm câu hỏi, không bắt buộc
    db.ensure_column("questions", "clo", "TEXT NOT NULL DEFAULT ''")  # chuẩn đầu ra học phần, ví dụ CLO1
    db.ensure_column("questions", "rubric", "TEXT NOT NULL DEFAULT ''")  # tự luận: tiêu chí × 5 mức (JSON)
    db.ensure_column("questions", "tags", "TEXT NOT NULL DEFAULT ''")  # thẻ, lưu dạng ",thẻ1,thẻ2,"
    # PR-R1: phân loại JLPT (N5..N1) và phần thi (moji/goi/dokkai/choukai...) ngay trên câu hỏi.
    # Idempotent: ensure_column chỉ ALTER khi cột chưa có, gọi lại nhiều lần vẫn an toàn.
    db.ensure_column("questions", "jlpt_level", "TEXT NOT NULL DEFAULT ''")
    db.ensure_column("questions", "section", "TEXT NOT NULL DEFAULT ''")
    db.ensure_column("questions", "media", "TEXT NOT NULL DEFAULT '[]'")  # [{kind, file, name, tts?}]
    db.ensure_column("questions", "transcript", "TEXT NOT NULL DEFAULT ''")  # câu nghe: kịch bản/lời thoại (furigana {漢|かな})
    db.ensure_column("questions", "translation", "TEXT NOT NULL DEFAULT ''")  # bản dịch tiếng Việt của transcript
    db.ensure_column("passages", "media", "TEXT NOT NULL DEFAULT '[]'")  # âm thanh/hình dùng chung cho mọi câu của đoạn
    # câu có sẵn từ trước được coi là đã duyệt, để đề đang dùng không bị thiếu câu
    db.ensure_column("questions", "status", "TEXT NOT NULL DEFAULT 'da_duyet'")
    db.q("""CREATE TABLE IF NOT EXISTS task_types(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            skill TEXT NOT NULL DEFAULT 'khac',
            name TEXT NOT NULL,
            qtype TEXT NOT NULL DEFAULT 'TN')""")
    # dạng bài (mã trong danh mục, '' = chưa phân loại); lần đầu thêm cột thì tự đoán cho mọi câu đã có
    new_task_col = db.ensure_column("questions", "task", "TEXT NOT NULL DEFAULT ''")
    db.q("""CREATE TABLE IF NOT EXISTS trash(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            deleted_at TEXT NOT NULL,
            code TEXT NOT NULL DEFAULT '',
            item TEXT NOT NULL)""")
    db.q("""CREATE TABLE IF NOT EXISTS exam_sessions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            sections_json TEXT NOT NULL,
            duration_min INTEGER NOT NULL DEFAULT 30,
            allow_unlisted INTEGER NOT NULL DEFAULT 1,
            shuffle INTEGER NOT NULL DEFAULT 1,
            tunnel_url TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open',
            show_result TEXT NOT NULL DEFAULT 'none',
            strict_cheat INTEGER NOT NULL DEFAULT 1,
            blur_grace_sec INTEGER NOT NULL DEFAULT 3,
            created_at TEXT NOT NULL,
            closed_at TEXT NOT NULL DEFAULT '')""")
    db.ensure_column("exam_sessions", "show_result", "TEXT NOT NULL DEFAULT 'none'")
    db.ensure_column("exam_sessions", "strict_cheat", "INTEGER NOT NULL DEFAULT 1")
    db.ensure_column("exam_sessions", "blur_grace_sec", "INTEGER NOT NULL DEFAULT 3")
    db.q("""CREATE TABLE IF NOT EXISTS session_roster(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL REFERENCES exam_sessions(id),
            student_code TEXT NOT NULL,
            student_name TEXT NOT NULL DEFAULT '',
            UNIQUE(session_id, student_code))""")
    db.q("""CREATE TABLE IF NOT EXISTS student_attempts(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL REFERENCES exam_sessions(id),
            student_code TEXT NOT NULL,
            student_name TEXT NOT NULL DEFAULT '',
            attempt_token TEXT NOT NULL,
            questions_json TEXT NOT NULL,
            answers_json TEXT NOT NULL DEFAULT '{}',
            violation_count INTEGER NOT NULL DEFAULT 0,
            started_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            submitted_at TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'doing',
            raw_score REAL NOT NULL DEFAULT 0,
            penalty_pct INTEGER NOT NULL DEFAULT 0,
            final_score REAL NOT NULL DEFAULT 0,
            max_score REAL NOT NULL DEFAULT 0,
            telemetry_json TEXT NOT NULL DEFAULT '{}',
            UNIQUE(session_id, student_code))""")
    try:
        db.q("ALTER TABLE student_attempts ADD COLUMN telemetry_json TEXT NOT NULL DEFAULT '{}'")
    except sqlite3.OperationalError:
        pass
    db.q("""CREATE TABLE IF NOT EXISTS violation_logs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            attempt_id INTEGER NOT NULL REFERENCES student_attempts(id),
            event_type TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL)""")
    try:
        db.q("PRAGMA journal_mode = WAL")
        db.q("PRAGMA synchronous = NORMAL")
    except sqlite3.OperationalError:
        pass
    db.migrate_passages()
    db.q("CREATE UNIQUE INDEX IF NOT EXISTS idx_questions_code ON questions(code)")
    for r in db.q("SELECT id FROM questions WHERE code IS NULL OR code=''", fetch=True):
        db.q("UPDATE questions SET code=? WHERE id=?", (make_code(r["id"]), r["id"]))
    if new_task_col:
        classify_all()
    # mẫu đi kèm bản đóng gói: chép vào thư mục dữ liệu nếu chưa có, để người dùng sửa được
    bundled = os.path.join(RES_DIR, "templates")
    if os.path.abspath(bundled) != os.path.abspath(runtime.TPL_DIR) and os.path.isdir(bundled):
        for f in os.listdir(bundled):
            if f.endswith(".docx") and not os.path.exists(os.path.join(runtime.TPL_DIR, f)):
                shutil.copy(os.path.join(bundled, f), os.path.join(runtime.TPL_DIR, f))
    if not any(f.endswith(".docx") for f in os.listdir(runtime.TPL_DIR)):
        make_sample_templates()
    if not os.path.exists(os.path.join(runtime.TPL_DIR, "de_thi_chuan.docx")):
        make_official_templates()
    if not os.path.exists(os.path.join(runtime.TPL_DIR, MC_TEMPLATE)):
        make_mc_template()


# ---------------------------------------------------------------- textts (tạo file nghe)
# textts chạy trên cùng máy nên không đi qua proxy hệ thống.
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
    """Các câu của phần được đánh dấu "Phần nghe", giữ nguyên số thứ tự toàn đề (n) như trong flatten(exam)."""
    keep = {id(it) for (_, items), flag in zip(exam, flags) if flag for it in items}
    return [x for x in flatten(exam) if id(x[2]) in keep]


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
    res = textts_call("/api/v1/assemble", payload, timeout=1800)
    url = (res.get("files") or {}).get("audio_url") if isinstance(res, dict) else None
    if not url:
        raise ValueError("textts không trả về file đề nghe")
    data = textts_call(url, timeout=300)
    if not isinstance(data, bytes) or not data:
        raise ValueError("Không tải được file đề nghe từ textts")
    return data




def passage_code(chapter_id):
    """Mã đoạn văn dạng HọcPhần-GiáoTrình-Chương-Pnnn, ví dụ N4-MN1-B01-P001."""
    r = db.q("""SELECT ch.code AS chcode, t.id AS tid, t.code AS tcode
             FROM chapters ch JOIN textbooks t ON t.id=ch.textbook_id
             WHERE ch.id=?""", (chapter_id,), True)[0]
    co = chapter_course(r["tid"], r["tcode"], r["chcode"])
    hp = co["code"] or f"HP{co['id']}"
    gt = r["tcode"] or f"GT{r['tid']}"
    prefix = re.sub(r"\s+", "_", f"{hp}-{gt}-{r['chcode']}")
    n = db.q("SELECT COUNT(*) AS n FROM passages WHERE chapter_id=?", (chapter_id,), True)[0]["n"] + 1
    while True:
        code = f"{prefix}-P{n:03d}"
        if not db.q("SELECT 1 FROM passages WHERE code=?", (code,), True):
            return code
        n += 1


def default_exam_name(meta, codes):
    """Tên mặc định của bản xuất khi người dùng không đặt tên: học phần, mã đề, thời gian."""
    base = str(meta.get("ten_hp", "")).strip() or "Đề thi"
    mid = f"mã {codes[0]}" if len(codes) == 1 else f"mã {codes[0]}–{codes[-1]}"
    return " · ".join(x for x in [base, mid, str(meta.get("thoi_gian", "")).strip()] if x)


def export_filename(ma_hp, codes, created_at):
    """Tên file tải về: <mã HP>_<mã đề đầu-cuối>_<yyyymmdd>.zip, ví dụ N4_M001-M012_20261101.zip."""
    hp = (ma_hp or "").strip()
    rng = codes[0] if len(codes) <= 1 else f"{codes[0]}-{codes[-1]}"
    stem = f"De_{hp}_{rng}" if hp else f"De_{rng}"
    name = f"{stem}_{created_at[:10].replace('-', '')}.zip" if codes else "De.zip"
    return re.sub(r"[^\w.-]+", "_", name)


def attachment_header(name):
    """Content-Disposition an toàn với tên Unicode: bản ASCII cho trình duyệt cũ, bản UTF-8 (RFC 5987)."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode() or "de_thi.zip"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"


def resolve_passage(chapter_id, text):
    """Tìm đoạn văn cùng nội dung trong chương; chưa có thì tạo mới. Không có chữ thì trả None."""
    text = (text or "").strip()
    if not text:
        return None
    hit = db.q("SELECT id FROM passages WHERE chapter_id=? AND content=?", (int(chapter_id), text), True)
    if hit:
        return hit[0]["id"]
    code = passage_code(int(chapter_id))
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        cur = conn.execute("INSERT INTO passages(code, chapter_id, content) VALUES(?,?,?)", (code, int(chapter_id), text))
        conn.commit()
        return cur.lastrowid






# ---------------------------------------------------------------- hierarchy helpers
CHAPTER_LABEL = "t.name || ' / ' || ch.code || CASE WHEN ch.title <> '' THEN ' - ' || ch.title ELSE '' END"
# Học phần đại diện của giáo trình: học phần có id nhỏ nhất trong course_textbooks (giáo trình có thể dùng chung nhiều học phần).
PRIMARY_COURSE = "(SELECT {col} FROM course_textbooks ct JOIN courses co ON co.id = ct.course_id WHERE ct.textbook_id = t.id ORDER BY co.id LIMIT 1)"
QUESTION_SQL = f"""SELECT qs.*, ch.code AS chapter_code, ch.title AS chapter_title,
    (SELECT COUNT(DISTINCT u.used_at) FROM exam_usage u WHERE u.question_id = qs.id) AS used_count,
    ch.id AS chapter_id, t.id AS textbook_id, t.name AS textbook, t.code AS textbook_code,
    COALESCE({PRIMARY_COURSE.format(col="co.id")}, 0) AS course_id,
    COALESCE({PRIMARY_COURSE.format(col="co.name")}, '') AS course,
    (SELECT GROUP_CONCAT(name, ', ') FROM (SELECT co.name FROM course_textbooks ct JOIN courses co ON co.id = ct.course_id
        WHERE ct.textbook_id = t.id ORDER BY co.id)) AS courses_all,
    ({CHAPTER_LABEL}) AS chapter_label
    FROM questions qs
    JOIN chapters ch ON ch.id = qs.chapter_id
    JOIN textbooks t ON t.id = ch.textbook_id"""


def textbook_course(textbook_id):
    """Học phần đại diện của giáo trình (dùng cho tiền tố mã câu/đoạn): {id, code} hoặc {id: 0, code: ''}."""
    r = db.q("""SELECT co.id, co.code FROM course_textbooks ct JOIN courses co ON co.id = ct.course_id
             WHERE ct.textbook_id=? ORDER BY co.id LIMIT 1""", (int(textbook_id),), True)
    return r[0] if r else {"id": 0, "code": ""}


def _infer_target_course_code(tcode, chcode):
    """Suy luận mã học phần mục tiêu (TN1..TN5) theo lộ trình đào tạo khi giáo trình gắn nhiều học phần."""
    tc = str(tcode or "").strip().upper()
    cc = str(chcode or "").strip().upper()
    m = re.search(r"(\d+)$", cc)
    num = int(m.group(1)) if m else 0
    if tc == "MN1":
        return "TN1"
    if tc == "MN2":
        return "TN3" if num >= 37 else "TN2"
    if tc == "TRY3":
        # TRY31..TRY34 (ch.1-2), TRY35..TRY39 (ch.3-5.1), TRY310..TRY312 (ch.5.2-6.2) -> TN4; TRY313+ (ch.7.1+) -> TN5
        return "TN5" if num >= 313 else "TN4"
    if tc == "TG3":
        return "TN5" if num >= 7 else "TN4"
    if tc == "KJN3":
        return "TN5" if num >= 4 else "TN4"
    return ""


def chapter_course(textbook_id, tcode="", chcode=""):
    """Xác định học phần đại diện của một chương cụ thể (ưu tiên học phần theo lộ trình nếu giáo trình dùng chung)."""
    target = _infer_target_course_code(tcode, chcode)
    if target:
        r = db.q("""SELECT co.id, co.code FROM course_textbooks ct JOIN courses co ON co.id = ct.course_id
                 WHERE ct.textbook_id=? AND UPPER(co.code)=? LIMIT 1""", (int(textbook_id), target), True)
        if r:
            return r[0]
    return textbook_course(textbook_id)


def ensure_chapter(courses, textbook, code, title=""):
    """Tìm hoặc tạo học phần/giáo trình/chương theo tên; giáo trình được nối với mọi học phần trong `courses`.
    Giáo trình trùng tên dùng chung, không tạo bản mới. Trả về id chương."""
    names = [courses] if isinstance(courses, str) else list(courses)
    db.q("INSERT OR IGNORE INTO textbooks(name) VALUES(?)", (textbook,))
    tid = db.q("SELECT id FROM textbooks WHERE name=?", (textbook,), True)[0]["id"]
    for course in names:
        db.q("INSERT OR IGNORE INTO courses(name) VALUES(?)", (course,))
        cid = db.q("SELECT id FROM courses WHERE name=?", (course,), True)[0]["id"]
        db.q("INSERT OR IGNORE INTO course_textbooks(course_id, textbook_id) VALUES(?, ?)", (cid, tid))
    db.q("INSERT OR IGNORE INTO chapters(textbook_id, code, title) VALUES(?, ?, ?)", (tid, code, title))
    return db.q("SELECT id FROM chapters WHERE textbook_id=? AND code=?", (tid, code), True)[0]["id"]


def chapter_label(chapter_id):
    rows = db.q(f"""SELECT ({CHAPTER_LABEL}) AS label FROM chapters ch
                 JOIN textbooks t ON t.id=ch.textbook_id
                 WHERE ch.id=?""", (chapter_id,), True)
    return rows[0]["label"] if rows else f"chương #{chapter_id}"


EXAM_META_KEYS = ("ten_hp", "ma_hp", "so_tc", "khoa_hoc", "nam_hoc", "hoc_ky", "thoi_gian")


# ---------------------------------------------------------------- luyện nghe (trang /luyen-nghe, chỉ đọc)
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
    it = row_to_api(r)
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


_LEVEL_ORDER = {"N5": 0, "N4": 1, "N3": 2, "N2": 3, "N1": 4, "Khác": 5}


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
    for r in db.q(QUESTION_SQL + " ORDER BY t.name, ch.code, qs.id", fetch=True):
        own_media = json.loads(r["media"] or "[]")
        shared_media = passage_media(r["passage_id"])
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
    rows = db.q(QUESTION_SQL + " WHERE qs.chapter_id=? ORDER BY qs.id", (chapter_id,), fetch=True)
    items = [listening_item(r) for r in rows]
    items = [i for i in items if i["audio"]]
    if not items:
        raise ValueError("Bài này không có file nghe")
    return {"chapter_id": chapter_id, "chapter": rows[0]["chapter_label"], "items": items}


def get_tree():
    courses = db.q("SELECT id, name, code, exam_meta FROM courses ORDER BY name", fetch=True)
    for c in courses:
        try:
            c["exam_meta"] = json.loads(c["exam_meta"] or "{}")
        except ValueError:
            c["exam_meta"] = {}
    textbooks = db.q("SELECT id, name, code FROM textbooks ORDER BY name", fetch=True)
    links = {}  # giáo trình -> danh sách id học phần (theo thứ tự id)
    for r in db.q("SELECT course_id, textbook_id FROM course_textbooks ORDER BY course_id", fetch=True):
        links.setdefault(r["textbook_id"], []).append(r["course_id"])
    for t in textbooks:
        t["course_ids"] = links.get(t["id"], [])
        t["course_id"] = t["course_ids"][0] if t["course_ids"] else 0  # học phần đại diện (id nhỏ nhất)
    chapters = db.q("""SELECT ch.id, ch.textbook_id, ch.code, ch.title, ch.scope,
                    (SELECT COUNT(*) FROM questions qs WHERE qs.chapter_id = ch.id) AS count
                    FROM chapters ch ORDER BY ch.code""", fetch=True)
    for ch in chapters:
        ch["scope"] = validation._parse_scope(ch.get("scope"))
    return {"courses": courses, "textbooks": textbooks, "chapters": chapters}


# ---------------------------------------------------------------- validation
import validation  # R3a: kiểm tra dữ liệu
from validation import *  # noqa: F401,F403  (R3a: clean_question/norm_*/dup_*)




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








# Câu đối đáp (từ hai người trở lên, ví dụ "A: ... / B: ..."): mặc định CLO3 (nghe hiểu, phát âm)
SPEAKER_LINE = re.compile(r"(?m)^\s*([^\n:：]{1,12})\s*[:：]")






INSERT_Q = """INSERT INTO questions(code,chapter_id,bloom,qtype,content,options,answer,solution,transcript,translation,passage,passage_id,points,clo,tags,media,status,rubric,word_limit,task,jlpt_level,section)
              VALUES(:code,:chapter_id,:bloom,:qtype,:content,:options,:answer,:solution,:transcript,:translation,:passage,:passage_id,:points,:clo,:tags,:media,:status,:rubric,:word_limit,:task,:jlpt_level,:section)"""


def row_to_api(r):
    r = dict(r)
    r["options"] = json.loads(r["options"])
    if "rubric" in r:
        r["rubric"] = json.loads(r["rubric"] or "[]")
    if "tags" in r:
        r["tags"] = validation.tags_list(r["tags"])
    if "media" in r:
        r["media"] = json.loads(r["media"] or "[]")
    r["passage_media"] = passage_media(r.get("passage_id"))
    return r


def passage_media(pid):
    """File đính kèm của đoạn văn (dùng chung cho các câu thuộc đoạn)."""
    if not pid:
        return []
    row = db.q("SELECT media FROM passages WHERE id=?", (int(pid),), True)
    return json.loads(row[0]["media"] or "[]") if row else []


def set_passage_media(pid, media):
    if pid:
        db.q("UPDATE passages SET media=? WHERE id=?", (json.dumps(validation.norm_media(media), ensure_ascii=False), int(pid)))


def save_passage_media(question_id, body):
    """Ghi file đính kèm của đoạn văn khi lưu câu (chỉ khi form gửi kèm passage_media)."""
    if isinstance(body.get("passage_media"), list):
        row = db.q("SELECT passage_id FROM questions WHERE id=?", (int(question_id),), True)
        if row and row[0]["passage_id"]:
            set_passage_media(row[0]["passage_id"], body["passage_media"])


def make_code(question_id_or_none, chapter_id=None):
    """Mã câu hỏi ổn định, dạng HọcPhần-GiáoTrình-Chương-Số (ví dụ N5-MN1-B03-001).
    Mã được gán khi tạo câu và không đổi sau đó. Số tăng theo từng chương, bỏ qua mã đã có."""
    if chapter_id is None:  # gọi khi nâng cấp CSDL: lấy chương của câu
        chapter_id = db.q("SELECT chapter_id FROM questions WHERE id=?", (question_id_or_none,), True)[0]["chapter_id"]
    r = db.q("""SELECT ch.code AS chcode, t.id AS tid, t.code AS tcode
             FROM chapters ch JOIN textbooks t ON t.id=ch.textbook_id
             WHERE ch.id=?""", (chapter_id,), True)[0]
    co = chapter_course(r["tid"], r["tcode"], r["chcode"])
    hp = co["code"] or f"HP{co['id']}"
    gt = r["tcode"] or f"GT{r['tid']}"
    prefix = re.sub(r"\s+", "_", f"{hp}-{gt}-{r['chcode']}")
    # số kế tiếp sau số lớn nhất đã dùng (cả câu trong thùng rác), để mã đã cấp không bị cấp lại
    taken = [r["code"] for r in db.q("SELECT code FROM questions WHERE code LIKE ?", (prefix + "-%",), True)]
    taken += [r["code"] for r in db.q("SELECT code FROM trash WHERE code LIKE ?", (prefix + "-%",), True)]
    nums = [int(c[len(prefix) + 1:]) for c in taken if c[len(prefix) + 1:].isdigit()]
    n = max(nums, default=0) + 1
    while True:
        code = f"{prefix}-{n:03d}"
        if not db.q("SELECT 1 FROM questions WHERE code=?", (code,), True):
            return code
        n += 1


def merge_questions(keep, removes):
    """Xóa các câu trùng nội dung với câu giữ lại; chuyển lịch sử dùng sang câu giữ."""
    if not removes:
        raise ValueError("Chưa chọn câu nào để xóa")
    rows = {r["id"]: r for r in db.q("SELECT id, content, options FROM questions WHERE id IN (%s)"
                                  % ",".join("?" * (len(removes) + 1)), [keep] + removes, fetch=True)}
    if keep not in rows:
        raise ValueError("Câu giữ lại không tồn tại")
    if len(rows) != len(removes) + 1:
        raise ValueError("Có câu không tồn tại trong danh sách xóa")
    key = validation.dup_key(rows[keep]["content"], json.loads(rows[keep]["options"]))
    for rid in removes:
        if validation.dup_key(rows[rid]["content"], json.loads(rows[rid]["options"])) != key:
            raise ValueError(f"Câu {code_of(rid)} không trùng nội dung với câu {code_of(keep)}, không thể gộp")
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        ph = ",".join("?" * len(removes))
        conn.execute(f"UPDATE exam_usage SET question_id=? WHERE question_id IN ({ph})", [keep] + removes)
        conn.execute(f"DELETE FROM questions WHERE id IN ({ph})", removes)
        conn.commit()
    return {"removed": len(removes), "kept": keep}


def auto_merge_same_chapter():
    """Gộp mọi nhóm trùng nằm trong cùng một chương. Trùng khác chương không bị đụng tới."""
    removed = 0
    for v in validation.dup_index().values():
        by_chapter = {}
        for qid, chapter_id, _ in sorted(v):
            by_chapter.setdefault(chapter_id, []).append(qid)
        for ids in by_chapter.values():
            if len(ids) > 1:
                merge_questions(ids[0], ids[1:])
                removed += len(ids) - 1
    return {"removed": removed}


def insert_q(payload, keep_code=None):
    """Thêm câu hỏi (có gán mã), trả về id mới. keep_code: giữ mã cũ nếu chưa có câu nào dùng mã đó (hoàn tác xóa)."""
    code = None
    if keep_code and not db.q("SELECT id FROM questions WHERE code=?", (keep_code,), fetch=True):
        code = keep_code
    payload = dict(payload, code=code or make_code(None, payload["chapter_id"]),
                   passage_id=resolve_passage(payload["chapter_id"], payload.get("passage")))
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        cur = conn.execute(INSERT_Q, payload)
        conn.commit()
        return cur.lastrowid


# ---------------------------------------------------------------- trùng lặp
def code_of(qid):
    """Mã câu để hiển thị cho người dùng, thay cho số id nội bộ. Giá trị không phải id (nhãn dòng khi xem trước) được giữ nguyên."""
    if not isinstance(qid, int):
        return str(qid)
    rows = db.q("SELECT code FROM questions WHERE id=?", (qid,), True)
    return rows[0]["code"] if rows else "(đã xóa)"


DUP_IGNORE = re.compile(r"[\s。、，．,.!?！？「」『』“”\"'()（）]+")








# ---------------------------------------------------------------- lịch sử dùng câu
def usage_map():
    """question_id -> thời điểm dùng gần nhất (ISO), để ưu tiên câu chưa dùng."""
    return {r["question_id"]: r["last"] for r in db.q(
        "SELECT question_id, MAX(used_at) AS last FROM exam_usage GROUP BY question_id", fetch=True)}


def usage_counts():
    """question_id -> số lần đã ra đề (mỗi lần xuất đếm một lần)."""
    return {r["question_id"]: r["n"] for r in db.q(
        "SELECT question_id, COUNT(DISTINCT used_at) AS n FROM exam_usage GROUP BY question_id", fetch=True)}


def record_usage(rows):
    """rows: [(question_id, exam_code, exam_name, used_at)]"""
    if not rows:
        return
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        conn.executemany("INSERT INTO exam_usage(question_id, exam_code, exam_name, used_at) VALUES(?,?,?,?)", rows)
        conn.commit()


# ---------------------------------------------------------------- import .docx



import importer  # R3a: nhập câu hỏi (gọi db/validation/tasks qua module; ghi DB qua _app() call time)
from importer import *  # noqa: F401,F403  (R3a: IMPORT_*/parse_rows/plan_chapters)


























def task_sql(tasks, col="task"):
    """Điều kiện lọc theo danh sách dạng bài của phần ('' trong danh sách = câu chưa phân loại). Rỗng = mọi dạng bài."""
    tasks = [str(t) for t in (tasks or []) if t is not None]
    if not tasks:
        return "", []
    return f" AND {col} IN ({','.join('?' * len(tasks))})", tasks


def pick_base_exam(matrix, qtype=None, usage=None, taken=None, rng=None, counts=None, tasks=None):
    """matrix: [{chapter_id, bloom, n}] -> câu gốc của một phần.
    Ưu tiên câu ra đề ít lần nhất (chưa ra đề = 0), rồi câu có lần dùng gần nhất cũ hơn;
    các câu còn ngang nhau được chọn ngẫu nhiên theo rng (có seed thì tái tạo được).
    Câu thuộc đoạn văn không chọn lẻ ở đây; đoạn văn lấy theo pick_passages.
    qtype: lọc theo dạng câu (TN/DS/DT/TL) của phần; None = mọi dạng."""
    usage = usage or {}
    counts = counts if counts is not None else usage_counts()
    rng = rng or random
    taken = taken if taken is not None else set()  # câu đã chọn cho đề này (mọi phần): không chọn lại
    base, shortage = [], []
    for cell in matrix:
        n = int(cell.get("n", 0))
        if n <= 0:
            continue
        sql = "SELECT * FROM questions WHERE chapter_id=? AND bloom=? AND status='da_duyet' AND passage_id IS NULL"
        args = [int(cell["chapter_id"]), int(cell["bloom"])]
        if qtype:
            sql += " AND qtype=?"
            args.append(qtype)
        tsql, targs = task_sql(tasks)
        sql += tsql
        args += targs
        pool = [row_to_api(p) for p in db.q(sql, args, fetch=True) if p["id"] not in taken]
        if len(pool) < n:
            shortage.append(f"{chapter_label(cell['chapter_id'])} / Bloom {cell['bloom']}: cần {n}, có {len(pool)}")
            continue
        rng.shuffle(pool)
        pool.sort(key=lambda it: (counts.get(it["id"], 0), usage.get(it["id"]) or ""))  # ít lần nhất, rồi cũ nhất
        for it in pool[:n]:
            it["last_used"] = usage.get(it["id"])
            taken.add(it["id"])
            base.append(it)
    if shortage:
        raise ValueError("Không đủ câu hỏi: " + "; ".join(shortage))
    return base


def load_items(ids, usage):
    """Lấy đúng các câu theo danh sách id (đã xem trước), giữ thứ tự id."""
    if not ids:
        return []
    rows = {r["id"]: r for r in db.q(f"SELECT * FROM questions WHERE id IN ({','.join('?' * len(ids))})",
                                  [int(i) for i in ids], fetch=True)}
    out = []
    for i in ids:
        if int(i) not in rows:
            raise ValueError("Có câu đã chọn không còn trong ngân hàng, hãy xem trước lại")
        it = row_to_api(rows[int(i)])
        if it["status"] != "da_duyet":
            raise ValueError(f"Câu {it['code']} chưa được duyệt hoặc đã ngưng dùng; hãy xem trước lại đề")
        it["last_used"] = usage.get(it["id"])
        out.append(it)
    return out


def find_replacement(spec, exclude, usage):
    """Tìm câu thay thế cùng chương, cùng mức Bloom và cùng dạng, chưa có trong đề.
    Ưu tiên câu chưa dùng, rồi câu dùng lâu nhất."""
    if spec.get("passage"):
        raise ValueError("Câu thuộc đoạn văn không đổi riêng lẻ; hãy chọn lại cả phần")
    sql = "SELECT * FROM questions WHERE chapter_id=? AND bloom=? AND qtype=? AND passage_id IS NULL AND status='da_duyet'"
    args = [int(spec["chapter_id"]), int(spec["bloom"]), str(spec["qtype"])]
    if spec.get("task") is not None:  # cùng dạng bài với câu đang đổi
        sql += " AND task=?"
        args.append(str(spec["task"]))
    pool = [row_to_api(p) for p in db.q(sql, args, fetch=True) if p["id"] not in exclude]
    if not pool:
        raise ValueError("Không còn câu thay thế cùng chương, mức Bloom, hình thức và dạng bài")
    random.shuffle(pool)
    pool.sort(key=lambda it: usage.get(it["id"]) or "")
    it = pool[0]
    it["last_used"] = usage.get(it["id"])
    return it


def pick_passages(entries, qtype, usage, taken, rng=None, tasks=None):
    """Ma trận theo đoạn: entries = [{chapter_id, n}] -> lấy n đoạn của chương (ưu tiên đoạn ít dùng),
    mỗi đoạn lấy mọi câu chưa dùng (đúng dạng của phần nếu có). Đoạn không có câu phù hợp thì bỏ qua."""
    out = []
    for e in entries or []:
        n = int(e.get("n", 0))
        if n <= 0:
            continue
        cands = []
        for p in db.q("SELECT id FROM passages WHERE chapter_id=?", (int(e["chapter_id"]),), fetch=True):
            sql = "SELECT * FROM questions WHERE passage_id=? AND status='da_duyet'"
            args = [p["id"]]
            if qtype:
                sql += " AND qtype=?"
                args.append(qtype)
            tsql, targs = task_sql(tasks)
            sql += tsql
            args += targs
            items = [row_to_api(r) for r in db.q(sql + " ORDER BY id", args, fetch=True) if r["id"] not in taken]
            if items:
                cands.append(items)
        if len(cands) < n:
            raise ValueError(f"Không đủ đoạn văn: {chapter_label(int(e['chapter_id']))} cần {n}, có {len(cands)}")
        (rng or random).shuffle(cands)
        # đoạn có câu được dùng gần nhất xếp sau (chưa dùng xếp trước)
        cands.sort(key=lambda items: max((usage.get(it["id"]) or "") for it in items))
        for items in cands[:n]:
            for it in items:
                it["last_used"] = usage.get(it["id"])
                taken.add(it["id"])
                out.append(it)
    return out


def section_has_content(s):
    return any(int(c.get("n", 0)) > 0 for c in s.get("matrix", [])) or \
           any(int(c.get("n", 0)) > 0 for c in s.get("passages", []) or [])


def build_section(s, usage, taken, ids=None, rng=None, counts=None):
    """Chọn câu cho một phần: theo ma trận chương × Bloom và theo đoạn văn. ids: danh sách đã xem trước."""
    if ids is not None:
        base = load_items(ids, usage)
        taken.update(int(i) for i in ids)
        return base
    qtype = s.get("qtype") or None
    base = []
    if any(int(c.get("n", 0)) > 0 for c in s.get("matrix", [])):
        base += pick_base_exam(s.get("matrix", []), qtype, usage, taken, rng, counts, s.get("tasks"))
    base += pick_passages(s.get("passages", []), qtype, usage, taken, rng, s.get("tasks"))
    return base


def preview_exam(sections):
    """Chọn câu cho mọi phần (không ghi lịch sử). Trả về danh sách song song với sections."""
    usage = usage_map()
    taken = set()
    out = []
    for s in sections:
        if not section_has_content(s):
            out.append({"items": []})
            continue
        out.append({"items": build_section(s, usage, taken)})
    return out


def shuffle_question(item, rng, letter_counts=None, tries=20):
    """Xáo phương án TN; phương án có dấu # giữ nguyên vị trí. Trả về (item, thứ tự mới).
    letter_counts: số lần mỗi chữ cái đã làm đáp án trong mã đề này. Nếu có, thử nhiều hoán vị
    và chọn hoán vị mà đáp án rơi vào chữ đang được dùng ít nhất, để tránh lệch A/B/C/D."""
    if item["qtype"] != "TN" or str(item.get("task") or "").startswith("nghe-"):
        return item, None
    opts = item["options"]
    correct = LETTERS.index(item["answer"])
    movable = [i for i, o in enumerate(opts) if not o.startswith("#")]
    best = None
    for _ in range(tries if letter_counts is not None else 1):
        shuffled = movable[:]
        rng.shuffle(shuffled)
        order = list(range(len(opts)))
        for pos, src in zip(movable, shuffled):
            order[pos] = src
        new_answer = LETTERS[order.index(correct)]
        load = letter_counts.get(new_answer, 0) if letter_counts is not None else 0
        if best is None or load < best[0]:
            best = (load, order, new_answer)
        if load == 0 or (letter_counts is not None and load == min(letter_counts.get(c, 0) for c in LETTERS[:len(opts)])):
            break
    _, order, new_answer = best
    if letter_counts is not None:
        letter_counts[new_answer] = letter_counts.get(new_answer, 0) + 1
    new_opts = [opts[i].lstrip("#").strip() for i in order]
    return dict(item, options=new_opts, answer=new_answer), order


def _section_shuffle(s):
    """Chỉ trong đề nghe: khóa cứng thứ tự câu và đáp án khi bật lock_listening (mặc định bật)."""
    if s.get("listening") and s.get("lock_listening", True):
        return False
    return bool(s.get("shuffle", True))


def make_variant(base, shuffle, rng):
    """Một phần của mã đề. Các câu cùng đoạn văn luôn đứng liền nhau, theo thứ tự id.
    shuffle=True: xáo thứ tự các nhóm (câu đơn hoặc cả đoạn) và phương án TN;
    shuffle=False: giữ thứ tự ngân hàng."""
    groups = {}
    for it in base:
        key = (f"p{it['passage_id']}" if it.get("passage_id") else
               f"t{it['passage']}" if it.get("passage") else f"#{it['id']}")
        groups.setdefault(key, []).append(it)
    units = [sorted(g, key=lambda it: it["id"]) for g in groups.values()]
    units.sort(key=lambda g: g[0]["id"])
    if shuffle:
        rng.shuffle(units)
        counts = {}  # cân bằng đáp án trong cùng một mã đề
        return [it if is_match(it) else shuffle_question(it, rng, counts)[0] for g in units for it in g]
    return [it for g in units for it in g]


def flatten(exam):
    """exam: [(tiêu đề, items)] -> danh sách (số thứ tự toàn đề, tiêu đề phần, item)."""
    out, n = [], 0
    for title, items in exam:
        for it in items:
            n += 1
            out.append((n, title, it))
    return out


# ---------------------------------------------------------------- docx output
import exporter  # R3a: xuất docx/csv (gọi db/validation/tasks/importer qua module)
from exporter import *  # noqa: F401,F403  (R3a: render_docx/export_* /make_*)













KANJI_RUN_RE = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF々〆ヵヶ]+")
_kakasi = None
































KEY_PER_ROW = 10  # số câu mỗi dòng của lưới đáp án





















MC_TEMPLATE = "de_trac_nghiem.docx"
























# ---------------------------------------------------------------- stats & backup
def record_results(exam_code, rows):
    """rows: [(mã câu, tỷ lệ đúng %)]. Chỉ thêm dòng mới; kết quả cũ của mã đề được giữ nguyên."""
    exam_code = str(exam_code).strip()
    if not exam_code:
        raise ValueError("Thiếu mã đề")

    now = datetime.now().isoformat(timespec="seconds")
    added, errors, to_insert = 0, [], []
    for n, (code, pct) in enumerate(rows, 1):
        code = str(code).strip()
        try:
            pct = float(str(pct).replace(",", ".").replace("%", "").strip())
        except ValueError:
            errors.append(f"Dòng {n}: tỷ lệ '{pct}' không phải số")
            continue
        if not 0 <= pct <= 100:
            errors.append(f"Dòng {n}: tỷ lệ phải từ 0 đến 100")
            continue
        hit = db.q("SELECT id FROM questions WHERE code=?", (code,), fetch=True)
        if not hit:
            errors.append(f"Dòng {n}: không có câu mã '{code}'")
            continue
        to_insert.append((hit[0]["id"], exam_code, pct, now))
        added += 1
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        conn.executemany("INSERT INTO question_results(question_id, exam_code, correct_pct, recorded_at) VALUES(?,?,?,?)", to_insert)
        conn.commit()
    return {"added": added, "errors": errors}


def difficulty():
    """Tỷ lệ đúng thực tế: trung bình theo mức Bloom và các câu dễ/khó bất thường.
    Mỗi câu lấy trung bình các lần thi đã nhập; mức 'bất thường' là ≤20% hoặc ≥95%."""
    rows = db.q("""SELECT qs.id, qs.code, qs.bloom, qs.content, AVG(r.correct_pct) AS mean, COUNT(r.id) AS n
                FROM question_results r JOIN questions qs ON qs.id = r.question_id
                GROUP BY qs.id ORDER BY qs.code""", fetch=True)
    by_bloom = {b: [] for b in BLOOM}
    flags = []
    for r in rows:
        by_bloom[r["bloom"]].append(r["mean"])
        if r["mean"] <= 20:
            flags.append({"code": r["code"], "mean": round(r["mean"], 1), "n": r["n"], "flag": "khó bất thường", "content": r["content"][:120]})
        elif r["mean"] >= 95:
            flags.append({"code": r["code"], "mean": round(r["mean"], 1), "n": r["n"], "flag": "dễ bất thường", "content": r["content"][:120]})
    blooms = [{"bloom": b, "label": BLOOM[b], "questions": len(v),
               "mean": round(sum(v) / len(v), 1) if v else None} for b, v in by_bloom.items()]
    return {"blooms": blooms, "flags": flags, "total_questions": len(rows)}


def list_passages():
    rows = db.q("""SELECT p.id, p.code, p.content, p.media, p.chapter_id, ({CL}) AS chapter,
                (SELECT COUNT(*) FROM questions qs WHERE qs.passage_id = p.id) AS count
                FROM passages p JOIN chapters ch ON ch.id = p.chapter_id
                JOIN textbooks t ON t.id = ch.textbook_id
                ORDER BY p.code""".replace("{CL}", CHAPTER_LABEL), fetch=True)
    for r in rows:
        r["media"] = json.loads(r["media"] or "[]")
    return rows


def update_passage(pid, content):
    content = (content or "").strip()
    if not content:
        raise ValueError("Nội dung đoạn không được trống")
    row = db.q("SELECT chapter_id FROM passages WHERE id=?", (pid,), True)
    if not row:
        raise ValueError("Đoạn văn không tồn tại")
    if db.q("SELECT id FROM passages WHERE chapter_id=? AND content=? AND id<>?", (row[0]["chapter_id"], content, pid), True):
        raise ValueError("Trong chương đã có đoạn có nội dung này")
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        conn.execute("UPDATE passages SET content=? WHERE id=?", (content, pid))
        conn.execute("UPDATE questions SET passage=? WHERE passage_id=?", (content, pid))
        conn.commit()


def delete_passage(pid):
    n = db.q("SELECT COUNT(*) AS n FROM questions WHERE passage_id=?", (pid,), True)[0]["n"]
    if n:
        raise ValueError(f"Còn {n} câu thuộc đoạn này; hãy gỡ hoặc xóa các câu đó trước")
    db.q("DELETE FROM passages WHERE id=?", (pid,))


def stats():
    tree = get_tree()
    counts = {}  # chương -> mức -> số câu (mọi dạng)
    by_qt = {}   # chương -> dạng -> mức -> số câu (để ô ma trận của từng phần chỉ đếm đúng dạng)
    by_qtt = {}  # chương -> "hình thức|dạng bài" -> mức -> số câu (phần có lọc dạng bài)
    passages_by = {}  # chương -> "hình thức|dạng bài" -> số đoạn văn có câu đã duyệt thuộc nhóm đó
    for r in db.q("""SELECT chapter_id, bloom, qtype, task, status, (passage_id IS NULL) AS np, COUNT(*) AS n FROM questions
                  GROUP BY chapter_id, bloom, qtype, task, status, np""", fetch=True):
        c = counts.setdefault(r["chapter_id"], {b: 0 for b in BLOOM})
        c[r["bloom"]] += r["n"]
        # ô ma trận chỉ tính câu đã duyệt và không thuộc đoạn (câu đoạn văn chỉ ra đề theo cả đoạn)
        if r["status"] == "da_duyet" and r["np"]:
            by_qt.setdefault(r["chapter_id"], {}).setdefault(r["qtype"], {b: 0 for b in BLOOM})[r["bloom"]] += r["n"]
            by_qtt.setdefault(r["chapter_id"], {}).setdefault(f"{r['qtype']}|{r['task']}", {b: 0 for b in BLOOM})[r["bloom"]] += r["n"]
    for r in db.q("""SELECT chapter_id, qtype, task, COUNT(DISTINCT passage_id) AS n FROM questions
                  WHERE passage_id IS NOT NULL AND status='da_duyet' GROUP BY chapter_id, qtype, task""", fetch=True):
        passages_by.setdefault(r["chapter_id"], {})[f"{r['qtype']}|{r['task']}"] = r["n"]
    # số câu chưa từng ra đề: chương -> dạng -> mức -> số câu
    unused = {}
    for r in db.q("""SELECT qs.chapter_id, qs.qtype, qs.bloom, COUNT(*) AS n FROM questions qs
                  WHERE qs.status='da_duyet' AND qs.passage_id IS NULL
                    AND NOT EXISTS (SELECT 1 FROM exam_usage u WHERE u.question_id = qs.id)
                  GROUP BY qs.chapter_id, qs.qtype, qs.bloom""", fetch=True):
        unused.setdefault(r["chapter_id"], {}).setdefault(r["qtype"], {b: 0 for b in BLOOM})[r["bloom"]] = r["n"]
    by_type = {t: 0 for t in QTYPES}
    for r in db.q("SELECT qtype, COUNT(*) AS n FROM questions GROUP BY qtype", fetch=True):
        by_type[r["qtype"]] = r["n"]
    rows = db.q(f"""SELECT ch.id, ch.code, ch.title, t.id AS textbook_id, t.name AS textbook,
                 COALESCE({PRIMARY_COURSE.format(col="co.id")}, 0) AS course_id,
                 (SELECT GROUP_CONCAT(name, ', ') FROM (SELECT co.name FROM course_textbooks ct
                    JOIN courses co ON co.id = ct.course_id WHERE ct.textbook_id = t.id ORDER BY co.id)) AS course,
                 ({CHAPTER_LABEL}) AS label
                 FROM chapters ch JOIN textbooks t ON t.id=ch.textbook_id
                 ORDER BY t.name, ch.code""", fetch=True)
    links = {}  # giáo trình -> mọi học phần đang dùng nó (để form xuất đề gom chương đúng học phần đã chọn)
    for r in db.q("SELECT course_id, textbook_id FROM course_textbooks ORDER BY course_id", fetch=True):
        links.setdefault(r["textbook_id"], []).append(r["course_id"])
    chapters = []
    for r in rows:
        r["course_ids"] = links.get(r["textbook_id"], [])
        r["counts"] = counts.get(r["id"], {b: 0 for b in BLOOM})
        r["counts_by_qtype"] = by_qt.get(r["id"], {})
        r["counts_by_qt_task"] = by_qtt.get(r["id"], {})
        r["passages_by_qt_task"] = passages_by.get(r["id"], {})
        r["total"] = sum(r["counts"].values())
        chapters.append(r)
    return {"chapters": chapters, "blooms": BLOOM, "by_type": by_type, "unused": unused,
            "total": sum(by_type.values()), "tree": tree}


def build_items(rows):
    """Các câu (đã có mã, lịch sử dùng, kết quả thi, mã học phần/giáo trình, điểm) theo định dạng sao lưu v3."""
    rows = [row_to_api(r) for r in rows]
    usage, results = {}, {}
    for u in db.q("""SELECT qs.code AS code, u.exam_code, u.exam_name, u.used_at FROM exam_usage u
                  JOIN questions qs ON qs.id = u.question_id""", fetch=True):
        usage.setdefault(u["code"], []).append({k: u[k] for k in ("exam_code", "exam_name", "used_at")})
    for r in db.q("""SELECT qs.code AS code, r.exam_code, r.correct_pct AS pct, r.recorded_at FROM question_results r
                  JOIN questions qs ON qs.id = r.question_id""", fetch=True):
        results.setdefault(r["code"], []).append({k: r[k] for k in ("exam_code", "pct", "recorded_at")})
    courses = {c["name"]: c for c in db.q("SELECT name, code, exam_meta FROM courses", fetch=True)}
    items = []
    for r in rows:
        c = courses.get(r["course"], {})
        all_courses = [{"name": n, "code": courses.get(n, {}).get("code", ""),
                        "exam_meta": json.loads(courses.get(n, {}).get("exam_meta") or "{}")}
                       for n in (r.get("courses_all") or "").split(", ") if n]
        items.append({"code": r["code"], "course": r["course"], "course_code": c.get("code", ""),
                      "course_exam_meta": json.loads(c.get("exam_meta") or "{}"), "courses": all_courses,
                      "textbook": r["textbook"], "textbook_code": r.get("textbook_code", ""),
                      "chapter_code": r["chapter_code"], "chapter_title": r["chapter_title"],
                      "bloom": r["bloom"], "qtype": r["qtype"], "content": r["content"], "options": r["options"],
                      "answer": r["answer"], "solution": r["solution"], "passage": r["passage"],
                      "transcript": r.get("transcript", ""), "translation": r.get("translation", ""),
                      "points": r.get("points"), "clo": r.get("clo", ""), "tags": r.get("tags", []), "task": r.get("task", ""),
                      "media": r.get("media", []), "status": r.get("status", "da_duyet"),
                      "passage_media": r.get("passage_media", []),
                      "media_files": {m["file"]: base64.b64encode(open(os.path.join(runtime.MEDIA_DIR, m["file"]), "rb").read()).decode()
                                      for m in r.get("media", []) + r.get("passage_media", [])
                                      if os.path.isfile(os.path.join(runtime.MEDIA_DIR, m["file"]))},
                      "used": usage.get(r["code"], []), "results": results.get(r["code"], [])})
    return items


def backup_payload():
    """Bản sao lưu đầy đủ (phiên bản 3): câu hỏi kèm mã, mã học phần/giáo trình, thông tin đề,
    lịch sử dùng, kết quả thi, cấu trúc đề đã lưu. Không gồm file .zip đã xuất và thùng rác."""
    items = build_items(db.q(QUESTION_SQL + " ORDER BY qs.id", fetch=True))
    configs = [{"name": c["name"], "config": json.loads(c["config"] or "{}"), "updated_at": c["updated_at"]}
               for c in db.q("SELECT name, config, updated_at FROM exam_configs", fetch=True)]
    return {"app": "QBank", "version": 4, "questions": items, "configs": configs}


BACKUP_DIR = os.path.join(DATA_DIR, "data", "backup")
BACKUP_KEEP = 7


def auto_backup():
    """Ghi bản sao lưu JSON của hôm nay (nếu chưa có) và chỉ giữ BACKUP_KEEP bản gần nhất."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    today = datetime.now().strftime("%Y-%m-%d")
    path = os.path.join(BACKUP_DIR, f"qbank_{today}.json")
    if not os.path.exists(path):
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(backup_payload(), f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    files = sorted(f for f in os.listdir(BACKUP_DIR) if re.fullmatch(r"qbank_\d{4}-\d{2}-\d{2}\.json", f))
    for old in files[:-BACKUP_KEEP]:
        os.remove(os.path.join(BACKUP_DIR, old))
    return path


def backup_loop():
    """Kiểm tra mỗi giờ; sang ngày mới thì sao lưu. Lỗi chỉ in ra, không làm dừng server."""
    import threading
    def run():
        while True:
            try:
                auto_backup()
            except Exception as e:
                print("Sao lưu tự động lỗi:", e)
            threading.Event().wait(3600)
    threading.Thread(target=run, daemon=True).start()


# ---------------------------------------------------------------- câu gần giống
SIMILAR_THRESHOLD = 0.9




def bulk_update(ids, chapter_id=None, bloom=None, task=None):
    """Đổi chương, mức Bloom và/hoặc dạng bài cho nhiều câu. Kiểm tra trùng trước khi đổi; lỗi thì không đổi câu nào."""
    ids = [int(i) for i in ids]
    if not ids:
        raise ValueError("Chưa chọn câu nào")
    if bloom is not None and int(bloom) not in BLOOM:
        raise ValueError("Mức Bloom không hợp lệ")
    if task is not None:
        task = "" if task == "_none" else resolve_task(task)
    if chapter_id is not None and not db.q("SELECT id FROM chapters WHERE id=?", (int(chapter_id),), fetch=True):
        raise ValueError("Chương đích không tồn tại")
    rows = db.q(f"SELECT id, content, options, passage FROM questions WHERE id IN ({','.join('?' * len(ids))})", ids, fetch=True)
    if len(rows) != len(set(ids)):
        raise ValueError("Có câu không còn trong ngân hàng, hãy tải lại trang")
    if chapter_id is not None:
        index, moving = validation.dup_index(), set(ids)
        for r in rows:
            key = validation.dup_key(r["content"], json.loads(r["options"]))
            clash = [h for h in index.get(key, []) if h[1] == int(chapter_id) and h[0] not in moving]
            if clash:
                raise ValueError(f"Câu {code_of(r['id'])} sẽ trùng với câu {code_of(clash[0][0])} trong chương đích; không đổi câu nào")
    new_pids = {}
    if chapter_id is not None:  # đoạn văn thuộc chương: chuyển câu thì lấy đoạn của chương đích
        for r in rows:
            new_pids[r["id"]] = resolve_passage(int(chapter_id), r["passage"])
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        for i in ids:
            if chapter_id is not None:
                conn.execute("UPDATE questions SET chapter_id=?, passage_id=? WHERE id=?",
                             (int(chapter_id), new_pids[i], i))
            if bloom is not None:
                conn.execute("UPDATE questions SET bloom=? WHERE id=?", (int(bloom), i))
            if task is not None:
                conn.execute("UPDATE questions SET task=? WHERE id=?", (task, i))
        conn.commit()
    return {"updated": len(ids)}


def write_chapter_backup(chapter_id):
    """Sao lưu toàn bộ câu của một chương ra data/backup (JSON giống sao lưu thường, khôi phục được).
    Ghi xong đọc lại để kiểm tra; lỗi thì ném ngoại lệ để người gọi không xóa gì."""
    ch = db.q("""SELECT ch.code, t.name AS textbook FROM chapters ch JOIN textbooks t ON t.id = ch.textbook_id
              WHERE ch.id=?""", (int(chapter_id),), True)
    if not ch:
        raise ValueError("Chương không tồn tại")
    items = build_items(db.q(QUESTION_SQL + " WHERE qs.chapter_id=? ORDER BY qs.id", (int(chapter_id),), fetch=True))
    os.makedirs(BACKUP_DIR, exist_ok=True)
    safe = lambda v: re.sub(r"[^\w-]+", "_", str(v)).strip("_") or "x"
    name = f"xoa_noi_dung_{safe(ch[0]['textbook'])}_{safe(ch[0]['code'])}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{os.urandom(3).hex()}.json"
    path = os.path.join(BACKUP_DIR, name)
    with open(path, "x", encoding="utf-8") as f:  # "x": không bao giờ ghi đè file sao lưu cũ
        json.dump({"app": "QBank", "version": 4, "questions": items, "configs": []}, f, ensure_ascii=False, indent=1)
    with open(path, encoding="utf-8") as f:
        if len(json.load(f)["questions"]) != len(items):
            raise RuntimeError("Sao lưu không đầy đủ, chưa xóa câu nào")
    return path, len(items)


def clear_chapter_questions(chapter_id, confirm):
    """Xóa toàn bộ câu trong một chương (xóa hẳn, không vào thùng rác), giữ tên chương.
    Sao lưu trước; sao lưu lỗi thì không xóa gì. Cũng xóa lịch sử dùng, kết quả thi và đoạn văn của chương."""
    if not confirm:
        raise ValueError("Cần xác nhận trước khi xóa nội dung chương")
    if not db.q("SELECT 1 FROM questions WHERE chapter_id=? LIMIT 1", (int(chapter_id),), True):
        return {"deleted": 0, "backup": None}  # chương rỗng: không cần sao lưu, không xóa gì
    path, n = write_chapter_backup(chapter_id)
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        ids = [r[0] for r in conn.execute("SELECT id FROM questions WHERE chapter_id=?", (int(chapter_id),))]
        ph = ",".join("?" * len(ids))
        conn.execute(f"DELETE FROM exam_usage WHERE question_id IN ({ph})", ids)
        conn.execute(f"DELETE FROM question_results WHERE question_id IN ({ph})", ids)
        conn.execute("DELETE FROM questions WHERE chapter_id=?", (int(chapter_id),))
        conn.execute("DELETE FROM passages WHERE chapter_id=?", (int(chapter_id),))
        conn.commit()
    return {"deleted": len(ids), "backup": os.path.basename(path)}


def trash_questions(ids):
    """Chuyển câu vào thùng rác (không xóa hẳn): lưu đủ dữ liệu, kể cả lịch sử dùng và kết quả thi.
    Có id không tồn tại thì không chuyển câu nào."""
    ids = sorted({int(i) for i in ids})
    if not ids:
        raise ValueError("Chưa chọn câu nào")
    ph = ",".join("?" * len(ids))
    rows = db.q(QUESTION_SQL + f" WHERE qs.id IN ({ph}) ORDER BY qs.id", ids, fetch=True)
    if len(rows) != len(ids):
        raise ValueError("Có câu không còn trong ngân hàng, hãy tải lại trang")
    items = build_items(rows)
    now = datetime.now().isoformat(timespec="seconds")
    trash_ids = []
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        for it in items:
            cur = conn.execute("INSERT INTO trash(deleted_at, code, item) VALUES(?,?,?)",
                               (now, it["code"], json.dumps(it, ensure_ascii=False)))
            trash_ids.append(cur.lastrowid)
        conn.execute(f"DELETE FROM exam_usage WHERE question_id IN ({ph})", ids)
        conn.execute(f"DELETE FROM question_results WHERE question_id IN ({ph})", ids)
        conn.execute(f"DELETE FROM questions WHERE id IN ({ph})", ids)
        conn.commit()
    return {"deleted": len(ids), "trash_ids": trash_ids, "items": items}


def list_trash():
    out = []
    for r in db.q("SELECT id, deleted_at, code, item FROM trash ORDER BY id DESC", fetch=True):
        it = json.loads(r["item"])
        out.append({"id": r["id"], "deleted_at": r["deleted_at"], "code": r["code"],
                    "chapter": f"{it.get('course', '')} / {it.get('textbook', '')} / {it.get('chapter_code', '')}",
                    "qtype": it.get("qtype", ""), "content": (it.get("content") or "")[:160]})
    return out


def restore_from_trash(ids):
    """Khôi phục câu từ thùng rác. Câu nào không khôi phục được (ví dụ trùng nội dung) thì giữ nguyên trong thùng rác."""
    index = validation.dup_index()
    restored, errors = 0, []
    for tid in ids:
        rows = db.q("SELECT id, item FROM trash WHERE id=?", (int(tid),), fetch=True)
        if not rows:
            continue
        item = json.loads(rows[0]["item"])
        try:
            restore_item(item, index)
        except Exception as e:
            errors.append(f"{item.get('code', '')}: {e}")
            continue
        db.q("DELETE FROM trash WHERE id=?", (int(tid),))
        restored += 1
    return {"restored": restored, "errors": errors}


def restore_item(item, index, allow_dup=False):
    """Khôi phục một câu từ file sao lưu; tự tạo học phần/giáo trình/chương nếu chưa có.
    Câu trùng trong cùng chương bị bỏ qua (báo lỗi để người dùng biết)."""
    item = dict(item)
    item.setdefault("status", "da_duyet")  # bản sao lưu cũ không có trạng thái: giữ như đang dùng
    course_list = [str(c.get("name", "")).strip() for c in item.get("courses") or [] if str(c.get("name", "")).strip()]
    course_list = course_list or [str(item.get("course", DEFAULT_COURSE)).strip() or DEFAULT_COURSE]
    chapter_id = ensure_chapter(course_list,
                                str(item.get("textbook", DEFAULT_COURSE)).strip() or DEFAULT_COURSE,
                                str(item.get("chapter_code", "Chung")).strip() or "Chung",
                                str(item.get("chapter_title", "")))
    for fname, b64 in (item.get("media_files") or {}).items():  # khôi phục file đính kèm từ bản sao lưu
        if MEDIA_NAME.fullmatch(str(fname)) and not os.path.exists(os.path.join(runtime.MEDIA_DIR, fname)):
            os.makedirs(runtime.MEDIA_DIR, exist_ok=True)
            with open(os.path.join(runtime.MEDIA_DIR, fname), "wb") as f:
                f.write(base64.b64decode(b64))
    if str(item.get("task") or "").lower() not in task_map():  # dạng bài riêng chưa có ở máy này: để app tự nhận dạng
        item["task"] = ""
    payload = validation.clean_question(dict(item, chapter_id=chapter_id))
    same, _, key = validation.check_duplicate(index, payload)
    if same and not allow_dup:
        raise ValueError(f"trùng câu {code_of(same[0][0])} trong cùng chương (bỏ qua)")
    new_id = insert_q(payload, keep_code=str(item.get("code") or "").strip() or None)
    index.setdefault(key, []).append((new_id, chapter_id, payload["content"]))
    pid = db.q("SELECT passage_id FROM questions WHERE id=?", (new_id,), True)[0]["passage_id"]
    if pid and item.get("passage_media") and not passage_media(pid):  # file của đoạn: chỉ điền khi đoạn chưa có
        try:
            set_passage_media(pid, item["passage_media"])
        except ValueError:
            pass
    # mã học phần/giáo trình, thông tin đề (chỉ điền khi còn trống)
    saved_courses = item.get("courses") or [{"name": course_list[0], "code": item.get("course_code", ""),
                                             "exam_meta": item.get("course_exam_meta") or {}}]
    for c in saved_courses:  # mã và thông tin đề của từng học phần (chỉ điền khi còn trống)
        db.q("UPDATE courses SET code=? WHERE code='' AND name=?", (str(c.get("code", "")), str(c.get("name", ""))))
        db.q("UPDATE courses SET exam_meta=? WHERE exam_meta='{}' AND name=?",
          (json.dumps(c.get("exam_meta") or {}, ensure_ascii=False), str(c.get("name", ""))))
    db.q("UPDATE textbooks SET code=? WHERE code='' AND id=(SELECT textbook_id FROM chapters WHERE id=?)",
      (str(item.get("textbook_code", "")), chapter_id))
    # lịch sử dùng và kết quả thi của câu
    record_usage([(new_id, str(u.get("exam_code", "")), str(u.get("exam_name", "")), str(u.get("used_at", "")))
                  for u in item.get("used") or []])
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        conn.executemany("INSERT INTO question_results(question_id, exam_code, correct_pct, recorded_at) VALUES(?,?,?,?)",
                         [(new_id, str(r.get("exam_code", "")), float(r.get("pct", 0)), str(r.get("recorded_at", "")))
                          for r in item.get("results") or []])
        conn.commit()


# ---------------------------------------------------------------- HTTP
class NeedConfirm(ValueError):
    """Thao tác cần người dùng xác nhận (trả về HTTP 409 kèm confirm=true); gửi lại với confirm_passage=true để tiếp tục."""


class UpdateError(Exception):
    """Lỗi khi kiểm tra hoặc tải bản cập nhật từ GitHub (trả về HTTP 502)."""




def check_passage(chapter_id, text, confirmed=False):
    """Đoạn văn mới gần giống đoạn có sẵn trong chương: hỏi xác nhận trước khi tạo, tránh đoạn trùng do sửa vài chữ."""
    text = (text or "").strip()
    if not text or confirmed:
        return
    if db.q("SELECT 1 FROM passages WHERE chapter_id=? AND content=?", (int(chapter_id), text), True):
        return  # trùng đúng từng chữ: dùng chung đoạn đó, không cần hỏi
    sim = validation.similar_passage(chapter_id, text)
    if sim:
        raise NeedConfirm(f"Đoạn văn này gần giống đoạn {sim[0]} ({round(sim[1] * 100)}%) trong cùng chương. "
                          f"Nếu là cùng một đoạn, hãy chọn đoạn đó ở danh sách; nếu vẫn muốn tạo đoạn mới, xác nhận lại.")






_COMMON_NAME_KANJI = set("田中山田木村佐藤鈴木小川高橋渡部伊藤")


def _extract_unannotated_kanji(text):
    """Lấy tập chữ Kanji không nằm trong cặp furigana {漢字|かな}."""
    stripped = re.sub(r"\{([^{}|]+)\|([^{}]+)\}", "", text or "")
    return set(re.findall(r"[\u4e00-\u9faf\u3400-\u4dbf]", stripped))




def get_chapter_context(chapter_id, sample_limit=5):
    """Trả về thông tin chương, phạm vi kiến thức (scope), phạm vi lũy tiến và tối đa sample_limit câu đã duyệt mẫu."""
    rows = db.q("""SELECT ch.id, ch.textbook_id, ch.code, ch.title, ch.scope,
                t.name AS textbook_name, t.code AS textbook_code
                FROM chapters ch JOIN textbooks t ON t.id = ch.textbook_id
                WHERE ch.id=?""", (int(chapter_id),), fetch=True)
    if not rows:
        raise ValueError(f"Không tìm thấy chương id={chapter_id}")
    ch = rows[0]
    ch["scope"] = validation._parse_scope(ch.get("scope"))
    cum = validation._cumulative_scope(chapter_id)
    limit = min(max(int(sample_limit or 5), 0), 20)
    samples = []
    if limit > 0:
        qrows = db.q(QUESTION_SQL + " WHERE qs.chapter_id=? AND qs.status='da_duyet' ORDER BY qs.id DESC LIMIT ?",
                  (int(chapter_id), limit), fetch=True)
        for r in qrows:
            samples.append({
                "code": r["code"], "qtype": r["qtype"], "task": r.get("task") or "",
                "bloom": r["bloom"], "content": r["content"],
                "options": json.loads(r["options"] or "[]"), "answer": r["answer"],
            })
    return {"chapter": ch, "cumulative_scope": cum, "samples": samples}


_FORBIDDEN_LINGUISTIC_TERMS = (
    "主語", "目的語", "修飾語", "修飾", "品詞", "活用形", "機能語", "終助詞",
    "敬体", "常体", "受け手", "話し手", "媒介", "反対語", "同義語",
    "違いは何ですか", "文法の誤り", "文法的に正しい", "文法的に誤っている",
    "説明しなさい", "なぜですか",
)
_AMBIGUOUS_PRONOUNS = ("筆者", "話し手", "その人", "この人", "あの人", "彼女")
_N5_OVERLEVEL_HINTS = ("いらっしゃる", "おっしゃる", "まいる", "いたす", "ざるをえない", "ことになっている")






# ---------------------------------------------------------------- QR Web Exam & Anti-cheat
_QR_CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_QR_LOCK = threading.Lock()


def get_lan_ip():
    """Lấy địa chỉ IPv4 LAN của máy chủ để sinh mã QR cho sinh viên cùng mạng."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def qr_gen_session_code():
    """Sinh mã phòng thi 6 ký tự dễ đọc, không trùng trong DB."""
    for _ in range(30):
        code = "".join(secrets.choice(_QR_CODE_CHARS) for _ in range(6))
        if not db.q("SELECT id FROM exam_sessions WHERE code=?", (code,), fetch=True):
            return code
    return secrets.token_hex(4).upper()


def qr_penalty_pct(violation_count):
    """Mức trừ điểm theo số lần thoát cửa sổ / vi phạm: 1=0%, 2=20%, 3=50%, >=4=100% (0 điểm)."""
    v = int(violation_count or 0)
    if v <= 1:
        return 0
    if v == 2:
        return 20
    if v == 3:
        return 50
    return 100






def qr_build_student_exam(sections_json, shuffle=True, seed=None):
    """Sinh bộ câu hỏi riêng cho một sinh viên từ cấu hình các phần của phiên thi."""
    sections = json.loads(sections_json) if isinstance(sections_json, str) else sections_json
    rng = random.Random(seed)
    usage = usage_map()
    counts = usage_counts()
    taken = set()
    flat = []
    idx = 0
    for s in sections:
        if not section_has_content(s):
            continue
        base = build_section(s, usage, taken, rng=rng, counts=counts)
        items = make_variant(base, _section_shuffle(s) if shuffle else False, rng)
        stitle = str(s.get("title") or "").strip()
        for it in items:
            idx += 1
            flat.append({
                "q_index": idx,
                "section_title": stitle,
                "id": it["id"],
                "code": it.get("code", ""),
                "qtype": it.get("qtype", "TN"),
                "task": it.get("task", ""),
                "content": it.get("content", ""),
                "passage": it.get("passage", ""),
                "options": it.get("options", []),
                "answer": it.get("answer", ""),
                "media": it.get("media", []),
                "points": float(it["points"]) if it.get("points") is not None else 1.0,
                "word_limit": int(it.get("word_limit") or 0),
            })
    if not flat:
        raise ValueError("Cấu hình đề chưa có câu hỏi nào")
    return flat


def qr_sanitize_questions(questions):
    """Loại bỏ đáp án đúng trước khi gửi đề về trình duyệt sinh viên."""
    out = []
    for it in questions:
        c = dict(it)
        c.pop("answer", None)
        out.append(c)
    return out


def qr_grade_attempt(questions, answers):
    """Chấm điểm tự động bài làm của sinh viên; trả về (raw_score, max_score, per_question_correct)."""
    raw, max_s = 0.0, 0.0
    per_q = {}
    for it in questions:
        qi = str(it["q_index"])
        pts = float(it.get("points") or 1.0)
        qtype = it.get("qtype", "TN")
        ans_given = answers.get(qi, "")
        correct_ans = it.get("answer", "")
        is_ok = False
        if qtype == "TN":
            is_ok = bool(ans_given) and str(ans_given).strip().upper() == str(correct_ans).strip().upper()
        elif qtype == "DS":
            n_sub = max(1, len(it.get("options") or []))
            g_str = "".join(validation._norm_ds(ch) for ch in str(ans_given or ""))
            c_str = "".join(validation._norm_ds(ch) for ch in str(correct_ans or ""))
            is_ok = len(g_str) == n_sub and g_str == c_str
        elif qtype == "DT":
            accepted = [validation._norm_dt(x) for x in re.split(r"\s*[|/]\s*", str(correct_ans)) if x.strip()]
            is_ok = bool(ans_given) and validation._norm_dt(ans_given) in accepted
        if qtype != "TL":
            max_s += pts
            if is_ok:
                raw += pts
        per_q[it["id"]] = is_ok
    return round(raw, 2), round(max_s, 2), per_q


def qr_finalize_attempt(attempt_row, status_override=None, strict_cheat=True):
    """Chấm điểm và chốt trạng thái nộp bài cho một attempt (an toàn khi gọi lặp lại)."""
    questions = json.loads(attempt_row["questions_json"])
    answers = json.loads(attempt_row["answers_json"] or "{}")
    raw_score, max_score, _ = qr_grade_attempt(questions, answers)
    vcount = int(attempt_row["violation_count"] or 0)
    if strict_cheat:
        pen = 100 if status_override == "locked_cheat" or vcount >= 4 else qr_penalty_pct(vcount)
        final_status = status_override or ("locked_cheat" if vcount >= 4 else "submitted")
    else:
        pen = 0
        final_status = status_override if status_override and status_override != "locked_cheat" else "submitted"
    final_score = round(raw_score * (100 - pen) / 100.0, 2)
    now = datetime.now().isoformat(timespec="seconds")
    db.q("""UPDATE student_attempts
         SET status=?, submitted_at=CASE WHEN submitted_at='' THEN ? ELSE submitted_at END,
             raw_score=?, penalty_pct=?, final_score=?, max_score=?
         WHERE id=?""",
      (final_status, now, raw_score, pen, final_score, max_score, attempt_row["id"]))
    return {"status": final_status, "raw_score": raw_score, "penalty_pct": pen,
            "final_score": final_score, "max_score": max_score}


def _parse_roster_input(body):
    """Đọc danh sách SV từ body.rows ([{student_code, student_name}]) hoặc body.text (CSV/tab/dòng)."""
    rows = []
    if isinstance(body.get("rows"), list):
        for r in body["rows"]:
            sc = str(r.get("student_code") or "").strip().upper()
            sn = str(r.get("student_name") or "").strip()
            if sc:
                rows.append((sc, sn))
    elif body.get("text"):
        for line in str(body["text"]).splitlines():
            line = line.strip()
            if not line:
                continue
            parts = re.split(r"[\t,;]+", line, maxsplit=1)
            sc = parts[0].strip().upper()
            sn = parts[1].strip() if len(parts) > 1 else ""
            if sc and sc.lower() not in ("mssv", "ma sv", "mã sv", "student_code", "id"):
                rows.append((sc, sn))
    return rows


def _qr_sections_from_quick(quick):
    """Tạo sections chuẩn từ lựa chọn nhanh (1 phần dict hoặc danh sách nhiều phần)."""
    parts = quick if isinstance(quick, list) else [quick]
    if not parts:
        raise ValueError("Chưa có phần câu hỏi nào")
    sections = []
    used_counts = {}  # (chapter_id, bloom) -> số câu đã phân bổ ở các phần trước
    for idx, part in enumerate(parts, 1):
        n_req = max(1, min(100, int(part.get("num_questions") or 10)))
        qtype = str(part.get("qtype") or "").strip().upper()
        tasks = [str(x) for x in (part.get("tasks") or []) if x is not None]
        stitle = str(part.get("title") or "").strip() or (f"Phần {idx}" if len(parts) > 1 else "Bài thi trắc nghiệm")
        ch_ids = [int(x) for x in (part.get("chapter_ids") or []) if str(x).isdigit()]
        if not ch_ids:
            tb_id = int(part.get("textbook_id") or 0)
            co_id = int(part.get("course_id") or 0)
            if tb_id:
                ch_ids = [r["id"] for r in db.q("SELECT id FROM chapters WHERE textbook_id=? ORDER BY id", (tb_id,), True)]
            elif co_id:
                ch_ids = [r["id"] for r in db.q(
                    "SELECT ch.id FROM chapters ch JOIN course_textbooks ct ON ct.textbook_id=ch.textbook_id WHERE ct.course_id=? ORDER BY ch.id",
                    (co_id,), True)]
        if not ch_ids:
            raise ValueError(f"{stitle}: chưa chọn chương/bài nào để lấy câu hỏi")
        ph = ",".join("?" * len(ch_ids))
        sql = f"SELECT chapter_id, bloom, COUNT(*) AS cnt FROM questions WHERE chapter_id IN ({ph}) AND status='da_duyet' AND passage_id IS NULL"
        args = list(ch_ids)
        if qtype:
            sql += " AND qtype=?"
            args.append(qtype)
        tsql, targs = task_sql(tasks)
        sql += tsql
        args += targs
        sql += " GROUP BY chapter_id, bloom"
        avail = db.q(sql, args, True)
        tkey = tuple(sorted(tasks))
        pool_cells = []
        for r in avail:
            uk = (r["chapter_id"], r["bloom"], qtype, tkey)
            left = r["cnt"] - used_counts.get(uk, 0)
            if left > 0:
                pool_cells.append([r["chapter_id"], r["bloom"], left])
        total_avail = sum(c[2] for c in pool_cells)
        if total_avail < n_req:
            raise ValueError(f"{stitle}: chỉ còn {total_avail} câu đã duyệt phù hợp (cần {n_req} câu)")
        rem = n_req
        matrix_map = {}
        random.shuffle(pool_cells)
        while rem > 0:
            progressed = False
            for cell in pool_cells:
                if rem <= 0:
                    break
                if cell[2] > 0:
                    k = (cell[0], cell[1])
                    uk = (cell[0], cell[1], qtype, tkey)
                    matrix_map[k] = matrix_map.get(k, 0) + 1
                    used_counts[uk] = used_counts.get(uk, 0) + 1
                    cell[2] -= 1
                    rem -= 1
                    progressed = True
            if not progressed:
                break
        matrix = [{"chapter_id": ch_i, "bloom": bl_i, "n": cnt} for (ch_i, bl_i), cnt in matrix_map.items()]
        sections.append({"title": stitle, "qtype": qtype, "tasks": tasks, "shuffle": True, "matrix": matrix, "passages": []})
    return sections


def qr_create_session(body):
    title = str(body.get("title") or "").strip()
    if not title:
        raise ValueError("Nhập tên phòng thi")
    sections = body.get("sections")
    cfg_name = ""
    if not sections and body.get("quick"):
        sections = _qr_sections_from_quick(body["quick"])
    elif not sections and body.get("config_id"):
        cfg = db.q("SELECT name, config FROM exam_configs WHERE id=?", (int(body["config_id"]),), fetch=True)
        if not cfg:
            raise ValueError("Không tìm thấy cấu hình đề đã lưu")
        cfg_name = cfg[0]["name"]
        parsed = json.loads(cfg[0]["config"])
        sections = parsed.get("sections") if isinstance(parsed, dict) else parsed
    if not sections or not any(section_has_content(s) for s in sections):
        hint = f"Cấu hình '{cfg_name}' " if cfg_name else "Cấu hình đề "
        raise ValueError(f"{hint}chưa chọn số câu hỏi cho phần nào. Thầy có thể dùng chế độ 'Chọn nhanh theo Học phần/Chương'!")
    # kiểm tra trước xem ngân hàng có đủ câu cho ma trận không
    preview_exam(sections)
    duration_min = max(1, min(240, int(body.get("duration_min") or 30)))
    allow_unlisted = 1 if body.get("allow_unlisted", True) else 0
    shuffle = 1 if body.get("shuffle", True) else 0
    tunnel_url = str(body.get("tunnel_url") or "").strip().rstrip("/")
    show_result = str(body.get("show_result") or "none").strip().lower()
    if show_result not in ("none", "score", "detail"):
        show_result = "none"
    strict_cheat = 1 if body.get("strict_cheat", True) else 0
    blur_grace_sec = max(0, min(30, int(body.get("blur_grace_sec") if body.get("blur_grace_sec") is not None else 3)))
    init_status = "waiting" if body.get("use_lobby") else "open"
    code = qr_gen_session_code()
    now = datetime.now().isoformat(timespec="seconds")
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        cur = conn.execute(
            """INSERT INTO exam_sessions(code, title, sections_json, duration_min, allow_unlisted,
               shuffle, tunnel_url, status, show_result, strict_cheat, blur_grace_sec, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (code, title, json.dumps(sections, ensure_ascii=False), duration_min,
             allow_unlisted, shuffle, tunnel_url, init_status, show_result, strict_cheat, blur_grace_sec, now),
        )
        sid = cur.lastrowid
        roster_rows = _parse_roster_input(body)
        if roster_rows:
            conn.executemany(
                "INSERT OR IGNORE INTO session_roster(session_id, student_code, student_name) VALUES(?,?,?)",
                [(sid, sc, sn) for sc, sn in roster_rows],
            )
        conn.commit()
    return {"id": sid, "code": code, "title": title}


def qr_list_sessions():
    rows = db.q("SELECT * FROM exam_sessions ORDER BY id DESC", fetch=True)
    lan_ip = get_lan_ip()
    out = []
    for r in rows:
        sid = r["id"]
        rcnt = db.q("SELECT COUNT(*) AS n FROM session_roster WHERE session_id=?", (sid,), True)[0]["n"]
        att = db.q("SELECT status, COUNT(*) AS n FROM student_attempts WHERE session_id=? GROUP BY status", (sid,), True)
        counts = {a["status"]: a["n"] for a in att}
        base_url = r["tunnel_url"] or f"http://{lan_ip}:{PORT}"
        out.append({
            "id": sid, "code": r["code"], "title": r["title"],
            "duration_min": r["duration_min"], "allow_unlisted": bool(r["allow_unlisted"]),
            "shuffle": bool(r["shuffle"]), "tunnel_url": r["tunnel_url"],
            "status": r["status"], "show_result": r.get("show_result", "none"), "created_at": r["created_at"],
            "roster_count": rcnt,
            "waiting_count": counts.get("waiting", 0),
            "doing_count": counts.get("doing", 0),
            "submitted_count": counts.get("submitted", 0) + counts.get("locked_cheat", 0),
            "join_url": f"{base_url}/thi/{r['code']}",
            "lan_url": f"http://{lan_ip}:{PORT}/thi/{r['code']}",
        })
    return {"lan_ip": lan_ip, "port": PORT, "sessions": out}


def qr_get_session_detail(session_id):
    rows = db.q("SELECT * FROM exam_sessions WHERE id=?", (int(session_id),), fetch=True)
    if not rows:
        raise ValueError("Không tìm thấy phòng thi")
    s = rows[0]
    lan_ip = get_lan_ip()
    base_url = s["tunnel_url"] or f"http://{lan_ip}:{PORT}"
    roster = {r["student_code"]: r["student_name"]
              for r in db.q("SELECT student_code, student_name FROM session_roster WHERE session_id=?", (s["id"],), True)}
    attempts = db.q("SELECT * FROM student_attempts WHERE session_id=? ORDER BY id", (s["id"],), True)
    att_map = {a["student_code"]: a for a in attempts}
    all_codes = list(roster.keys()) + [a["student_code"] for a in attempts if a["student_code"] not in roster]
    students = []
    now_dt = datetime.now()
    submitted_scores = []
    q_stats = {}
    for sc in all_codes:
        a = att_map.get(sc)
        if a and a["status"] == "doing":
            try:
                if datetime.fromisoformat(a["expires_at"]) <= now_dt:
                    qr_finalize_attempt(a, strict_cheat=bool(s.get("strict_cheat", 1)))
                    a = db.q("SELECT * FROM student_attempts WHERE id=?", (a["id"],), True)[0]
            except ValueError:
                pass
        if a and a["status"] in ("submitted", "locked_cheat"):
            submitted_scores.append(float(a["final_score"] or 0))
            try:
                qs_list = json.loads(a["questions_json"] or "[]")
                ans_dict = json.loads(a["answers_json"] or "{}")
                _, _, per_q = qr_grade_attempt(qs_list, ans_dict)
                for it in qs_list:
                    if it.get("qtype") == "TL":
                        continue
                    qid = it["id"]
                    st_q = q_stats.setdefault(qid, {
                        "id": qid, "code": it.get("code", ""), "content": it.get("content", ""),
                        "answer": it.get("answer", ""), "ok": 0, "total": 0
                    })
                    st_q["total"] += 1
                    if per_q.get(qid):
                        st_q["ok"] += 1
            except Exception:
                pass
        logs = []
        if a:
            logs = db.q("SELECT event_type, detail, created_at FROM violation_logs WHERE attempt_id=? ORDER BY id DESC LIMIT 10",
                     (a["id"],), True)
        students.append({
            "attempt_id": a["id"] if a else 0,
            "student_code": sc,
            "student_name": (a["student_name"] if a and a["student_name"] else roster.get(sc, "")),
            "in_roster": sc in roster,
            "status": a["status"] if a else "not_joined",
            "violation_count": a["violation_count"] if a else 0,
            "raw_score": a["raw_score"] if a else 0,
            "penalty_pct": a["penalty_pct"] if a else 0,
            "final_score": a["final_score"] if a else 0,
            "max_score": a["max_score"] if a else 0,
            "started_at": a["started_at"] if a else "",
            "expires_at": a["expires_at"] if a else "",
            "submitted_at": a["submitted_at"] if a else "",
            "logs": logs,
        })
    hardest = []
    for item in q_stats.values():
        if item["total"] > 0:
            rate = round(item["ok"] * 100.0 / item["total"], 1)
            hardest.append({
                "code": item["code"], "content": item["content"], "answer": item["answer"],
                "ok": item["ok"], "total": item["total"], "rate_pct": rate
            })
    hardest.sort(key=lambda x: (x["rate_pct"], -x["total"]))
    summary = {
        "submitted_total": len(submitted_scores),
        "avg_score": round(sum(submitted_scores) / len(submitted_scores), 2) if submitted_scores else 0,
        "max_achieved": max(submitted_scores) if submitted_scores else 0,
        "min_achieved": min(submitted_scores) if submitted_scores else 0,
        "hardest_questions": hardest[:10],
    }
    return {
        "session": {
            "id": s["id"], "code": s["code"], "title": s["title"],
            "duration_min": s["duration_min"], "allow_unlisted": bool(s["allow_unlisted"]),
            "shuffle": bool(s["shuffle"]), "tunnel_url": s["tunnel_url"],
            "status": s["status"], "show_result": s.get("show_result", "none"), "created_at": s["created_at"],
            "join_url": f"{base_url}/thi/{s['code']}",
            "lan_url": f"http://{lan_ip}:{PORT}/thi/{s['code']}",
        },
        "students": students,
        "summary": summary,
    }


def qr_import_roster(session_id, body):
    s = db.q("SELECT id FROM exam_sessions WHERE id=?", (int(session_id),), True)
    if not s:
        raise ValueError("Không tìm thấy phòng thi")
    rows = _parse_roster_input(body)
    if not rows:
        raise ValueError("Danh sách sinh viên trống hoặc sai định dạng (mỗi dòng: MSSV, Họ tên)")
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        conn.executemany(
            """INSERT INTO session_roster(session_id, student_code, student_name) VALUES(?,?,?)
               ON CONFLICT(session_id, student_code) DO UPDATE SET student_name=
               CASE WHEN excluded.student_name<>'' THEN excluded.student_name ELSE session_roster.student_name END""",
            [(int(session_id), sc, sn) for sc, sn in rows],
        )
        conn.commit()
    return {"ok": True, "added": len(rows)}


def qr_update_session(session_id, body):
    s = db.q("SELECT * FROM exam_sessions WHERE id=?", (int(session_id),), True)
    if not s:
        raise ValueError("Không tìm thấy phòng thi")
    if "tunnel_url" in body:
        turl = str(body.get("tunnel_url") or "").strip().rstrip("/")
        db.q("UPDATE exam_sessions SET tunnel_url=? WHERE id=?", (turl, int(session_id)))
    if "status" in body:
        st = body["status"] if body["status"] in ("waiting", "open", "closed") else "open"
        now = datetime.now().isoformat(timespec="seconds") if st == "closed" else ""
        db.q("UPDATE exam_sessions SET status=?, closed_at=? WHERE id=?", (st, now, int(session_id)))
    return {"ok": True}


def qr_attempt_action(session_id, body):
    sid = int(session_id)
    st_code = str(body.get("student_code") or "").strip().upper()
    action = str(body.get("action") or "").strip()
    if not st_code:
        raise ValueError("Thiếu MSSV")
    with _QR_LOCK:
        rows = db.q("SELECT * FROM student_attempts WHERE session_id=? AND student_code=?", (sid, st_code), True)
        if not rows:
            raise ValueError("Sinh viên chưa check-in vào phòng thi")
        att = rows[0]
        if action == "reset_viol":
            new_status = "doing" if att["status"] == "locked_cheat" else att["status"]
            exp_str = att["expires_at"]
            if new_status == "doing" and exp_str:
                try:
                    if datetime.fromisoformat(exp_str) <= datetime.now():
                        exp_str = (datetime.now() + timedelta(minutes=5)).isoformat(timespec="seconds")
                except ValueError:
                    pass
            db.q("""UPDATE student_attempts
                 SET violation_count=0, penalty_pct=0, status=?, expires_at=?,
                     submitted_at=CASE WHEN ?='doing' THEN '' ELSE submitted_at END
                 WHERE id=?""",
              (new_status, exp_str, new_status, att["id"]))
            if new_status == "doing":
                db.q("UPDATE student_attempts SET raw_score=0, final_score=0 WHERE id=?", (att["id"],))
            return {"ok": True}
        if action == "add_time":
            if att["status"] != "doing":
                raise ValueError("Chỉ cộng thêm giờ cho sinh viên đang làm bài")
            mins = max(1, min(60, int(body.get("minutes") or 5)))
            base_dt = max(datetime.now(), datetime.fromisoformat(att["expires_at"]))
            new_exp = (base_dt + timedelta(minutes=mins)).isoformat(timespec="seconds")
            db.q("UPDATE student_attempts SET expires_at=? WHERE id=?", (new_exp, att["id"]))
            return {"ok": True, "expires_at": new_exp}
        raise ValueError("Thao tác không hợp lệ")


def qr_force_submit_all(session_id):
    sid = int(session_id)
    with _QR_LOCK:
        srows = db.q("SELECT strict_cheat FROM exam_sessions WHERE id=?", (sid,), True)
        strict = bool(srows[0].get("strict_cheat", 1)) if srows else True
        atts = db.q("SELECT * FROM student_attempts WHERE session_id=? AND status='doing'", (sid,), True)
        for a in atts:
            qr_finalize_attempt(a, strict_cheat=strict)
        now = datetime.now().isoformat(timespec="seconds")
        db.q("UPDATE exam_sessions SET status='closed', closed_at=? WHERE id=?", (now, sid))
    return {"ok": True, "submitted_count": len(atts)}


def qr_export_session(session_id, fmt="csv"):
    detail = qr_get_session_detail(session_id)
    s = detail["session"]
    headers = ["MSSV", "Họ tên", "Trạng thái", "Số lần vi phạm", "Phạt (%)",
               "Điểm gốc", "Điểm sau phạt", "Điểm tối đa", "Bắt đầu", "Nộp bài"]
    st_label = {"not_joined": "Chưa vào", "doing": "Đang làm", "submitted": "Đã nộp", "locked_cheat": "Khóa (Gian lận)"}
    rows = []
    for st in detail["students"]:
        rows.append([
            st["student_code"], st["student_name"], st_label.get(st["status"], st["status"]),
            st["violation_count"], st["penalty_pct"], st["raw_score"],
            st["final_score"], st["max_score"], st["started_at"], st["submitted_at"],
        ])
    if fmt == "xlsx":
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "BangDiem"
        ws.append([f"Phòng thi: {s['title']} ({s['code']})"])
        ws.append(headers)
        for r in rows:
            ws.append(r)
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue(), f"bang_diem_{s['code']}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(headers)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8-sig"), f"bang_diem_{s['code']}.csv", "text/csv; charset=utf-8"


def qr_record_session_stats(session_id):
    s = db.q("SELECT code FROM exam_sessions WHERE id=?", (int(session_id),), True)
    if not s:
        raise ValueError("Không tìm thấy phòng thi")
    atts = db.q("SELECT questions_json, answers_json FROM student_attempts WHERE session_id=? AND status IN ('submitted','locked_cheat')",
             (int(session_id),), True)
    if not atts:
        raise ValueError("Chưa có bài nộp nào để thống kê")
    totals = {}
    for a in atts:
        qs = json.loads(a["questions_json"])
        ans = json.loads(a["answers_json"] or "{}")
        _, _, per_q = qr_grade_attempt(qs, ans)
        for it in qs:
            if it.get("qtype") == "TL" or not it.get("code"):
                continue
            c = it["code"]
            totals.setdefault(c, [0, 0])
            totals[c][1] += 1
            if per_q.get(it["id"]):
                totals[c][0] += 1
    rows = [(c, round(ok * 100.0 / tot, 1)) for c, (ok, tot) in totals.items() if tot > 0]
    res = record_results(f"QR-{s[0]['code']}", rows)
    try:
        from assessment_analytics import AssessmentAnalytics

        ap_db = os.path.join(DATA_DIR, "data", "assessment_platform.db")
        res["assessment_calibration"] = AssessmentAnalytics(ap_db).ingest_qr_session(
            int(session_id), qbank_db_path=runtime.DB_PATH
        )
    except Exception as exc:
        res["assessment_calibration_error"] = str(exc)
    return res


def qr_delete_session(session_id):
    sid = int(session_id)
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        conn.execute("DELETE FROM violation_logs WHERE attempt_id IN (SELECT id FROM student_attempts WHERE session_id=?)", (sid,))
        conn.execute("DELETE FROM student_attempts WHERE session_id=?", (sid,))
        conn.execute("DELETE FROM session_roster WHERE session_id=?", (sid,))
        conn.execute("DELETE FROM exam_sessions WHERE id=?", (sid,))
        conn.commit()
    return {"ok": True}


def qr_student_session_info(code):
    rows = db.q("SELECT code, title, duration_min, allow_unlisted, status, strict_cheat, blur_grace_sec FROM exam_sessions WHERE code=?",
             (str(code).strip().upper(),), True)
    if not rows:
        raise ValueError("Mã phòng thi không tồn tại")
    return rows[0]


def _qr_get_attempt(session_code, token):
    s = db.q("SELECT * FROM exam_sessions WHERE code=?", (str(session_code).strip().upper(),), True)
    if not s:
        raise ValueError("Mã phòng thi không tồn tại")
    rows = db.q("SELECT * FROM student_attempts WHERE session_id=? AND attempt_token=?",
             (s[0]["id"], str(token or "")), True)
    if not rows:
        raise PermissionError("Phiên làm bài đã hết hạn hoặc đã đăng nhập ở thiết bị khác")
    return s[0], rows[0]


def _qr_result_payload(att_row, show_result):
    mode = str(show_result or "none").lower()
    if mode not in ("score", "detail"):
        return {}
    out = {
        "show_result": mode,
        "raw_score": att_row["raw_score"],
        "penalty_pct": att_row["penalty_pct"],
        "final_score": att_row["final_score"],
        "max_score": att_row["max_score"],
    }
    if mode == "detail":
        questions = json.loads(att_row["questions_json"])
        answers = json.loads(att_row["answers_json"] or "{}")
        _, _, per_q = qr_grade_attempt(questions, answers)
        out["review"] = [
            {
                "q_index": it["q_index"],
                "content": it.get("content", ""),
                "your_answer": answers.get(str(it["q_index"]), ""),
                "correct_answer": it.get("answer", ""),
                "is_correct": bool(per_q.get(it["id"])),
            }
            for it in questions
        ]
    return out


def _norm_student_code_from_name(name):
    """Tạo mã định danh chuẩn hóa (không dấu, viết hoa) từ họ tên sinh viên."""
    s = unicodedata.normalize("NFKD", str(name or "").replace("đ", "d").replace("Đ", "D"))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"\s+", " ", s).strip().upper()
    return s[:40]


def qr_student_checkin(body):
    scode = str(body.get("session_code") or "").strip().upper()
    st_code = str(body.get("student_code") or "").strip().upper()
    st_name = re.sub(r"\s+", " ", str(body.get("student_name") or "").strip())
    if not st_code and st_name:
        st_code = _norm_student_code_from_name(st_name)
    if not scode or not st_code:
        raise ValueError("Vui lòng nhập đầy đủ mã phòng và Họ tên")
    with _QR_LOCK:
        srows = db.q("SELECT * FROM exam_sessions WHERE code=?", (scode,), True)
        if not srows:
            raise ValueError("Mã phòng thi không tồn tại")
        sess = srows[0]
        if sess["status"] == "closed":
            raise ValueError("Phòng thi đã đóng")
        existing = db.q("SELECT * FROM student_attempts WHERE session_id=? AND student_code=?",
                     (sess["id"], st_code), True)
        if sess["status"] == "waiting":
            roster = db.q("SELECT student_name FROM session_roster WHERE session_id=? AND student_code=?",
                       (sess["id"], st_code), True)
            if roster:
                st_name = roster[0]["student_name"] or st_name
            elif not sess["allow_unlisted"]:
                raise ValueError("MSSV của bạn không có trong danh sách phòng thi này")
            elif not st_name and not existing:
                raise ValueError("Vui lòng nhập Họ và tên để vào phòng chờ")
            if not existing:
                token = secrets.token_urlsafe(24)
                db.q("""INSERT INTO student_attempts(session_id, student_code, student_name, attempt_token,
                     questions_json, answers_json, violation_count, started_at, expires_at, status)
                     VALUES(?,?,?,?,'[]','{}',0,'','','waiting')""",
                  (sess["id"], st_code, st_name, token))
            else:
                st_name = existing[0]["student_name"] or st_name
            return {"waiting": True, "submitted": False, "session_code": scode,
                    "title": sess["title"], "student_code": st_code, "student_name": st_name}
        now = datetime.now()
        if existing:
            att = existing[0]
            if att["status"] == "waiting":
                questions = qr_build_student_exam(sess["sections_json"], shuffle=bool(sess["shuffle"]))
                token = secrets.token_urlsafe(24)
                exp = now + timedelta(minutes=int(sess["duration_min"]))
                db.q("""UPDATE student_attempts
                     SET attempt_token=?, questions_json=?, started_at=?, expires_at=?, status='doing'
                     WHERE id=?""",
                  (token, json.dumps(questions, ensure_ascii=False),
                   now.isoformat(timespec="seconds"), exp.isoformat(timespec="seconds"), att["id"]))
                return {
                    "waiting": False,
                    "submitted": False,
                    "attempt_token": token,
                    "session_code": scode,
                    "title": sess["title"],
                    "student_code": st_code,
                    "student_name": att["student_name"],
                    "questions": qr_sanitize_questions(questions),
                    "answers": {},
                    "violation_count": 0,
                    "remaining_sec": int(sess["duration_min"]) * 60,
                    "blur_grace_sec": int(sess.get("blur_grace_sec") if sess.get("blur_grace_sec") is not None else 3),
                }
            if att["status"] in ("submitted", "locked_cheat"):
                res = {"submitted": True, "student_code": st_code, "student_name": att["student_name"],
                       "title": sess["title"]}
                res.update(_qr_result_payload(att, sess.get("show_result", "none")))
                return res
            exp = datetime.fromisoformat(att["expires_at"])
            if exp <= now:
                qr_finalize_attempt(att)
                att = db.q("SELECT * FROM student_attempts WHERE id=?", (att["id"],), True)[0]
                res = {"submitted": True, "student_code": st_code, "student_name": att["student_name"],
                       "title": sess["title"]}
                res.update(_qr_result_payload(att, sess.get("show_result", "none")))
                return res
            new_token = secrets.token_urlsafe(24)
            db.q("UPDATE student_attempts SET attempt_token=? WHERE id=?", (new_token, att["id"]))
            questions = json.loads(att["questions_json"])
            return {
                "submitted": False,
                "attempt_token": new_token,
                "session_code": scode,
                "title": sess["title"],
                "student_code": st_code,
                "student_name": att["student_name"],
                "questions": qr_sanitize_questions(questions),
                "answers": json.loads(att["answers_json"] or "{}"),
                "violation_count": att["violation_count"],
                "remaining_sec": max(1, int((exp - now).total_seconds())),
                "blur_grace_sec": int(sess.get("blur_grace_sec") if sess.get("blur_grace_sec") is not None else 3),
            }
        roster = db.q("SELECT student_name FROM session_roster WHERE session_id=? AND student_code=?",
                   (sess["id"], st_code), True)
        if roster:
            st_name = roster[0]["student_name"] or st_name
        elif not sess["allow_unlisted"]:
            raise ValueError("MSSV của bạn không có trong danh sách phòng thi này")
        elif not st_name:
            raise ValueError("Vui lòng nhập Họ và tên để check-in")
        questions = qr_build_student_exam(sess["sections_json"], shuffle=bool(sess["shuffle"]))
        token = secrets.token_urlsafe(24)
        exp = now + timedelta(minutes=int(sess["duration_min"]))
        db.q("""INSERT INTO student_attempts(session_id, student_code, student_name, attempt_token,
             questions_json, answers_json, violation_count, started_at, expires_at, status)
             VALUES(?,?,?,?,?,'{}',0,?,?,'doing')""",
          (sess["id"], st_code, st_name, token, json.dumps(questions, ensure_ascii=False),
           now.isoformat(timespec="seconds"), exp.isoformat(timespec="seconds")))
        return {
            "submitted": False,
            "attempt_token": token,
            "session_code": scode,
            "title": sess["title"],
            "student_code": st_code,
            "student_name": st_name,
            "questions": qr_sanitize_questions(questions),
            "answers": {},
            "violation_count": 0,
            "remaining_sec": int(sess["duration_min"]) * 60,
            "blur_grace_sec": int(sess.get("blur_grace_sec") if sess.get("blur_grace_sec") is not None else 3),
        }


def qr_student_answer(body):
    with _QR_LOCK:
        _, att = _qr_get_attempt(body.get("session_code"), body.get("attempt_token"))
        if att["status"] != "doing":
            return {"ok": True, "submitted": True, "remaining_sec": 0}
        now = datetime.now()
        exp = datetime.fromisoformat(att["expires_at"])
        if exp <= now:
            qr_finalize_attempt(att)
            return {"ok": True, "submitted": True, "remaining_sec": 0}
        ans = json.loads(att["answers_json"] or "{}")
        batch = body.get("answers")
        if isinstance(batch, dict):
            for k, v in batch.items():
                if str(k).strip():
                    ans[str(k)] = str(v or "")
        elif isinstance(batch, list):
            for item in batch:
                if isinstance(item, dict) and str(item.get("q_index") or "").strip():
                    ans[str(item["q_index"])] = str(item.get("value") or "")
        else:
            qi = str(body.get("q_index") or "")
            val = str(body.get("value") or "")
            if qi:
                ans[qi] = val
        db.q("UPDATE student_attempts SET answers_json=? WHERE id=?", (json.dumps(ans, ensure_ascii=False), att["id"]))
        rem = max(0, int((exp - now).total_seconds()))
        return {"ok": True, "submitted": False, "remaining_sec": rem}


def qr_student_violation(body):
    with _QR_LOCK:
        sess, att = _qr_get_attempt(body.get("session_code"), body.get("attempt_token"))
        if att["status"] != "doing":
            return {"violation_count": att["violation_count"], "penalty_pct": att["penalty_pct"], "locked": True}
        ev = str(body.get("event_type") or "window_blur")[:40]
        detail = str(body.get("detail") or "")[:200]
        now = datetime.now().isoformat(timespec="seconds")
        new_v = int(att["violation_count"] or 0) + 1
        db.q("INSERT INTO violation_logs(attempt_id, event_type, detail, created_at) VALUES(?,?,?,?)",
          (att["id"], ev, detail, now))
        db.q("UPDATE student_attempts SET violation_count=? WHERE id=?", (new_v, att["id"]))
        strict = bool(sess.get("strict_cheat", 1))
        pen = qr_penalty_pct(new_v) if strict else 0
        locked = strict and new_v >= 4
        if locked:
            att_updated = db.q("SELECT * FROM student_attempts WHERE id=?", (att["id"],), True)[0]
            qr_finalize_attempt(att_updated, status_override="locked_cheat", strict_cheat=True)
        return {"violation_count": new_v, "penalty_pct": pen, "locked": locked, "strict_cheat": strict}


def qr_student_submit(body):
    with _QR_LOCK:
        sess, att = _qr_get_attempt(body.get("session_code"), body.get("attempt_token"))
        if att["status"] == "doing":
            batch = body.get("answers")
            if isinstance(batch, dict) and batch:
                ans = json.loads(att["answers_json"] or "{}")
                for k, v in batch.items():
                    if str(k).strip():
                        ans[str(k)] = str(v or "")
                db.q("UPDATE student_attempts SET answers_json=? WHERE id=?", (json.dumps(ans, ensure_ascii=False), att["id"]))
                att = db.q("SELECT * FROM student_attempts WHERE id=?", (att["id"],), True)[0]
            tele = body.get("telemetry")
            if isinstance(tele, dict):
                try:
                    db.q("UPDATE student_attempts SET telemetry_json=? WHERE id=?", (json.dumps(tele, ensure_ascii=False), att["id"]))
                except sqlite3.OperationalError:
                    pass
            qr_finalize_attempt(att, strict_cheat=bool(sess.get("strict_cheat", 1)))
            att = db.q("SELECT * FROM student_attempts WHERE id=?", (att["id"],), True)[0]
        res = {"ok": True, "submitted": True}
        res.update(_qr_result_payload(att, sess.get("show_result", "none")))
        return res


# --- Cloudflare Quick Tunnel tự động (1 nút bấm cho giáo viên)
_TUNNEL_STATE = {"proc": None, "url": "", "error": ""}
_TUNNEL_LOCK = threading.Lock()
_CF_WIN_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
_CF_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.I)


def find_cloudflared():
    """Tìm file thực thi cloudflared trong thư mục data hoặc PATH hệ thống."""
    local = os.path.join(DATA_DIR, "data", "cloudflared.exe" if sys.platform == "win32" else "cloudflared")
    if os.path.isfile(local):
        return local
    return shutil.which("cloudflared") or ""


def ensure_cloudflared():
    """Tải cloudflared.exe chính thức (chỉ lần đầu) nếu máy giáo viên chưa có."""
    exe = find_cloudflared()
    if exe:
        return exe
    if sys.platform != "win32":
        raise ValueError("Chưa cài cloudflared trên hệ thống")
    dest = os.path.join(DATA_DIR, "data", "cloudflared.exe")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    try:
        req = urlreq.Request(_CF_WIN_URL, headers={"User-Agent": "QBank/2.0"})
        with urlreq.urlopen(req, timeout=60) as resp, open(tmp, "wb") as f:
            shutil.copyfileobj(resp, f)
        os.replace(tmp, dest)
    except Exception as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise ValueError(f"Không tải được cloudflared: {e}")
    return dest


def qr_tunnel_status():
    p = _TUNNEL_STATE.get("proc")
    running = p is not None and p.poll() is None
    if not running and p is not None:
        _TUNNEL_STATE["proc"] = None
        _TUNNEL_STATE["url"] = ""
    return {
        "running": running,
        "url": _TUNNEL_STATE["url"] if running else "",
        "installed": bool(find_cloudflared()),
        "error": _TUNNEL_STATE["error"],
    }


def qr_tunnel_start(session_id=None):
    with _TUNNEL_LOCK:
        st = qr_tunnel_status()
        if st["running"] and st["url"]:
            if session_id:
                db.q("UPDATE exam_sessions SET tunnel_url=? WHERE id=?", (st["url"], int(session_id)))
            return st
        exe = ensure_cloudflared()
        _TUNNEL_STATE["url"] = ""
        _TUNNEL_STATE["error"] = ""
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            [exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{PORT}"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", creationflags=flags,
        )
        _TUNNEL_STATE["proc"] = proc

        def _reader():
            try:
                for line in proc.stdout:
                    m = _CF_URL_RE.search(line)
                    if m and not _TUNNEL_STATE["url"]:
                        _TUNNEL_STATE["url"] = m.group(0).rstrip("/")
            except Exception:
                pass

        threading.Thread(target=_reader, daemon=True).start()
        deadline = time.time() + 25
        while time.time() < deadline:
            if _TUNNEL_STATE["url"]:
                break
            if proc.poll() is not None:
                _TUNNEL_STATE["error"] = "Cloudflared đã thoát bất ngờ"
                _TUNNEL_STATE["proc"] = None
                raise ValueError(_TUNNEL_STATE["error"])
            time.sleep(0.25)
        if not _TUNNEL_STATE["url"]:
            qr_tunnel_stop()
            raise ValueError("Hết thời gian chờ link Tunnel (kiểm tra kết nối Internet)")
        if session_id:
            db.q("UPDATE exam_sessions SET tunnel_url=? WHERE id=?", (_TUNNEL_STATE["url"], int(session_id)))
        return qr_tunnel_status()


def qr_tunnel_stop(session_id=None):
    p = _TUNNEL_STATE.get("proc")
    if p is not None:
        try:
            p.terminate()
            p.wait(timeout=3)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
    _TUNNEL_STATE["proc"] = None
    _TUNNEL_STATE["url"] = ""
    if session_id:
        db.q("UPDATE exam_sessions SET tunnel_url='' WHERE id=?", (int(session_id),))
    return {"running": False, "url": "", "installed": bool(find_cloudflared()), "error": ""}


import atexit
atexit.register(qr_tunnel_stop)


def mechanical_audit(body):
    """Chạy audit cơ học (không dùng AI) trên tập câu hỏi theo bộ lọc bằng score_question + audit_question_rules."""
    from quality_score import score_question

    sql, args = QUESTION_SQL + " WHERE 1=1", []
    if body.get("chapter_id"):
        sql += " AND qs.chapter_id=?"; args.append(int(body["chapter_id"]))
    if body.get("textbook_id"):
        sql += " AND t.id=?"; args.append(int(body["textbook_id"]))
    if body.get("course_id"):
        sql += " AND EXISTS (SELECT 1 FROM course_textbooks ct WHERE ct.textbook_id = t.id AND ct.course_id = ?)"
        args.append(int(body["course_id"]))

    raw_statuses = body.get("statuses")
    if isinstance(raw_statuses, list) and raw_statuses:
        statuses = [str(s) for s in raw_statuses if str(s) in STATUSES]
    else:
        statuses = ["nhap", "da_duyet"]
    if statuses:
        sql += f" AND qs.status IN ({','.join('?' * len(statuses))})"
        args += statuses

    sql += " ORDER BY t.name, ch.code, qs.bloom, qs.id"
    rows = db.q(sql, args, fetch=True)

    require_ruby_sync = bool(body.get("require_ruby_sync", False))
    check_links = bool(body.get("check_links", True))
    only_errors = bool(body.get("only_errors", False))
    max_score_raw = body.get("max_score")
    max_score = int(max_score_raw) if max_score_raw not in (None, "") else None

    flagged = []
    error_questions = 0
    vetoed_questions = 0
    for r in rows:
        item = row_to_api(r)
        res = score_question(
            item,
            require_ruby_sync=require_ruby_sync,
            check_links=check_links,
        )
        issues = res["issues"]
        err_cnt = sum(1 for i in issues if i.get("severity") == "error")
        warn_cnt = sum(1 for i in issues if i.get("severity") == "warning")
        if err_cnt > 0:
            error_questions += 1
        if res["vetoed"]:
            vetoed_questions += 1

        if only_errors:
            keep = err_cnt > 0
        elif max_score is not None:
            keep = res["final_score"] <= max_score or err_cnt > 0
        else:
            keep = len(issues) > 0 or res["vetoed"]
        if not keep:
            continue

        flagged.append({
            "id": item["id"],
            "code": item["code"],
            "chapter_id": item["chapter_id"],
            "chapter_code": normalize_chapter_code(item),
            "chapter_label": item.get("chapter_label", ""),
            "qtype": item.get("qtype", ""),
            "task": item.get("task", ""),
            "status": item.get("status", ""),
            "content": item.get("content", ""),
            "final_score": res["final_score"],
            "grade": res["grade"],
            "vetoed": res["vetoed"],
            "error_count": err_cnt,
            "warning_count": warn_cnt,
            "issues": issues,
        })

    flagged.sort(key=lambda x: (0 if x["error_count"] > 0 else 1, x["final_score"], x["id"]))
    return {
        "scanned": len(rows),
        "flagged": len(flagged),
        "error_questions": error_questions,
        "vetoed_questions": vetoed_questions,
        "items": flagged,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "QBank/2.0"

    def log_message(self, fmt, *args):  # im lặng cho gọn
        pass

    def _send(self, code, body, ctype, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _raw(self):
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def _json_body(self):
        return json.loads(self._raw() or b"{}")

    def _is_localhost(self):
        ip = (self.client_address[0] or "").split("%")[0]
        if ip not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            return False
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        return host in ("", "127.0.0.1", "localhost")

    def _guard(self, fn, write=False, public_test=False):
        try:
            if not public_test and not self._is_localhost():
                return self._json(403, {"error": "Chỉ cho phép truy cập trang quản trị từ máy chủ QBank"})
            if write:
                if public_test:
                    origin = self.headers.get("Origin")
                    host = self.headers.get("Host", "")
                    if origin and host and urlparse(origin).netloc != host:
                        raise ValueError("Yêu cầu từ trang khác đã bị chặn")
                else:
                    self._local_only()
            fn()
        except PermissionError as e:
            self._json(401, {"error": str(e), "kicked": True})
        except NeedConfirm as e:
            self._json(409, {"error": str(e), "confirm": True})
        except ValueError as e:
            self._json(400, {"error": str(e)})
        except sqlite3.IntegrityError as e:
            msg = "Đã tồn tại (trùng tên/mã trong cùng cấp)" if "UNIQUE" in str(e) else "Dữ liệu bị ràng buộc"
            self._json(400, {"error": msg})
        except UpdateError as e:
            self._json(502, {"error": str(e)})
        except Exception as e:  # lỗi bất ngờ: trả về thông báo, không làm sập server
            self._json(500, {"error": f"{type(e).__name__}: {e}"})

    def _local_only(self):
        """Chặn ghi dữ liệu từ trang web khác (CSRF): chỉ nhận Host và Origin của chính server này."""
        if self.headers.get("Host", "") not in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            raise ValueError("Yêu cầu bị chặn: sai địa chỉ máy chủ")
        origin = self.headers.get("Origin")
        if origin and origin not in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
            raise ValueError("Yêu cầu từ trang khác đã bị chặn")

    def _fix_path(self):
        # máy chủ đọc dòng yêu cầu theo latin-1; URL có chữ UTF-8 thô (không mã hóa) được đọc lại thành UTF-8
        self.path = self.path.encode("latin-1", "replace").decode("utf-8", "replace")

    def do_GET(self):
        self._fix_path()
        p = urlparse(self.path).path
        mm = re.fullmatch(r"/media/([^/]+)", p)
        if mm:  # file đính kèm: chỉ phục vụ tên đúng định dạng trong thư mục media
            if not MEDIA_NAME.fullmatch(mm.group(1)) or not os.path.isfile(os.path.join(runtime.MEDIA_DIR, mm.group(1))):
                return self._json(404, {"error": "không tìm thấy file"})
            ext = mm.group(1).rsplit(".", 1)[1]
            ctype = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp",
                     "mp3": "audio/mpeg", "wav": "audio/wav", "ogg": "audio/ogg", "m4a": "audio/mp4"}[ext]
            with open(os.path.join(runtime.MEDIA_DIR, mm.group(1)), "rb") as f:
                data = f.read()
            rng = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if rng and (rng.group(1) or rng.group(2)):  # trình duyệt cần Range để tua audio
                size = len(data)
                if rng.group(1):
                    start, end = int(rng.group(1)), min(int(rng.group(2) or size - 1), size - 1)
                else:  # "-N": N byte cuối
                    start, end = max(size - int(rng.group(2)), 0), size - 1
                if start > end:
                    return self._send(416, b"", ctype, {"Content-Range": f"bytes */{size}"})
                return self._send(206, data[start:end + 1], ctype,
                                  {"Content-Range": f"bytes {start}-{end}/{size}", "Accept-Ranges": "bytes"})
            return self._send(200, data, ctype, {"Accept-Ranges": "bytes"})
        pub = p == "/thi" or p.startswith("/thi/") or p.startswith("/api/test/")
        self._guard(self._get, public_test=pub)

    def do_POST(self):
        self._fix_path()
        p = urlparse(self.path).path
        self._guard(self._post, write=True, public_test=p.startswith("/api/test/"))

    def do_PUT(self):
        self._fix_path()
        self._guard(self._put, write=True)

    def do_DELETE(self):
        self._fix_path()
        self._guard(self._delete, write=True)

    # --- GET
    def _get(self):
        u = urlparse(self.path)
        p, qs = u.path, parse_qs(u.query)
        arg = lambda k: qs.get(k, [""])[0].strip()
        if p in ("/", "/index.html"):
            with open(os.path.join(runtime.STATIC, "index.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if p == "/luyen-nghe":  # trang luyện nghe cho lớp học (chiếu lên máy chiếu)
            with open(os.path.join(runtime.STATIC, "luyen-nghe.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if p == "/qr-test":  # trang quản trị phòng thi QR (chỉ localhost)
            with open(os.path.join(runtime.STATIC, "qr-test.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if p == "/thi" or re.fullmatch(r"/thi/[A-Za-z0-9]+", p):  # trang sinh viên làm bài qua QR
            with open(os.path.join(runtime.STATIC, "thi.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        ts = re.fullmatch(r"/api/test/session/([A-Za-z0-9]+)", p)
        if ts:
            return self._json(200, qr_student_session_info(ts.group(1)))
        if p == "/api/qr-sessions":
            return self._json(200, qr_list_sessions())
        if p == "/api/qr-tunnel/status":
            return self._json(200, qr_tunnel_status())
        qd = re.fullmatch(r"/api/qr-sessions/(\d+)", p)
        if qd:
            return self._json(200, qr_get_session_detail(int(qd.group(1))))
        qpre = re.fullmatch(r"/api/qr-sessions/(\d+)/precheck", p)
        if qpre:
            from quality_score import precheck_qr_session

            return self._json(200, precheck_qr_session(int(qpre.group(1)), qbank_db_path=runtime.DB_PATH))
        qe = re.fullmatch(r"/api/qr-sessions/(\d+)/export", p)
        if qe:
            data, fname, ctype = qr_export_session(int(qe.group(1)), arg("fmt") or "csv")
            return self._send(200, data, ctype, {"Content-Disposition": f'attachment; filename="{fname}"'})
        if p == "/api/listening/sets":
            return self._json(200, listening_sets())
        ls = re.fullmatch(r"/api/listening/sets/(\d+)", p)
        if ls:
            return self._json(200, listening_set(int(ls.group(1))))
        if p == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        if p == "/api/version":
            return self._json(200, {"version": APP_VERSION})
        if p == "/api/update":  # so sánh với GitHub Releases, không ghi gì
            return self._json(200, check_update())
        if p == "/api/questions":
            sql, args = QUESTION_SQL + " WHERE 1=1", []
            if arg("chapter_id"):
                sql += " AND qs.chapter_id=?"; args.append(int(arg("chapter_id")))
            if arg("textbook_id"):
                sql += " AND t.id=?"; args.append(int(arg("textbook_id")))
            if arg("course_id"):  # giáo trình dùng chung: lọc theo mọi học phần đang nối với giáo trình
                sql += " AND EXISTS (SELECT 1 FROM course_textbooks ct WHERE ct.textbook_id = t.id AND ct.course_id = ?)"
                args.append(int(arg("course_id")))
            if arg("bloom"):
                sql += " AND qs.bloom=?"; args.append(int(arg("bloom")))
            if arg("qtype"):
                sql += " AND qs.qtype=?"; args.append(arg("qtype"))
            if arg("task"):  # dạng bài; "_none" = chưa phân loại; "skill:doc" = mọi dạng bài của một kỹ năng
                if arg("task") == "_none":
                    sql += " AND qs.task=''"
                elif arg("task").startswith("skill:"):
                    codes = [t["code"] for t in task_catalog() if t["skill"] == arg("task")[6:]] or ["-"]
                    sql += f" AND qs.task IN ({','.join('?' * len(codes))})"; args += codes
                else:
                    sql += " AND qs.task=?"; args.append(arg("task"))
            if arg("status") in STATUSES:
                sql += " AND qs.status=?"; args.append(arg("status"))
            if arg("tag"):  # thẻ lưu dạng ",a,b," nên khớp ",thẻ," là chính xác
                esc_tag = arg("tag").replace("!", "!!").replace("%", "!%").replace("_", "!_")
                sql += " AND qs.tags LIKE ? ESCAPE '!'"; args.append(f"%,{esc_tag},%")
            kw = arg("q")
            if kw:  # ký tự % _ trong từ khóa được coi là chữ thường (escape bằng !)
                cond = " OR ".join(f"{c} LIKE ? ESCAPE '!'" for c in ("qs.content", "qs.solution", "qs.options", "qs.answer", "qs.code"))
                sql += f" AND ({cond})"
                pat = "%" + kw.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
                args += [pat] * 5
            sql += " ORDER BY t.name, ch.code, qs.bloom, qs.id"
            if "page" in qs:  # bảng ngân hàng: trả từng trang và tổng số câu khớp
                per = min(max(int(arg("per") or 50), 1), 50)  # tối đa 50 câu mỗi trang
                page_no = max(int(arg("page") or 0), 0)
                total = db.q(f"SELECT COUNT(*) AS n FROM ({sql})", args, fetch=True)[0]["n"]
                rows = db.q(sql + " LIMIT ? OFFSET ?", args + [per, page_no * per], fetch=True)
                return self._json(200, {"items": [row_to_api(r) for r in rows], "total": total})
            return self._json(200, [row_to_api(r) for r in db.q(sql, args, fetch=True)])
        one = re.fullmatch(r"/api/questions/(\d+)", p)
        if one:  # một câu, để mở form Sửa không phải tải cả ngân hàng
            rows = db.q(QUESTION_SQL + " WHERE qs.id=?", (int(one.group(1)),), fetch=True)
            if not rows:
                return self._json(404, {"error": "Câu này không còn trong ngân hàng"})
            return self._json(200, row_to_api(rows[0]))
        if p == "/api/tts/status":  # textts có đang chạy không, engine nào dùng được
            try:
                h = textts_call("/api/v1/health", timeout=4)
                return self._json(200, {"ok": True, "url": TEXTTS_URL, "voicevox": h.get("voicevox_connected", False),
                                        "aivis": h.get("aivis_connected", False)})
            except ValueError as e:
                return self._json(200, {"ok": False, "url": TEXTTS_URL, "error": str(e)})
        if p == "/api/tasks":  # danh mục dạng bài kèm số câu (mọi trạng thái) và số câu đã duyệt
            ch_ids = [int(x) for x in arg("chapter_ids").split(",") if x.strip().isdigit()]
            tb_id = int(arg("textbook_id") or 0)
            qt = arg("qtype").upper()
            conds, args = [], []
            if ch_ids:
                conds.append(f"chapter_id IN ({','.join('?' * len(ch_ids))})")
                args += ch_ids
            elif tb_id:
                conds.append("chapter_id IN (SELECT id FROM chapters WHERE textbook_id=?)")
                args.append(tb_id)
            if qt:
                conds.append("qtype=?")
                args.append(qt)
            if ch_ids or tb_id or qt:
                conds.append("passage_id IS NULL")
            where = ("WHERE " + " AND ".join(conds)) if conds else ""
            counts = {r["task"]: (r["n"], r["ok"]) for r in db.q(
                f"SELECT task, COUNT(*) AS n, SUM(status='da_duyet') AS ok FROM questions {where} GROUP BY task",
                args, fetch=True)}
            items = [dict(t, count=counts.get(t["code"], (0, 0))[0], approved=counts.get(t["code"], (0, 0))[1] or 0)
                     for t in task_catalog()]
            return self._json(200, {"skills": SKILLS, "tasks": items, "unclassified": counts.get("", (0, 0))[0]})
        if p == "/api/tags":  # thẻ đang dùng và số câu của từng thẻ
            count = {}
            for r in db.q("SELECT tags FROM questions WHERE tags <> ''", fetch=True):
                for t in validation.tags_list(r["tags"]):
                    count[t] = count.get(t, 0) + 1
            return self._json(200, [{"tag": t, "count": n} for t, n in sorted(count.items(), key=lambda x: x[0].lower())])
        if p == "/api/trash":
            return self._json(200, list_trash())
        if p == "/api/tree":
            return self._json(200, get_tree())
        mc_ctx = re.fullmatch(r"/api/chapters/(\d+)/context", p)
        if mc_ctx:
            lim = int(arg("limit") or 5)
            return self._json(200, get_chapter_context(int(mc_ctx.group(1)), lim))
        if p == "/api/similar":  # cặp câu gần giống (>= 90%), để rà soát
            return self._json(200, validation.similar_pairs())
        if p == "/api/duplicates":  # các nhóm câu có nội dung giống nhau (để rà soát)
            groups = []
            for v in validation.dup_index().values():
                if len(v) < 2:
                    continue
                items = db.q(QUESTION_SQL + " WHERE qs.id IN (%s) ORDER BY qs.id" % ",".join("?" * len(v)),
                          [h[0] for h in v], fetch=True)
                groups.append({"content": items[0]["content"][:120],
                               "items": [{"id": r["id"], "code": r["code"], "chapter": r["chapter_label"],
                                          "used_count": r["used_count"]} for r in items]})
            return self._json(200, groups)
        if p == "/api/passages":
            return self._json(200, list_passages())
        if p == "/api/difficulty":
            return self._json(200, difficulty())
        if p == "/api/stats":
            return self._json(200, stats())
        if p == "/api/backup":
            body = json.dumps(backup_payload(), ensure_ascii=False, indent=1).encode()
            return self._send(200, body, "application/json; charset=utf-8",
                              {"Content-Disposition": 'attachment; filename="qbank_backup.json"'})
        if p == "/api/export-questions":  # xuất câu hỏi của giáo trình (tùy chọn chương) ra CSV để sửa
            tid = int(arg("textbook_id") or 0)
            if not tid:
                raise ValueError("Chọn giáo trình trước khi xuất")
            body = export_questions_csv(tid, int(arg("chapter_id") or 0) or None)
            return self._send(200, body, "text/csv; charset=utf-8",
                              {"Content-Disposition": f'attachment; filename="cau_hoi_gt{tid}.csv"'})
        if p == "/api/import-template" and arg("format") == "csv":
            return self._send(200, make_import_template_csv(), "text/csv; charset=utf-8",
                              {"Content-Disposition": 'attachment; filename="mau_nhap_cau_hoi.csv"'})
        if p == "/api/import-template":
            return self._send(200, make_import_template(),
                              "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                              {"Content-Disposition": 'attachment; filename="mau_nhap_cau_hoi.docx"'})
        if p == "/api/templates":
            names = sorted(f for f in os.listdir(runtime.TPL_DIR) if f.lower().endswith(".docx"))
            return self._json(200, names)
        if p == "/cham-bai":  # trang quét phiếu trả lời và chấm tự động
            with open(os.path.join(runtime.STATIC, "cham-bai.html"), "rb") as f:
                return self._send(200, f.read(), "text/html; charset=utf-8")
        if p == "/api/omr/exports":  # các lần xuất đề, kèm số câu chấm máy được (0 = bản xuất cũ, chưa có đáp án chấm máy)
            out = []
            for r in db.q("SELECT id, created_at, name, codes, config FROM exam_exports ORDER BY id DESC LIMIT 200", fetch=True):
                keys = json.loads(r["config"] or "{}").get("omr_keys") or {}
                out.append({"id": r["id"], "created_at": r["created_at"], "name": r["name"], "codes": r["codes"],
                            "gradable": max((len(v) for v in keys.values()), default=0)})
            return self._json(200, out)
        if p == "/api/omr/export":  # đáp án và bố cục phiếu của một lần xuất
            exp = omr_export(int(arg("id") or 0))
            exp["spec"]["sbd"] = int(arg("sbd") or 6)
            return self._json(200, dict(exp, layout=omr.layout(exp["spec"])))
        if p == "/api/omr/layout":  # bố cục phiếu theo tham số (phiếu trắng, đáp án nhập tay)
            return self._json(200, omr.layout(omr_spec_args(arg)))
        if p == "/api/omr/sheet":  # trang in phiếu trả lời / tờ đáp án đục lỗ
            return self._send(200, omr_sheet_html(arg).encode("utf-8"), "text/html; charset=utf-8")
        if p == "/api/exports":  # lịch sử các lần xuất (không kèm nội dung file)
            return self._json(200, db.q("""SELECT id, created_at, name, codes, length(data) AS size
                                        FROM exam_exports ORDER BY id DESC LIMIT 200""", fetch=True))
        fm = re.fullmatch(r"/api/exports/(\d+)/file", p)
        if fm:
            rows = db.q("SELECT codes, data, config, created_at FROM exam_exports WHERE id=?", (int(fm.group(1)),), fetch=True)
            if not rows:
                return self._json(404, {"error": "không tìm thấy bản xuất"})
            row = rows[0]
            meta = (json.loads(row["config"] or "{}").get("meta") or {})
            codes = [c.strip() for c in (row["codes"] or "").split(",") if c.strip()]
            fname = export_filename(meta.get("ma_hp"), codes, row["created_at"])
            return self._send(200, row["data"], "application/zip",
                              {"Content-Disposition": attachment_header(fname)})
        if p == "/api/configs":  # cấu trúc đề đã lưu
            rows = db.q("SELECT id, name, config, updated_at FROM exam_configs ORDER BY name", fetch=True)
            for r in rows:
                r["config"] = json.loads(r["config"] or "{}")
            return self._json(200, rows)
        self._json(404, {"error": "không tìm thấy"})

    # --- POST
    def _post(self):
        u = urlparse(self.path)
        p = u.path
        if p == "/api/update/install":
            version = install_update()
            self._json(200, {"ok": True, "version": version})
            threading.Timer(1.0, lambda: os._exit(0)).start()  # tắt bản cũ để bản mới nhận cổng
            return
        if p == "/api/test/checkin":
            return self._json(200, qr_student_checkin(self._json_body()))
        if p == "/api/test/answer":
            return self._json(200, qr_student_answer(self._json_body()))
        if p == "/api/test/violation":
            return self._json(200, qr_student_violation(self._json_body()))
        if p == "/api/test/submit":
            return self._json(200, qr_student_submit(self._json_body()))
        if p == "/api/qr-sessions":
            return self._json(201, qr_create_session(self._json_body()))
        if p == "/api/qr-tunnel/start":
            b = self._json_body()
            return self._json(200, qr_tunnel_start(b.get("session_id")))
        if p == "/api/qr-tunnel/stop":
            b = self._json_body()
            return self._json(200, qr_tunnel_stop(b.get("session_id")))
        qr_rost = re.fullmatch(r"/api/qr-sessions/(\d+)/roster", p)
        if qr_rost:
            return self._json(200, qr_import_roster(int(qr_rost.group(1)), self._json_body()))
        qr_upd = re.fullmatch(r"/api/qr-sessions/(\d+)/update", p)
        if qr_upd:
            return self._json(200, qr_update_session(int(qr_upd.group(1)), self._json_body()))
        qr_act = re.fullmatch(r"/api/qr-sessions/(\d+)/attempt-action", p)
        if qr_act:
            return self._json(200, qr_attempt_action(int(qr_act.group(1)), self._json_body()))
        qr_fsub = re.fullmatch(r"/api/qr-sessions/(\d+)/force-submit-all", p)
        if qr_fsub:
            return self._json(200, qr_force_submit_all(int(qr_fsub.group(1))))
        qr_stat = re.fullmatch(r"/api/qr-sessions/(\d+)/record-stats", p)
        if qr_stat:
            return self._json(200, qr_record_session_stats(int(qr_stat.group(1))))
        if p == "/api/questions":
            body = self._json_body()
            payload = validation.clean_question(body)
            check_passage(payload["chapter_id"], payload.get("passage"), bool(body.get("confirm_passage")))
            same, other, _ = validation.check_duplicate(validation.dup_index(), payload)
            if same:  # đã có câu y hệt trong cùng chương: không lưu, báo người dùng
                raise ValueError(f"Câu này đã có trong cùng chương ({code_of(same[0][0])}). Hãy sửa nội dung nếu muốn lưu thêm.")
            new_id = insert_q(payload)
            save_passage_media(new_id, body)
            warnings = [f"Trùng nội dung với câu {code_of(h[0])} ở chương khác" for h in other[:3]]
            srow = db.q("SELECT scope FROM chapters WHERE id=?", (payload["chapter_id"],), fetch=True)
            ch_scope = validation._parse_scope(srow[0].get("scope")) if srow else None
            cum_scope = validation._cumulative_scope(payload["chapter_id"]) if srow else None
            lint = validation.validate_question_rules(payload, ch_scope, cum_scope)
            warnings.extend(lint["violations"] + lint["warnings"])
            return self._json(201, {"ok": True, "id": new_id, "code": code_of(new_id), "warnings": warnings})
        if p == "/api/chapters/import":  # nhập hàng loạt chương từ CSV/xlsx (cột Mã, Tên chương)
            textbook_id = int(parse_qs(u.query).get("textbook_id", [""])[0] or 0)
            if not textbook_id:
                raise ValueError("Chọn giáo trình trước khi nhập chương")
            dry = parse_qs(u.query).get("dry_run", ["0"])[0] == "1"
            return self._json(200, import_chapters(read_table_text(self._raw()), textbook_id, dry))
        if p == "/api/chapters/import-scope":  # nhập hàng loạt phạm vi (scope) cho các chương theo mã bài
            b = self._json_body()
            tid = int(b.get("textbook_id") or 0)
            items = b.get("items") or []
            dry = bool(b.get("dry_run", True))
            if not tid or not isinstance(items, list) or not items:
                raise ValueError("Thiếu textbook_id hoặc danh sách items")
            chs = {r["code"].strip(): r["id"] for r in db.q("SELECT id, code FROM chapters WHERE textbook_id=?", (tid,), fetch=True)}
            updated, missing = [], []
            for it in items:
                code = str(it.get("code") or "").strip()
                if code not in chs:
                    missing.append(code)
                    continue
                scope_json = validation._clean_scope(it)
                if not dry:
                    db.q("UPDATE chapters SET scope=? WHERE id=?", (scope_json, chs[code]))
                updated.append(code)
            return self._json(200, {"dry_run": dry, "updated": updated, "missing": missing})
        mc = re.fullmatch(r"/api/chapters/(\d+)/clear", p)
        if mc:  # xóa toàn bộ câu trong chương, giữ tên chương; sao lưu trước
            return self._json(200, clear_chapter_questions(int(mc.group(1)), bool(self._json_body().get("confirm"))))
        if p == "/api/check-candidates":  # kiểm trùng hàng loạt trước khi tạo câu (không ghi gì)
            items = self._json_body().get("items")
            if not isinstance(items, list) or not items:
                raise ValueError("Thiếu danh sách items")
            if len(items) > 100:
                raise ValueError("Tối đa 100 câu mỗi lần kiểm")
            return self._json(200, {"results": validation.check_candidates(items)})
        if p == "/api/import-text":  # CSV hoặc dữ liệu dán từ Excel
            textbook_id = int(parse_qs(u.query).get("textbook_id", [""])[0] or 0)
            if not textbook_id:
                raise ValueError("Chọn giáo trình trước khi nhập")
            dry = parse_qs(u.query).get("dry_run", ["0"])[0] == "1"
            rows = read_table_text(self._raw())
            rows = [r for r in rows if any(str(c).strip() for c in r)]
            if not rows:
                raise ValueError("Không có dữ liệu để nhập")
            return self._json(200, parse_rows([rows], textbook_id, dry_run=dry, docx=False))
        if p == "/api/tts":  # tạo file nghe bằng textts từ kịch bản; trả về file đính kèm như /api/media
            b = self._json_body()
            return self._json(201, textts_audio(b.get("script", ""), b.get("engine") or "aivis", b.get("level")))
        if p == "/api/media":  # tải file đính kèm lên; trả về tên file để gắn vào câu
            raw = self._raw()
            name = parse_qs(u.query).get("name", ["file"])[0]
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            if ext not in MEDIA_EXT:
                raise ValueError("Chỉ nhận ảnh (png, jpg, gif, webp) hoặc âm thanh (mp3, wav, ogg, m4a)")
            if len(raw) > MEDIA_MAX[MEDIA_EXT[ext]]:
                raise ValueError("File quá lớn (ảnh tối đa 5 MB, âm thanh tối đa 15 MB)")
            if not raw:
                raise ValueError("File rỗng")
            os.makedirs(runtime.MEDIA_DIR, exist_ok=True)
            fname = f"{os.urandom(16).hex()}.{ext}"
            with open(os.path.join(runtime.MEDIA_DIR, fname), "wb") as f:
                f.write(raw)
            return self._json(201, {"file": fname, "kind": MEDIA_EXT[ext], "name": os.path.basename(name)[:120]})
        if p == "/api/export/moodle":  # xuất câu hỏi ra Moodle XML: câu đã chọn, hoặc mọi câu đã duyệt
            ids = self._json_body().get("ids") or None
            xml = moodle_xml(ids).encode("utf-8")
            return self._send(200, xml, "application/xml; charset=utf-8",
                              {"Content-Disposition": 'attachment; filename="qbank_moodle.xml"'})
        if p == "/api/questions/status":  # đổi trạng thái hàng loạt: Nháp, Đã duyệt, Ngưng dùng
            b = self._json_body()
            status = str(b.get("status", ""))
            if status not in STATUSES:
                raise ValueError("Trạng thái không hợp lệ")
            ids = sorted({int(i) for i in b.get("ids", [])})
            if not ids:
                raise ValueError("Chưa chọn câu nào")
            with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
                cur = conn.execute(f"UPDATE questions SET status=? WHERE id IN ({','.join('?' * len(ids))})", [status] + ids)
                conn.commit()
                return self._json(200, {"updated": cur.rowcount})
        if p == "/api/audit/mechanical":  # chạy audit cơ học (không dùng AI) để lọc câu lỗi
            return self._json(200, mechanical_audit(self._json_body()))
        if p == "/api/item-analysis":  # phân tích câu hỏi từ bảng điểm (file .csv, .xlsx hoặc dữ liệu dán)
            raw = self._raw()
            res = item_analysis([read_table_text(raw)])
            if parse_qs(u.query).get("record", ["0"])[0] == "1":  # ghi tỷ lệ đúng vào kết quả của mã đề
                code = parse_qs(u.query).get("exam_code", [""])[0]
                res["recorded"] = record_results(code, [(it["code"], it["pct"]) for it in res["items"]])
            return self._json(200, res)
        if p == "/api/exam/print":  # bản in xem trước (không ghi lịch sử, không ghi lịch sử dùng)
            return self._send(200, print_html(self._json_body()).encode("utf-8"), "text/html; charset=utf-8")
        if p == "/api/import":
            textbook_id = int(parse_qs(u.query).get("textbook_id", [""])[0] or 0)
            if not textbook_id:
                raise ValueError("Chọn giáo trình trước khi nhập")
            dry = parse_qs(u.query).get("dry_run", ["0"])[0] == "1"
            return self._json(200, parse_import(self._raw(), textbook_id, dry_run=dry))
        if p == "/api/restore":
            data = json.loads(self._raw() or b"{}")
            items = data.get("questions") if isinstance(data, dict) else data
            if not isinstance(items, list):
                raise ValueError("File sao lưu không đúng định dạng")
            added, errors = 0, []
            index = validation.dup_index()
            allow_dup = bool(data.get("allow_dup")) if isinstance(data, dict) else False
            for c in (data.get("configs") or []) if isinstance(data, dict) else []:  # cấu trúc đề đã lưu
                if str(c.get("name", "")).strip() and isinstance(c.get("config"), dict):
                    db.q("""INSERT INTO exam_configs(name, config, updated_at) VALUES(?, ?, ?)
                         ON CONFLICT(name) DO UPDATE SET config=excluded.config, updated_at=excluded.updated_at""",
                      (str(c["name"]).strip(), json.dumps(c["config"], ensure_ascii=False), str(c.get("updated_at", ""))))
            for n, item in enumerate(items, 1):
                try:
                    restore_item(item, index, allow_dup=allow_dup)
                    added += 1
                except Exception as e:
                    errors.append(f"Câu thứ {n}: {e}")
            return self._json(200, {"added": added, "errors": errors})
        if p == "/api/results":  # nhập tỷ lệ đúng của câu sau kỳ thi
            b = self._json_body()
            rows = [(line.get("code", ""), line.get("pct", "")) for line in b.get("rows", [])]
            return self._json(200, record_results(b.get("exam_code", ""), rows))
        if p == "/api/omr/grade":  # chấm các phiếu đã đọc theo đáp án của lần xuất hoặc đáp án nhập tay
            return self._json(200, omr_grade(self._json_body()))
        if p == "/api/omr/results":  # lưu tỷ lệ đúng từng câu từ các phiếu đã chấm (độ khó thực tế)
            return self._json(200, omr_save_results(self._json_body()))
        if p == "/api/tasks":  # thêm dạng bài riêng
            return self._json(201, {"ok": True, "code": add_task_type(self._json_body())})
        if p == "/api/tasks/classify":  # tự nhận dạng bài cho câu chưa phân loại (all=true: đoán lại mọi câu)
            return self._json(200, {"updated": classify_all(only_empty=not self._json_body().get("all"))})
        if p == "/api/questions/bulk":  # đổi chương/mức Bloom/dạng bài cho nhiều câu
            b = self._json_body()
            return self._json(200, bulk_update(b.get("ids", []), b.get("chapter_id") or None, b.get("bloom") or None,
                                               b.get("task") or None))
        if p == "/api/questions/bulk-delete":  # xóa nhiều câu đã chọn (trả về bản sao lưu để hoàn tác)
            return self._json(200, trash_questions(self._json_body().get("ids", [])))
        if p == "/api/trash/restore":
            return self._json(200, restore_from_trash(self._json_body().get("ids", [])))
        if p == "/api/trash/empty":
            db.q("DELETE FROM trash")
            return self._json(200, {"ok": True})
        if p == "/api/duplicates/merge":  # giữ một câu, xóa các câu trùng đã chọn (lịch sử chuyển sang câu giữ)
            b = self._json_body()
            keep = int(b.get("keep", 0))
            removes = [int(x) for x in b.get("remove", []) if int(x) != keep]
            return self._json(200, merge_questions(keep, removes))
        if p == "/api/duplicates/auto":  # tự gộp các câu trùng trong cùng chương, giữ câu có id nhỏ nhất
            return self._json(200, auto_merge_same_chapter())
        if p == "/api/export":
            return self._export(self._json_body())
        if p == "/api/exam/preview":  # chọn câu để xem trước (chưa ghi lịch sử)
            sections = self._json_body().get("sections") or []
            return self._json(200, {"sections": preview_exam(sections)})
        if p == "/api/usage/reset":  # reset tình trạng ra đề: câu, chương, hoặc toàn bộ (cần gõ RESET)
            return self._json(200, reset_usage(self._json_body()))
        if p == "/api/exam/swap":  # đổi một câu trong bản xem trước
            b = self._json_body()
            usage = usage_map()
            exclude = {int(i) for i in b.get("exclude", [])}
            return self._json(200, find_replacement(b, exclude, usage))
        if p == "/api/configs":  # lưu hoặc ghi đè cấu trúc đề theo tên
            b = self._json_body()
            name = str(b.get("name", "")).strip()
            if not name:
                raise ValueError("Thiếu tên cấu trúc đề")
            config = b.get("config")
            if not isinstance(config, dict) or not config.get("sections"):
                raise ValueError("Cấu trúc đề không hợp lệ")
            now = datetime.now().isoformat(timespec="seconds")
            db.q("""INSERT INTO exam_configs(name, config, updated_at) VALUES(?, ?, ?)
                 ON CONFLICT(name) DO UPDATE SET config=excluded.config, updated_at=excluded.updated_at""",
              (name, json.dumps(config, ensure_ascii=False), now))
            return self._json(201, {"ok": True})
        if p == "/api/courses":
            body = self._json_body()
            name = str(body.get("name", "")).strip()
            if not name:
                raise ValueError("Thiếu tên học phần")
            db.q("INSERT INTO courses(name, code) VALUES(?, ?)", (name, str(body.get("code", "")).strip()))
            return self._json(201, {"ok": True})
        if p == "/api/textbooks":  # giáo trình đã có cùng tên thì gắn vào học phần này (dùng chung), không tạo bản mới
            b = self._json_body()
            name = str(b.get("name", "")).strip()
            if not name or not b.get("course_id"):
                raise ValueError("Thiếu học phần hoặc tên giáo trình")
            code = str(b.get("code", "")).strip()
            db.q("INSERT OR IGNORE INTO textbooks(name, code) VALUES(?, ?)", (name, code))
            if code:
                db.q("UPDATE textbooks SET code=? WHERE name=? AND code=''", (code, name))
            tid = db.q("SELECT id FROM textbooks WHERE name=?", (name,), True)[0]["id"]
            db.q("INSERT OR IGNORE INTO course_textbooks(course_id, textbook_id) VALUES(?, ?)", (int(b["course_id"]), tid))
            return self._json(201, {"ok": True, "id": tid})
        if p == "/api/course_textbooks":  # gắn giáo trình có sẵn vào thêm một học phần
            b = self._json_body()
            if not b.get("course_id") or not b.get("textbook_id"):
                raise ValueError("Thiếu học phần hoặc giáo trình")
            db.q("INSERT OR IGNORE INTO course_textbooks(course_id, textbook_id) VALUES(?, ?)",
              (int(b["course_id"]), int(b["textbook_id"])))
            return self._json(201, {"ok": True})
        if p == "/api/chapters":
            b = self._json_body()
            code = str(b.get("code", "")).strip()
            if not code or not b.get("textbook_id"):
                raise ValueError("Thiếu giáo trình hoặc mã chương")
            db.q("INSERT INTO chapters(textbook_id, code, title) VALUES(?, ?, ?)",
              (int(b["textbook_id"]), code, str(b.get("title", "")).strip()))
            return self._json(201, {"ok": True})
        self._json(404, {"error": "không tìm thấy"})

    # --- PUT
    def _put(self):
        path = urlparse(self.path).path
        sc = re.fullmatch(r"/api/chapters/(\d+)/scope", path)
        if sc:
            rid = int(sc.group(1))
            if not db.q("SELECT 1 FROM chapters WHERE id=?", (rid,), fetch=True):
                return self._json(404, {"error": "Chương không tồn tại"})
            b = self._json_body()
            scope_json = validation._clean_scope(b.get("scope") if "scope" in b else b)
            db.q("UPDATE chapters SET scope=? WHERE id=?", (scope_json, rid))
            return self._json(200, {"ok": True, "scope": json.loads(scope_json)})
        rn = re.fullmatch(r"/api/(courses|textbooks|chapters)/(\d+)", path)
        if rn:  # sửa tên/mã học phần, giáo trình, chương
            b = self._json_body()
            kind, rid = rn.group(1), int(rn.group(2))
            if kind == "courses":
                name = str(b.get("name", "")).strip()
                if not name:
                    raise ValueError("Thiếu tên học phần")
                db.q("UPDATE courses SET name=?, code=? WHERE id=?", (name, str(b.get("code", "")).strip(), rid))
            elif kind == "textbooks":
                name = str(b.get("name", "")).strip()
                if not name:
                    raise ValueError("Thiếu tên giáo trình")
                try:
                    db.q("UPDATE textbooks SET name=?, code=? WHERE id=?", (name, str(b.get("code", "")).strip(), rid))
                except sqlite3.IntegrityError:
                    raise ValueError("Đã có giáo trình cùng tên")
            else:
                code = str(b.get("code", "")).strip()
                if not code:
                    raise ValueError("Thiếu mã chương")
                db.q("UPDATE chapters SET code=?, title=? WHERE id=?", (code, str(b.get("title", "")).strip(), rid))
            return self._json(200, {"ok": True})
        pm = re.fullmatch(r"/api/passages/(\d+)", path)
        if pm:
            b = self._json_body()
            if "content" in b:
                update_passage(int(pm.group(1)), b.get("content", ""))
            if isinstance(b.get("media"), list):
                if not db.q("SELECT 1 FROM passages WHERE id=?", (int(pm.group(1)),), True):
                    raise ValueError("Đoạn văn không tồn tại")
                set_passage_media(int(pm.group(1)), b["media"])
            return self._json(200, {"ok": True})
        cm = re.fullmatch(r"/api/courses/(\d+)/exam-meta", urlparse(self.path).path)
        if cm:  # thông tin đề thi gắn với học phần, tự điền khi xuất đề
            body = self._json_body()
            meta = {k: str(body.get(k, "")).strip() for k in EXAM_META_KEYS}
            db.q("UPDATE courses SET exam_meta=? WHERE id=?",
              (json.dumps(meta, ensure_ascii=False), int(cm.group(1))))
            return self._json(200, {"ok": True})
        m = re.fullmatch(r"/api/questions/(\d+)", urlparse(self.path).path)
        if not m:
            return self._json(404, {"error": "không tìm thấy"})
        body = self._json_body()
        payload = validation.clean_question(body)
        check_passage(payload["chapter_id"], payload["passage"], bool(body.get("confirm_passage")))
        payload["id"] = int(m.group(1))
        same, _, _ = validation.check_duplicate(validation.dup_index(), payload)
        same = [h for h in same if h[0] != payload["id"]]  # không tính chính câu đang sửa
        if same:
            raise ValueError(f"Câu này đã có trong cùng chương ({code_of(same[0][0])}). Hãy sửa nội dung nếu muốn lưu thêm.")
        payload["passage_id"] = resolve_passage(payload["chapter_id"], payload["passage"])
        with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            cur = conn.execute("""UPDATE questions SET chapter_id=:chapter_id, bloom=:bloom, qtype=:qtype, content=:content,
                 options=:options, answer=:answer, solution=:solution, transcript=:transcript, translation=:translation, passage=:passage, passage_id=:passage_id, rubric=:rubric,
                 points=:points, clo=:clo, tags=:tags, media=:media, status=:status, word_limit=:word_limit, task=:task WHERE id=:id""", payload)
            conn.commit()
            updated = cur.rowcount
        if not updated:
            raise ValueError("Câu này không còn trong ngân hàng, hãy tải lại trang")
        save_passage_media(payload["id"], body)
        self._json(200, {"ok": True, "code": code_of(payload["id"])})

    # --- DELETE: chỉ xóa khi không còn dữ liệu bên trong (khóa ngoài RESTRICT)
    def _delete(self):
        path = urlparse(self.path).path
        psg = re.fullmatch(r"/api/passages/(\d+)", path)
        if psg:
            delete_passage(int(psg.group(1)))
            return self._json(200, {"ok": True})
        cfg = re.fullmatch(r"/api/configs/(\d+)", path)
        if cfg:
            db.q("DELETE FROM exam_configs WHERE id=?", (int(cfg.group(1)),))
            return self._json(200, {"ok": True})
        qrs = re.fullmatch(r"/api/qr-sessions/(\d+)", path)
        if qrs:
            return self._json(200, qr_delete_session(int(qrs.group(1))))
        ln = re.fullmatch(r"/api/course_textbooks/(\d+)/(\d+)", path)
        if ln:  # gỡ giáo trình khỏi học phần; giáo trình còn chương thì phải còn ít nhất một học phần
            cid, tid = int(ln.group(1)), int(ln.group(2))
            left = db.q("SELECT COUNT(*) AS n FROM course_textbooks WHERE textbook_id=? AND course_id<>?", (tid, cid), True)[0]["n"]
            has_chapters = db.q("SELECT COUNT(*) AS n FROM chapters WHERE textbook_id=?", (tid,), True)[0]["n"]
            if not left and has_chapters:
                raise ValueError("Giáo trình còn chương, phải còn ít nhất một học phần (hoặc xóa giáo trình trước)")
            db.q("DELETE FROM course_textbooks WHERE course_id=? AND textbook_id=?", (cid, tid))
            return self._json(200, {"ok": True})
        tk = re.fullmatch(r"/api/tasks/([a-z0-9-]+)", path)
        if tk:  # xóa dạng bài riêng (không còn câu nào dùng)
            delete_task_type(tk.group(1))
            return self._json(200, {"ok": True})
        tr = re.fullmatch(r"/api/trash/(\d+)", path)
        if tr:
            db.q("DELETE FROM trash WHERE id=?", (int(tr.group(1)),))
            return self._json(200, {"ok": True})
        ex = re.fullmatch(r"/api/exports/(\d+)", path)
        if ex:
            db.q("DELETE FROM exam_exports WHERE id=?", (int(ex.group(1)),))
            return self._json(200, {"ok": True})
        m = re.fullmatch(r"/api/(questions|courses|textbooks|chapters)/(\d+)", path)
        if not m:
            return self._json(404, {"error": "không tìm thấy"})
        if m.group(1) == "chapters":  # đoạn văn không còn câu nào trong chương thì xóa theo
            db.q("DELETE FROM passages WHERE chapter_id=? AND id NOT IN (SELECT passage_id FROM questions WHERE passage_id IS NOT NULL)",
              (int(m.group(2)),))
        table = {"questions": "questions", "courses": "courses",
                 "textbooks": "textbooks", "chapters": "chapters"}[m.group(1)]
        if table == "questions":  # câu hỏi vào thùng rác thay vì xóa hẳn
            self._json(200, trash_questions([int(m.group(2))]))
            return
        if table == "textbooks":  # gỡ mọi liên kết học phần trước; giáo trình còn chương thì không xóa
            if db.q("SELECT COUNT(*) AS n FROM chapters WHERE textbook_id=?", (int(m.group(2)),), True)[0]["n"]:
                raise ValueError("Còn dữ liệu bên trong (câu hỏi, giáo trình hoặc chương), không thể xóa")
            db.q("DELETE FROM course_textbooks WHERE textbook_id=?", (int(m.group(2)),))
        try:
            db.q(f"DELETE FROM {table} WHERE id=?", (int(m.group(2)),))
        except sqlite3.IntegrityError:
            raise ValueError("Còn dữ liệu bên trong (câu hỏi, giáo trình hoặc chương), không thể xóa")
        self._json(200, {"ok": True})

    # --- xuất đề
    def _export(self, body):
        tpl = os.path.basename(body.get("template", ""))
        tpl_path = os.path.join(runtime.TPL_DIR, tpl)
        if not tpl or not os.path.isfile(tpl_path):
            raise ValueError("Chưa chọn template hợp lệ")
        variants = max(1, int(body.get("variants", 1)))
        start = int(body.get("start", 1))
        prefix = re.sub(r"[^\w-]", "", str(body.get("prefix", "")))  # tiền tố chỉ gồm chữ, số, -, _
        answer_key = bool(body.get("answer_key", True))
        key_separate = bool(body.get("key_separate", False))
        sections = body.get("sections") or [{"title": "", "qtype": None,
                                             "shuffle": body.get("shuffle", True),
                                             "matrix": body.get("matrix", [])}]
        fg = str(body.get("furigana", "ruby"))
        furigana = ("paren" if fg.startswith("paren") else "ruby") + ("+auto" if fg.endswith("_auto") else "")
        listening = body.get("listening") if isinstance(body.get("listening"), dict) else None
        listening_made = 0
        if furigana.endswith("+auto") and _get_kakasi() is None:
            raise ValueError("Chưa cài pykakasi nên không tự thêm furigana được (pip install pykakasi)")
        key_name = os.path.basename(body.get("key_template") or "phieu_dap_an.docx")
        key_tpl_path = os.path.join(runtime.TPL_DIR, key_name)
        usage = usage_map()
        counts = usage_counts()
        # seed: cùng seed và cùng lịch sử dùng thì chọn lại đúng các câu cũ; mỗi lần xuất có seed riêng
        seed = int(body["seed"]) if str(body.get("seed", "")).strip() else random.SystemRandom().randrange(1, 10**9)
        clo_mode = bool(body.get("clo_mode"))
        rng = random.Random(seed)
        taken = set()
        picked = body.get("picked")  # câu đã xem trước và đổi tay, aligned theo sections
        parts = []  # (tiêu đề, danh sách câu gốc, có xáo, là phần nghe)
        for idx, s in enumerate(sections):
            if not section_has_content(s):
                continue  # phần không có số câu thì bỏ qua
            ids = picked[idx] if picked and idx < len(picked) else None
            if ids:
                if len(set(ids)) != len(ids):
                    raise ValueError("Bản xem trước có câu trùng; hãy xem trước lại")
                if not any(s.get("passages") or []):  # ma trận chương: số câu phải khớp
                    want = sum(int(c.get("n", 0)) for c in s.get("matrix", []))
                    if len(ids) != want:
                        raise ValueError("Bản xem trước không khớp số câu; hãy xem trước lại")
            base = build_section(s, usage, taken, ids or None, rng, counts)
            parts.append((str(s.get("title", "")).strip(), base, _section_shuffle(s),
                          bool(s.get("listening"))))
        if clo_mode:  # đáp án theo CĐR: mọi câu trong đề phải có CLO
            missing = [it["code"] for _, base, _, _ in parts for it in base if not it.get("clo")]
            if missing:
                raise ValueError("Đáp án theo CĐR: còn câu chưa gắn CLO: " + ", ".join(missing[:15]))
        if not parts:
            raise ValueError("Chưa có phần nào có số câu")
        if listening and not any(flag for *_, flag in parts):
            raise ValueError("Chưa đánh dấu phần nào là phần nghe (ô \"Phần nghe\" ở bước Số câu và đoạn)")
        reused = sum(1 for _, base, *_ in parts for it in base if it.get("last_used"))
        meta = body.get("meta", {})
        so_tc = str(meta.get("so_tc", "")).strip()
        st = str(meta.get("so_trang", "")).strip()
        if st and not st.isdigit():
            raise ValueError("Số trang phải là số nguyên")
        if so_tc and not re.fullmatch(r"\d+(\.\d)?", so_tc):
            raise ValueError("Số tín chỉ phải là số, ví dụ 4 hoặc 2.5")
        tg = str(meta.get("thoi_gian", "")).strip()
        if tg and not (tg.isdigit() and int(tg) > 0):
            raise ValueError("Thời gian làm bài phải là số phút dương")
        codes_all = [f"{prefix}{start + i:03d}" for i in range(variants)]
        exam_name = str(meta.get("ten_de", "")).strip() or default_exam_name(meta, codes_all)
        now = datetime.now().isoformat(timespec="seconds")
        used_at = datetime.now().isoformat(timespec="microseconds")  # mỗi lần xuất một mốc riêng để đếm đúng số lần dùng
        out = io.BytesIO()
        usage_rows = []
        codes = []
        omr_keys = {}  # đáp án chấm máy theo mã đề (câu TN, DS), để quét phiếu trả lời
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for i in range(variants):
                code = f"{prefix}{start + i:03d}"
                codes.append(code)
                exam = [(t, make_variant(b, sh, rng)) for t, b, sh, _ in parts]
                omr_keys[code] = omr.keys_from_flat(flatten(exam))
                # file nghe chỉ ghép các câu của phần được đánh dấu "Phần nghe", giữ nguyên số thứ tự trong đề
                lis_flags = [flag for *_, flag in parts]
                data = render_docx(tpl_path, body.get("meta", {}), exam, code,
                                   answer_key and not key_separate, furigana)
                z.writestr(f"De_{code}.docx", data)
                if listening:  # file đề nghe ghép sẵn theo thứ tự câu của mã đề này
                    track = listening_track(code, listening_only(exam, lis_flags), listening)
                    if track:
                        z.writestr(f"Am_thanh/De_{code}_nghe.mp3", track)
                        listening_made += 1
                for _, _, it in flatten(exam):  # âm thanh của câu trong đề được đưa vào thư mục Am_thanh
                    for m in (it.get("media") or []) + (it.get("passage_media") or []):
                        path = os.path.join(runtime.MEDIA_DIR, m["file"])
                        if m["kind"] == "audio" and os.path.isfile(path) and f"Am_thanh/{m['file']}" not in z.namelist():
                            z.write(path, f"Am_thanh/{m['file']}")
                if key_separate:
                    if os.path.isfile(key_tpl_path):
                        z.writestr(f"DapAn_{code}.docx", render_key_doc(key_tpl_path, body.get("meta", {}), code, exam, clo_mode))
                    else:
                        z.writestr(f"DapAn_{code}.docx", render_key(code, exam))
                if body.get("record_usage", True):
                    usage_rows += [(it["id"], code, exam_name, used_at) for _, _, it in flatten(exam)]
        record_usage(usage_rows)
        data = out.getvalue()
        if body.get("save_history", True):  # lưu bản xuất để tải lại hoặc in lại đáp án
            if db.q("SELECT COUNT(*) AS n FROM exam_exports", fetch=True)[0]["n"] > 100:
                db.q("DELETE FROM exam_exports")  # quá 100 bản: reset lịch sử về 0, coi như chưa xuất lần nào
            db.q("INSERT INTO exam_exports(created_at, name, codes, config, data) VALUES(?,?,?,?,?)",
              (now, exam_name, ", ".join(codes),
               json.dumps({"meta": body.get("meta", {}), "variants": variants, "start": start,
                           "prefix": prefix, "template": tpl, "seed": seed,
                           "picked_ids": [[it["id"] for it in base] for _, base, *_ in parts],
                           "omr_keys": omr_keys}, ensure_ascii=False), data))

        fname = export_filename(meta.get("ma_hp"), codes_all, now)
        self._send(200, data, "application/zip",
                   {"X-Reused": str(reused), "X-Variants": str(variants), "X-Seed": str(seed),
                    "X-Listening": str(listening_made) if listening else "",
                    "Content-Disposition": attachment_header(fname)})


# ---------------------------------------------------------------- chấm phiếu trắc nghiệm (OMR)
def omr_export(export_id):
    """Đáp án chấm máy của một lần xuất đề: {id, name, codes, keys: {mã đề: [câu]}, spec}."""
    rows = db.q("SELECT id, created_at, name, codes, config FROM exam_exports WHERE id=?", (int(export_id or 0),), fetch=True)
    if not rows:
        raise ValueError("Không tìm thấy lần xuất đề này")
    cfg = json.loads(rows[0]["config"] or "{}")
    keys = cfg.get("omr_keys")
    if not keys:
        raise ValueError("Lần xuất này chưa có đáp án chấm máy (xuất trước khi có chức năng chấm phiếu); hãy xuất lại đề "
                         "hoặc nhập đáp án tay")
    if not any(keys.values()):
        raise ValueError("Đề này không có câu trắc nghiệm hay đúng/sai nào để chấm máy")
    return {"id": rows[0]["id"], "name": rows[0]["name"], "created_at": rows[0]["created_at"],
            "codes": list(keys), "keys": keys, "spec": omr.spec_from_keys(keys), "meta": cfg.get("meta") or {}}


OMR_KEY_LINE = re.compile(r"\s*([\w-]+)\s*[:：\t ]\s*([A-Ha-h.\- ]+)\s*")


def omr_manual_keys(text):
    """Đáp án nhập tay, mỗi dòng một mã đề: "001: ABCDA..." (dấu - hoặc . = câu không chấm). Chỉ câu trắc nghiệm."""
    keys = {}
    for ln in str(text or "").splitlines():
        if not ln.strip():
            continue
        m = OMR_KEY_LINE.fullmatch(ln)
        if not m:
            raise ValueError(f"Dòng đáp án không đúng dạng 'mã đề: ABCD…': {ln.strip()[:40]}")
        ans = re.sub(r"\s+", "", m.group(2)).upper()
        keys[m.group(1)] = [{"n": i + 1, "qtype": "TN", "answer": a, "nopt": 4, "qcode": "", "points": None}
                            for i, a in enumerate(ans) if a in omr.LETTERS]
    if not keys:
        raise ValueError("Chưa nhập đáp án")
    opts = max([omr.LETTERS.index(i["answer"]) + 1 for k in keys.values() for i in k] + [4])
    for k in keys.values():
        for i in k:
            i["nopt"] = opts
    return keys


def omr_keys_of(body):
    if body.get("export_id"):
        return omr_export(body["export_id"])["keys"]
    return omr_manual_keys(body.get("manual_keys"))


def omr_match_code(keys, made):
    """Mã đề đọc trên phiếu (chỉ chữ số) -> mã đề trong đáp án; None nếu không khớp hoặc khớp nhiều mã."""
    made = "".join(ch for ch in str(made or "") if ch.isdigit())
    if not made:
        return None
    if made in keys:
        return made
    hits = [c for c in keys if omr.code_digits(c, len(made)) == made]
    return hits[0] if len(hits) == 1 else None


def omr_grade_sheet(key, answers):
    """Chấm một phiếu. answers: {số câu: 'A' | '' (bỏ trống) | '*' (tô nhiều ô) | 'DSDS' (đúng/sai, ? = không đọc được)}.
    TN đúng cả câu mới được điểm; DS tính theo tỷ lệ ý đúng. Điểm câu = điểm trong ngân hàng, không có thì 1."""
    answers = {str(k): str(v or "") for k, v in (answers or {}).items()}
    raw = top = 0.0
    detail = []
    for it in key:
        got = answers.get(str(it["n"]), "")
        pts = float(it["points"]) if it.get("points") is not None else 1.0
        if it["qtype"] == "TN":
            frac = 1.0 if got == it["answer"] else 0.0
        else:
            want = it["answer"][:it["nopt"]]
            frac = sum(1 for a, b in zip(want, got) if a == b) / max(len(want), 1)
        raw += pts * frac
        top += pts
        detail.append({"n": it["n"], "qtype": it["qtype"], "key": it["answer"], "got": got, "frac": round(frac, 4),
                       "qcode": it.get("qcode", "")})
    return {"raw": round(raw, 2), "max": round(top, 2), "score10": round(raw / top * 10, 2) if top else 0,
            "correct": sum(1 for d in detail if d["frac"] == 1), "total": len(detail), "detail": detail}


def omr_grade(body):
    keys = omr_keys_of(body)
    out = []
    for sh in body.get("sheets") or []:
        code = sh.get("code") if sh.get("code") in keys else omr_match_code(keys, sh.get("made"))
        if code not in keys:
            out.append({"code": None, "error": "Mã đề trên phiếu không khớp mã đề nào; hãy chọn mã đề cho phiếu này"})
            continue
        out.append(dict(omr_grade_sheet(keys[code], sh.get("answers")), code=code))
    return {"codes": list(keys), "results": out}


def omr_save_results(body):
    """Tỷ lệ làm đúng từng câu (theo mã câu trong ngân hàng) của các phiếu đã chấm -> lưu vào kết quả thi (độ khó thực tế)."""
    exp = omr_export(body.get("export_id"))
    stats = {}  # mã câu -> [số phiếu, tổng tỷ lệ đúng]
    for sh in body.get("sheets") or []:
        code = sh.get("code") if sh.get("code") in exp["keys"] else omr_match_code(exp["keys"], sh.get("made"))
        if code not in exp["keys"]:
            continue
        for d in omr_grade_sheet(exp["keys"][code], sh.get("answers"))["detail"]:
            if d["qcode"]:
                st = stats.setdefault(d["qcode"], [0, 0.0])
                st[0] += 1
                st[1] += d["frac"]
    if not stats:
        raise ValueError("Chưa có phiếu nào chấm được để lưu")
    exam_code = str(body.get("exam_code") or exp["name"] or f"Lần xuất {exp['id']}")[:80]
    res = record_results(exam_code, [(c, round(v[1] / v[0] * 100, 1)) for c, v in stats.items()])
    return dict(res, questions=len(stats), exam_code=exam_code)


def omr_spec_args(arg):
    return {"tn": arg("tn") or 0, "ds": int(arg("ds") or 0), "opts": arg("opts") or 4,
            "sbd": arg("sbd") or 6, "made": arg("made") or 3}


def omr_sheet_html(arg):
    """Trang in phiếu trả lời (trắng) hoặc tờ đáp án đục lỗ (key=mã đề hoặc key=all) của một lần xuất."""
    title, sub = arg("title"), arg("subtitle")
    if arg("export_id"):
        exp = omr_export(int(arg("export_id")))
        spec = dict(exp["spec"], sbd=int(arg("sbd") or 6))
        meta = exp["meta"]
        title = title or " · ".join(x for x in (meta.get("ten_hp"), exp["name"]) if x)
        sub = sub or " · ".join(x for x in (f"Mã HP {meta['ma_hp']}" if meta.get("ma_hp") else "",
                                           f"Thời gian {meta['thoi_gian']} phút" if meta.get("thoi_gian") else "") if x)
        want = arg("key")
        if want:
            codes = exp["codes"] if want == "all" else [want]
            pages = []
            for c in codes:
                if c not in exp["keys"]:
                    raise ValueError(f"Không có mã đề {c} trong lần xuất này")
                pages.append(omr.sheet_svg(spec, title, sub, key={i["n"]: i["answer"] for i in exp["keys"][c]}, code=c))
            return omr.sheet_page(pages, "Tờ đáp án đục lỗ")
    else:
        spec = omr_spec_args(arg)
    copies = min(max(int(arg("copies") or 1), 1), 50)
    return omr.sheet_page([omr.sheet_svg(spec, title, sub)] * copies)


def reset_usage(body):
    """Xóa lịch sử ra đề của câu, của các chương, hoặc toàn bộ. Không xóa câu hỏi hay file đề đã xuất.
    Trước khi xóa luôn ghi bản sao: qbank_<ngày>.json (cả CSDL) và truoc_reset_<thời điểm>.json (lịch sử bị xóa)."""
    scope = body.get("scope")
    if scope in ("questions", "chapters"):
        ids = [int(i) for i in body.get("ids", [])]
        if not ids:
            raise ValueError("Chưa chọn mục nào để reset")
        ph = ",".join("?" * len(ids))
        if scope == "questions":
            where, args = f"question_id IN ({ph})", ids
        else:
            where, args = f"question_id IN (SELECT id FROM questions WHERE chapter_id IN ({ph}))", ids
    elif scope == "all":
        if body.get("confirm") != "RESET":
            raise ValueError("Phải gõ RESET để xác nhận reset toàn bộ")
        where, args = "1=1", []
    else:
        raise ValueError("Phạm vi reset không hợp lệ")
    auto_backup()  # bản sao đầy đủ của hôm nay (đã gồm lịch sử dùng)
    rows = [{k: r[k] for k in r.keys()} for r in db.q(f"SELECT * FROM exam_usage WHERE {where}", args, fetch=True)]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    snap = os.path.join(BACKUP_DIR, f"truoc_reset_{stamp}.json")
    with open(snap, "w", encoding="utf-8") as f:
        json.dump({"scope": scope, "ids": body.get("ids", []), "usage": rows}, f, ensure_ascii=False, indent=1)
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        n = conn.execute(f"DELETE FROM exam_usage WHERE {where}", args).rowcount
        conn.commit()
    return {"deleted": n, "snapshot": os.path.basename(snap)}


def item_analysis(tables):
    """Phân tích câu hỏi từ bảng điểm: mỗi dòng một sinh viên, cột đầu là tên/mã sinh viên,
    các cột sau là mã câu (ví dụ N4-MN1-B01-001). Điểm từng câu là 0–1 (1 = đúng hoàn toàn, 0 = sai, hoặc tỷ lệ điểm).
    Trả về độ khó p (tỷ lệ đúng TB), chỉ số phân biệt D (nhóm 27% cao trừ nhóm 27% thấp),
    hệ số tương quan câu–tổng (không tính câu đó) và độ tin cậy KR-20."""
    rows = [r for r in (tables[0] if tables else []) if any(str(c).strip() for c in r)]
    if len(rows) < 2:
        raise ValueError("Bảng điểm cần dòng tiêu đề và ít nhất một sinh viên")
    head = [h.strip() for h in rows[0]]
    known = {r["code"]: r["id"] for r in db.q("SELECT id, code FROM questions WHERE code IS NOT NULL", fetch=True)}
    cols, unknown = [], []
    for idx, h in enumerate(head[1:], 1):
        if h in known:
            cols.append((idx, h))
        elif h:
            unknown.append(h)
    if not cols:
        raise ValueError("Không cột nào trùng mã câu trong ngân hàng (tiêu đề cột phải là mã câu, ví dụ N4-MN1-B01-001)")
    students, errors = [], []
    for n, r in enumerate(rows[1:], 2):
        vals = {}
        for idx, code in cols:
            raw = str(r[idx]).strip().replace(",", ".") if idx < len(r) else ""
            if raw == "":
                continue
            try:
                v = float(raw[:-1]) / 100 if raw.endswith("%") else float(raw)
            except ValueError:
                errors.append(f"Dòng {n}, cột {code}: '{raw}' không phải số")
                continue
            if not 0 <= v <= 1:
                errors.append(f"Dòng {n}, cột {code}: {raw} ngoài khoảng 0–1 (dùng 1 đúng, 0 sai, hoặc tỷ lệ điểm)")
                continue
            vals[code] = v
        if vals:
            students.append((str(r[0]).strip() if r else f"dòng {n}", vals))
    if len(students) < 2:
        raise ValueError("Cần ít nhất 2 sinh viên có điểm hợp lệ" + (f". Lỗi: {'; '.join(errors[:3])}" if errors else ""))
    totals = {name: sum(v.values()) for name, v in students}
    N = len(students)
    k_group = max(1, round(0.27 * N))
    items = []
    for _, code in cols:
        scored = [(totals[name], vals[code]) for name, vals in students if code in vals]
        if len(scored) < 2:
            continue
        scores = [x for _, x in scored]
        p = statistics.mean(scores)
        ordered = sorted(scored, key=lambda t: -t[0])
        g = max(1, round(0.27 * len(ordered)))
        D = statistics.mean(x for _, x in ordered[:g]) - statistics.mean(x for _, x in ordered[-g:])
        rest = [totals[name] - vals[code] for name, vals in students if code in vals]  # tổng không tính câu này
        r_pb = None
        try:
            r_pb = statistics.correlation(scores, rest)
        except (statistics.StatisticsError, ValueError):
            pass  # không đủ biến thiên (tất cả đúng hoặc tất cả sai)
        flag = ""
        if p <= 0.2:
            flag = "khó bất thường"
        elif p >= 0.95:
            flag = "dễ bất thường"
        if D < 0:
            flag = (flag + "; " if flag else "") + "phân biệt âm: kiểm tra đáp án"
        elif D < 0.2:
            flag = (flag + "; " if flag else "") + "phân biệt kém"
        items.append({"id": known[code], "code": code, "n": len(scored), "p": round(p, 3),
                      "pct": round(p * 100, 1), "D": round(D, 3),
                      "r": round(r_pb, 3) if r_pb is not None else None, "flag": flag})
    # KR-20 trên các câu đã phân tích, chỉ tính khi mọi sinh viên có đủ các câu đó
    kr20 = None
    codes = [it["code"] for it in items]
    full = [vals for _, vals in students if all(c in vals for c in codes)]
    if len(codes) > 1 and len(full) >= 2:
        pq = sum(statistics.mean(v[c] for v in full) * (1 - statistics.mean(v[c] for v in full)) for c in codes)
        tot = [sum(v[c] for c in codes) for v in full]
        var = statistics.pvariance(tot)
        if var > 0:
            kr20 = round(len(codes) / (len(codes) - 1) * (1 - pq / var), 3)
    return {"students": N, "groups": k_group, "items": items, "kr20": kr20,
            "unknown_columns": unknown, "errors": errors[:30]}


def blueprint(flat):
    """Bảng đặc tả: CLO × mức Bloom (số câu), kèm điểm từng dòng. flat: [(số thứ tự, phần, câu)]."""
    rows = {}
    for _, _, it in flat:
        key = it.get("clo") or "(chưa gắn CLO)"
        r = rows.setdefault(key, {"counts": {b: 0 for b in BLOOM}, "n": 0, "points": 0.0})
        r["counts"][it["bloom"]] += 1
        r["n"] += 1
        r["points"] += it.get("points") or 0
    return rows


def blueprint_html(flat):
    rows = blueprint(flat)
    if not rows:
        return ""
    head = "".join(f"<th>{b}. {v}</th>" for b, v in BLOOM.items())
    body = "".join(
        f"<tr><td>{hesc(k)}</td>" + "".join(f"<td>{r['counts'][b] or ''}</td>" for b in BLOOM)
        + f"<td><b>{r['n']}</b></td><td>{fmt_points(r['points']) if r['points'] else ''}</td></tr>"
        for k, r in sorted(rows.items()))
    total = sum(r["n"] for r in rows.values())
    tot_pts = sum(r["points"] for r in rows.values())
    return ("<h3>Bảng đặc tả đề</h3><table><thead><tr><th>CLO</th>" + head + "<th>Số câu</th><th>Điểm</th></tr></thead>"
            f"<tbody>{body}<tr><td><b>Tổng</b></td>" + "".join(
                f"<td><b>{sum(r['counts'][b] for r in rows.values())}</b></td>" for b in BLOOM)
            + f"<td><b>{total}</b></td><td><b>{fmt_points(tot_pts) if tot_pts else ''}</b></td></tr></tbody></table>")


RUBY_HTML = re.compile(r"\{([^{}|]+)\|([^{}]+)\}")


def rich_html(text):
    """Văn bản câu hỏi sang HTML: giữ các thẻ an toàn (u, b, i, s), furigana {chữ|cách đọc} thành <ruby>, xuống dòng thành <br>."""
    if not text:
        return ""
    out = []
    for kind, val, fmt in parse_rich_segments(text):
        if kind == "ruby":
            b, k = val
            s = f"<ruby>{hesc(b)}<rt>{hesc(k)}</rt></ruby>"
        else:
            s = hesc(val)
        if fmt.get("s"):
            s = f"<s>{s}</s>"
        if fmt.get("i"):
            s = f"<i>{s}</i>"
        if fmt.get("b"):
            s = f"<b>{s}</b>"
        if fmt.get("u"):
            s = f"<u>{s}</u>"
        out.append(s)
    return "".join(out).replace("\n", "<br>")


def opt_html(o, media):
    """Phương án cho bản in: ảnh khi là [hình: tên], còn lại là chữ."""
    f = option_image(o, media)
    if f:
        return f"<img src='/media/{f}' style='max-height:90px;max-width:100%'>"
    return rich_html(o)


def _print_media(media):
    out = []
    for m in media or []:
        if m["kind"] == "image":
            out.append(f"<div><img src='/media/{m['file']}' style='max-width:100%;max-height:260px'></div>")
        else:
            out.append(f"<div><audio controls preload='none' src='/media/{m['file']}'></audio> <small>{hesc(m['name'])}</small></div>")
    return out


def print_html(body):
    """Bản in xem trước của một mã đề, dựng từ cùng cách chọn câu như khi xuất (không ghi gì vào CSDL)."""
    sections = body.get("sections") or []
    picked = body.get("picked")
    usage = usage_map()
    taken = set()
    parts = []
    for idx, s in enumerate(sections):
        if not section_has_content(s):
            continue
        ids = picked[idx] if picked and idx < len(picked) else None
        base = build_section(s, usage, taken, ids or None)
        parts.append((str(s.get("title", "")).strip(), base, _section_shuffle(s)))
    if not parts:
        raise ValueError("Chưa có phần nào có số câu")
    rng = random.Random(1)  # cố định để xem lại cho cùng một bản
    exam = [(t, make_variant(b, sh, rng)) for t, b, sh in parts]
    flat = flatten(exam)
    meta = body.get("meta", {})
    code = f"{body.get('prefix', '')}{int(body.get('start', 1) or 1):03d}"
    sec_html = []
    last_title, last_passage, last_match = None, None, None
    for n, title, it in flat:
        if title and title != last_title:
            sec_html.append(f"<h2>{hesc(title)}</h2>")
            last_title = title
        pts = f" <i>({fmt_points(it['points'])} điểm)</i>" if it.get("points") is not None else ""
        if it.get("passage") and it["passage"] != last_passage:  # đoạn văn và file nghe của đoạn, in trước câu đầu
            sec_html.append(f"<div class='q' style='border:1px solid #999;padding:6px'>{rich_html(it['passage'])}"
                            + "".join(_print_media(it.get("passage_media"))) + "</div>")
        last_passage = it.get("passage") or None
        lines = [f"<div class='q'><b>Câu {n}.</b> {rich_html(it['content'])}{pts}"]
        lines += _print_media(it.get("media"))
        if is_match(it):  # danh sách tiêu đề in một lần trước nhóm câu (xem bản xuất đề)
            key = (it.get("passage_id"), tuple(it["options"]))
            if key != last_match:
                sec_html.append("<div class='q'><b>Danh sách tiêu đề:</b> " + " ".join(
                    f"{LETTERS[k]}. {rich_html(o)}" for k, o in enumerate(it["options"])) + "</div>")
                last_match = key
            lines.append("<div class='fill'>Đáp án (chữ cái tiêu đề): ……</div>")
        elif it["qtype"] == "TN":
            lines.append("<div class='opts'>" + "".join(
                f"<span>{LETTERS[k]}. {opt_html(o, it.get('media'))}</span>" for k, o in enumerate(it["options"])) + "</div>")
        elif it["qtype"] == "DS":
            lines.append("<div class='opts ds'>" + "".join(
                f"<span>{'abcdefgh'[k]}) {opt_html(o, it.get('media'))}</span>" for k, o in enumerate(it["options"])) + "</div>")
        elif it["qtype"] == "DT":
            limit = f" (không quá {it['word_limit']} từ)" if it.get("word_limit") else ""
            lines.append(f"<div class='fill'>Đáp án{limit}: ……………………………</div>")
        else:
            lines.append("<div class='essay'>&nbsp;</div>")
        sec_html.append("".join(lines) + "</div>")
    ans = " · ".join(f"{n}-{answer_text(it)}" for n, _, it in flat)
    rubric = "".join(f"<p>{hesc(line)}</p>" for line in rubric_lines(flat)[1:] if line)
    head = " · ".join(x for x in [hesc(str(meta.get("ten_hp", ""))), f"Mã HP {hesc(str(meta.get('ma_hp', '')))}",
                                  f"Thời gian {hesc(str(meta.get('thoi_gian', '')))} phút", f"Mã đề {code}"] if x and not x.endswith(" "))
    return f"""<!doctype html><html lang="vi"><head><meta charset="utf-8"><title>Bản in {code}</title>
<style>
 body {{ font: 15px/1.5 "Times New Roman", serif; max-width: 780px; margin: 24px auto; padding: 0 16px; color:#000; }}
 h2 {{ font-size: 16px; margin: 18px 0 6px; }} h3 {{ font-size: 15px; margin-top: 24px; }}
 .q {{ margin: 8px 0 10px; }} .opts {{ display: grid; grid-template-columns: 1fr 1fr; gap: 2px 24px; margin-left: 18px; }}
 .ds {{ display: block; }} .ds span {{ display: block; }} .fill {{ margin-left: 18px; }} .essay {{ height: 60px; border-bottom: 1px dotted #888; margin: 6px 18px; }}
 rt {{ font-size: 60%; }} table {{ border-collapse: collapse; font-size: 13px; }} td, th {{ border: 1px solid #999; padding: 3px 8px; text-align: center; }}
 .note {{ background:#fef9c3; padding:8px 10px; font-size:13px; border-radius:6px; }}
 @media print {{ .noprint {{ display: none; }} }}
</style></head><body>
<div class="noprint note">Bản xem trước này để rà soát nội dung. Bố cục thật theo mẫu Word khi xuất đề có thể khác đôi chút.
 <button onclick="window.print()">In</button></div>
<p><b>{head}</b></p>
{''.join(sec_html)}
<h3>Đáp án mã {code}</h3><p>{hesc(ans)}</p>{rubric}
{blueprint_html(flat)}
</body></html>"""


# ---------------------------------------------------------------- xuất Moodle XML
def _mx(text):
    """Escape cho nội dung HTML đặt trong thẻ <text> của Moodle."""
    return escape(text or "", {'"': "&quot;"})


def _mfile(m):
    """Thẻ <file> nhúng file đính kèm (base64) để Moodle lưu cùng câu hỏi."""
    path = os.path.join(runtime.MEDIA_DIR, m["file"])
    if not os.path.isfile(path):
        return ""
    b64 = base64.b64encode(open(path, "rb").read()).decode()
    return f'<file name="{_mx(m["file"])}" path="/" encoding="base64">{b64}</file>'


def _mmedia(media):
    """HTML và file đính kèm cho một câu: ảnh nhúng, âm thanh là liên kết đến file."""
    html, files = "", ""
    for m in media or []:
        if m["kind"] == "image":
            html += f'<p><img src="@@PLUGINFILE@@/{_mx(m["file"])}" alt="{_mx(m["name"])}"></p>'
        else:
            html += f'<p><a href="@@PLUGINFILE@@/{_mx(m["file"])}">🔊 {_mx(m["name"])}</a></p>'
        files += _mfile(m)
    return html, files


def _mq(name, qtype, text, media, grade, extra):
    """Một câu hỏi Moodle. extra là các thẻ riêng theo loại câu (đáp án, kiểu trả lời)."""
    mh, mf = _mmedia(media)
    return (f'<question type="{qtype}"><name><text>{_mx(name)}</text></name>'
            f'<questiontext format="html"><text>{_mx(text)}{_mx(mh)}</text>{mf}</questiontext>'
            f'<generalfeedback format="html"><text></text></generalfeedback>'
            f'<defaultgrade>{grade}</defaultgrade><penalty>0.3333333</penalty><hidden>0</hidden>'
            f'{extra}</question>')


def moodle_xml(ids=None):
    """Bộ câu hỏi Moodle XML. Không truyền ids: lấy mọi câu đã duyệt. Mỗi học phần/chương là một danh mục."""
    where, args = "WHERE qs.status='da_duyet'", []  # chỉ câu đã duyệt; câu nháp hoặc ngưng dùng không xuất
    if ids:
        where += f" AND qs.id IN ({','.join('?' * len(ids))})"
        args = [int(i) for i in ids]
    rows = [row_to_api(r) for r in db.q(QUESTION_SQL + f" {where} ORDER BY qs.id", args, fetch=True)]
    out, cats = [], set()
    for r in rows:
        parts = [str(x).replace("/", "-") for x in (r["course"], r["textbook"], r["chapter_code"])]  # học phần đại diện
        cat = "$course$/" + "/".join(parts)  # danh mục Moodle phân cấp bằng dấu /
        if cat not in cats:
            cats.add(cat)
            out.append(f'<question type="category"><category><text>{_mx(cat)}</text></category></question>')
        grade = fmt_points(r["points"]).replace(",", ".") if r.get("points") is not None else "1"
        r["media"] = (r.get("passage_media") or []) + (r.get("media") or [])
        stem = rich_html(r["content"]).replace("<br>", "<br>")
        if r["qtype"] == "TN":
            letters = LETTERS
            ans = "".join(
                f'<answer fraction="{100 if letters[k] == r["answer"] else 0}" format="html"><text>{_mx(rich_html(o))}</text>'
                f'<feedback format="html"><text></text></feedback></answer>' for k, o in enumerate(r["options"]))
            out.append(_mq(r["code"], "multichoice", stem, r["media"], grade,
                           f'<single>true</single><shuffleanswers>true</shuffleanswers><answernumbering>ABCD</answernumbering>'
                           f'<correctfeedback format="html"><text></text></correctfeedback>'
                           f'<partiallycorrectfeedback format="html"><text></text></partiallycorrectfeedback>'
                           f'<incorrectfeedback format="html"><text></text></incorrectfeedback>{ans}'))
        elif r["qtype"] == "DS":  # mỗi ý đúng/sai thành một câu riêng, có chung đề
            for k, o in enumerate(r["options"]):
                truth = r["answer"][k] == "D"
                text = f"{r['content']}\n{'abcdefgh'[k]}) {o}"
                ans = (f'<answer fraction="{100 if truth else 0}" format="html"><text>true</text><feedback format="html"><text></text></feedback></answer>'
                       f'<answer fraction="{0 if truth else 100}" format="html"><text>false</text><feedback format="html"><text></text></feedback></answer>')
                out.append(_mq(f"{r['code']}-{'abcdefgh'[k]}", "truefalse", rich_html(text), r["media"], grade, ans))
        elif r["qtype"] == "DT":
            ans = "".join(f'<answer fraction="100" format="plain_text"><text>{_mx(a.strip())}</text>'
                          f'<feedback format="html"><text></text></feedback></answer>'
                          for a in r["answer"].split("|") if a.strip())
            out.append(_mq(r["code"], "shortanswer", stem, r["media"], grade,
                           f"<usecase>0</usecase>{ans}"))
        else:  # TL: gợi ý chấm để người chấm đọc
            out.append(_mq(r["code"], "essay", stem, r["media"], grade,
                           f'<responseformat>editor</responseformat><responserequired>1</responserequired>'
                           f'<responsefieldlines>12</responsefieldlines><attachments>0</attachments>'
                           f'<graderinfo format="html"><text>{_mx(r["answer"])}</text></graderinfo>'
                           f'<responsetemplate format="html"><text></text></responsetemplate>'))
    if not rows:
        raise ValueError("Không có câu đã duyệt nào để xuất (câu nháp và câu ngưng dùng không được xuất)")
    return '<?xml version="1.0" encoding="UTF-8"?>\n<quiz>\n' + "\n".join(out) + "\n</quiz>\n"


# ---------------------------------------------------------------- cập nhật từ GitHub Releases
UPDATE_REPO = os.environ.get("QBANK_UPDATE_REPO", "miyagitaisuki/demix")
UPDATE_TAG_PREFIX = "qbank-v"  # release của QBank có tag dạng qbank-v1.2.3
UPDATE_ASSET = "QBank.exe"
UPDATE_MCP_ASSET = "QBankMCP.exe"  # MCP server đi kèm; có trong release thì cập nhật cùng lúc
UPDATE_HOSTS = ("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com")
RELEASES_PAGE = f"https://github.com/{UPDATE_REPO}/releases"
UPDATE_DIR = os.path.join(DATA_DIR, "data", "update")  # file tải về tạm, nằm cạnh dữ liệu nên không mất khi cập nhật


def read_version():
    try:
        with open(os.path.join(RES_DIR, "VERSION"), encoding="utf-8") as f:
            return f.read().strip() or "0.0.0"
    except OSError:
        return "0.0.0"


APP_VERSION = read_version()


def parse_version(v):
    """'1.2.3' hoặc 'qbank-v1.2.3' thành (1, 2, 3); không đọc được thì None."""
    m = re.fullmatch(r"(?:qbank-)?v?(\d+)\.(\d+)\.(\d+)", (v or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def safe_download_url(url):
    """Chỉ tải từ HTTPS và các máy chủ file của GitHub."""
    u = urlparse(url or "")
    return u.scheme == "https" and (u.hostname or "") in UPDATE_HOSTS


def pick_update(releases, current):
    """Chọn bản mới nhất (bỏ qua nháp, bản thử, tag không phải qbank-v*, release thiếu QBank.exe).
    Trả về dict nếu mới hơn bản đang chạy, không thì None."""
    cur = parse_version(current)
    best = None
    for r in releases:
        tag = r.get("tag_name") or ""
        ver = parse_version(tag)
        if r.get("draft") or r.get("prerelease") or ver is None or not tag.startswith(UPDATE_TAG_PREFIX):
            continue
        asset = next((a for a in r.get("assets") or [] if a.get("name") == UPDATE_ASSET), None)
        if asset is None or not safe_download_url(asset.get("browser_download_url")):
            continue
        if best is None or ver > best[0]:
            best = (ver, asset, r)
    if best is None or cur is None or best[0] <= cur:
        return None
    ver, asset, r = best
    mcp = next((a for a in r.get("assets") or [] if a.get("name") == UPDATE_MCP_ASSET
                and safe_download_url(a.get("browser_download_url"))), None)
    return {"version": ".".join(map(str, ver)), "url": asset["browser_download_url"],
            "size": asset.get("size") or 0, "digest": asset.get("digest") or "", "notes": r.get("body") or "",
            "mcp": {"url": mcp["browser_download_url"], "size": mcp.get("size") or 0,
                    "digest": mcp.get("digest") or ""} if mcp else None}


def fetch_releases():
    req = urlreq.Request(f"https://api.github.com/repos/{UPDATE_REPO}/releases?per_page=30",
                         headers={"Accept": "application/vnd.github+json", "User-Agent": "QBank-updater"})
    with urlreq.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def latest_update():
    try:
        releases = fetch_releases()
    except (URLError, HTTPError, OSError, ValueError) as e:
        raise UpdateError(f"Không kiểm tra được bản cập nhật ({e}). Hãy kiểm tra kết nối mạng.")
    return pick_update(releases, APP_VERSION)


def can_self_update():
    """Chỉ tự thay file khi đang chạy QBank.exe đóng gói trên Windows."""
    return bool(getattr(sys, "frozen", False)) and os.name == "nt"


def check_update():
    upd = latest_update()
    return {"current": APP_VERSION, "available": upd is not None,
            "latest": upd["version"] if upd else APP_VERSION,
            "notes": upd["notes"] if upd else "", "can_install": can_self_update(), "releases_url": RELEASES_PAGE}


def download_update(upd, name="QBank.new.exe"):
    os.makedirs(UPDATE_DIR, exist_ok=True)
    new_path = os.path.join(UPDATE_DIR, name)
    h, size = hashlib.sha256(), 0
    try:
        with urlreq.urlopen(urlreq.Request(upd["url"], headers={"User-Agent": "QBank-updater"}), timeout=60) as resp, \
                open(new_path, "wb") as f:
            while chunk := resp.read(1 << 16):
                f.write(chunk)
                h.update(chunk)
                size += len(chunk)
    except (URLError, HTTPError, OSError) as e:
        raise UpdateError(f"Tải bản cập nhật thất bại ({e}).")
    with open(new_path, "rb") as f:
        head = f.read(2)
    digest = upd.get("digest") or ""
    bad = head != b"MZ" or (upd["size"] and size != upd["size"]) or (
        digest.startswith("sha256:") and digest[len("sha256:"):] != h.hexdigest())
    if bad:
        os.remove(new_path)
        raise UpdateError("File tải về không đúng (sai định dạng, kích thước hoặc checksum). Đã hủy cập nhật.")
    return new_path


def swap_exe(new_path, current_path):
    """Windows cho đổi tên file .exe đang chạy nhưng không ghi đè được: đổi bản cũ thành .old rồi đưa bản mới vào chỗ cũ."""
    old_path = current_path + ".old"
    if os.path.exists(old_path):
        os.remove(old_path)  # bản .old của lần cập nhật trước, không còn chạy
    os.replace(current_path, old_path)
    try:
        os.replace(new_path, current_path)
    except OSError:
        os.replace(old_path, current_path)  # lỗi thì trả lại bản cũ
        raise
    return old_path


def swap_mcp_exe(new_path, target):
    """Đưa QBankMCP.exe mới vào cạnh QBank.exe (Claude đang chạy bản cũ vẫn được: đổi tên được file đang chạy).
    Lỗi không làm hỏng lần cập nhật app; bản mới có hiệu lực khi khởi động lại Claude."""
    try:
        if os.path.exists(target):
            swap_exe(new_path, target)
        else:
            os.replace(new_path, target)
        return True
    except OSError:
        return False


def install_update():
    if not can_self_update():
        raise ValueError("Chỉ cập nhật tự động khi chạy QBank.exe trên Windows. Hãy tải bản mới từ trang Releases.")
    upd = latest_update()
    if upd is None:
        raise ValueError("Đang là bản mới nhất, không có gì để cài.")
    auto_backup()  # sao lưu dữ liệu của hôm nay trước khi thay file
    new_path = download_update(upd)
    mcp_new = download_update(upd["mcp"], "QBankMCP.new.exe") if upd.get("mcp") else None  # tải đủ rồi mới thay
    swap_exe(new_path, sys.executable)
    if mcp_new:
        swap_mcp_exe(mcp_new, os.path.join(os.path.dirname(sys.executable), UPDATE_MCP_ASSET))
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([sys.executable, "--after-update"], close_fds=True, creationflags=flags)
    return upd["version"]


def cleanup_old_exe():
    """Xóa bản .old của lần cập nhật trước (nếu đã tắt được)."""
    if getattr(sys, "frozen", False):
        for old in (sys.executable + ".old",
                    os.path.join(os.path.dirname(sys.executable), UPDATE_MCP_ASSET + ".old")):
            try:
                os.remove(old)
            except OSError:
                pass


def main():
    init_storage()
    backup_loop()
    cleanup_old_exe()
    url = f"http://127.0.0.1:{PORT}"
    # bản vừa cập nhật khởi động khi bản cũ còn giữ cổng: chờ tối đa 30 giây rồi mới báo lỗi
    deadline = time.time() + (30 if "--after-update" in sys.argv else 0)
    srv = None
    while True:
        try:
            srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
            break
        except OSError:
            if time.time() >= deadline:
                break
            time.sleep(0.5)
    if srv is None:  # ra ngoài khối except để không in kèm traceback lồng nhau
        print(f"Cổng {PORT} đang được dùng. Hãy đóng chương trình QBank đang chạy khác rồi thử lại.")
        if getattr(sys, "frozen", False):
            input("Nhấn Enter để thoát...")
        sys.exit(1)
    print(f"QBank đang chạy tại {url}  (đóng cửa sổ này hoặc Ctrl+C để dừng)")
    if not os.environ.get("QBANK_NO_BROWSER"):
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()  # mở trình duyệt sau khi server sẵn sàng
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
