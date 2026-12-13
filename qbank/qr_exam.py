"""Thi QR Web Exam & chống gian lận (tách từ app.py — R3b bước 5).

Gọi CSDL qua `import db` + `db.q(...)`, kiểm tra `validation.*`, dạng bài `tasks.*`,
thống kê `stats.*`, xuất đề `exporter.*` — không from-import hàm bị patch.
State qua `runtime.*` tại call time.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import os
import random
import re
import secrets
import sqlite3
import socket
import sys
import threading
import unicodedata
import time
from contextlib import closing
from datetime import datetime, timedelta

import db
import exporter
import runtime
import stats
import tasks
import textts
import validation

_QR_CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_QR_LOCK = threading.Lock()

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

def _norm_student_code_from_name(name):
    """Tạo mã định danh chuẩn hóa (không dấu, viết hoa) từ họ tên sinh viên."""
    s = unicodedata.normalize("NFKD", str(name or "").replace("đ", "d").replace("Đ", "D"))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"\s+", " ", s).strip().upper()
    return s[:40]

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

def _app():
    """Truy cập app tại call time (tránh circular import top-level)."""
    import sys
    mod = sys.modules.get("app") or sys.modules.get("qbank.app")
    if mod is None:
        import app as mod  # noqa: E402
    return mod

from config import *  # noqa: F401,F403  hằng nghiệp vụ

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
    usage = stats.usage_map()
    counts = stats.usage_counts()
    taken = set()
    flat = []
    idx = 0
    for s in sections:
        if not _app().section_has_content(s):
            continue
        base = _app().build_section(s, usage, taken, rng=rng, counts=counts)
        items = _app().make_variant(base, _app()._section_shuffle(s) if shuffle else False, rng)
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
        tsql, targs = _app().task_sql(tasks)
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
    if not sections or not any(_app().section_has_content(s) for s in sections):
        hint = f"Cấu hình '{cfg_name}' " if cfg_name else "Cấu hình đề "
        raise ValueError(f"{hint}chưa chọn số câu hỏi cho phần nào. Thầy có thể dùng chế độ 'Chọn nhanh theo Học phần/Chương'!")
    # kiểm tra trước xem ngân hàng có đủ câu cho ma trận không
    _app().preview_exam(sections)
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
        base_url = r["tunnel_url"] or f"http://{lan_ip}:{runtime.PORT}"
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
            "lan_url": f"http://{lan_ip}:{runtime.PORT}/thi/{r['code']}",
        })
    return {"lan_ip": lan_ip, "port": runtime.PORT, "sessions": out}

def qr_get_session_detail(session_id):
    rows = db.q("SELECT * FROM exam_sessions WHERE id=?", (int(session_id),), fetch=True)
    if not rows:
        raise ValueError("Không tìm thấy phòng thi")
    s = rows[0]
    lan_ip = get_lan_ip()
    base_url = s["tunnel_url"] or f"http://{lan_ip}:{runtime.PORT}"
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
            "lan_url": f"http://{lan_ip}:{runtime.PORT}/thi/{s['code']}",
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
    res = _app().record_results(f"QR-{s[0]['code']}", rows)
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


__all__ = ['_QR_CODE_CHARS', '_QR_LOCK', '_app', '_norm_student_code_from_name', '_parse_roster_input', '_qr_get_attempt', '_qr_result_payload', '_qr_sections_from_quick', 'get_lan_ip', 'qr_attempt_action', 'qr_build_student_exam', 'qr_create_session', 'qr_delete_session', 'qr_export_session', 'qr_finalize_attempt', 'qr_force_submit_all', 'qr_gen_session_code', 'qr_get_session_detail', 'qr_grade_attempt', 'qr_import_roster', 'qr_list_sessions', 'qr_penalty_pct', 'qr_record_session_stats', 'qr_sanitize_questions', 'qr_student_answer', 'qr_student_checkin', 'qr_student_session_info', 'qr_student_submit', 'qr_student_violation', 'qr_update_session']
