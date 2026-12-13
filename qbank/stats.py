"""Thống kê, sao lưu, lịch sử dùng câu, thùng rác (tách từ app.py — R3a bước 7).

Gọi CSDL qua `import db` + `db.q(...)`, kiểm tra qua `validation.*`, dạng bài qua `tasks.*`
— không from-import hàm bị patch. State qua `runtime.*` tại call time.
"""
from __future__ import annotations

import datetime as _dt_mod
import json
import os
import re
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta
from datetime import datetime as _dt

import db
import runtime
import tasks
import validation

def _app():
    """Truy cập app tại call time (tránh circular import top-level)."""
    import sys
    mod = sys.modules.get("app") or sys.modules.get("qbank.app")
    if mod is None:
        import app as mod  # noqa: E402
    return mod

from config import *  # noqa: F401,F403  hằng nghiệp vụ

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

def stats():
    tree = _app().get_tree()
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
                 COALESCE({db.PRIMARY_COURSE.format(col="co.id")}, 0) AS course_id,
                 (SELECT GROUP_CONCAT(name, ', ') FROM (SELECT co.name FROM course_textbooks ct
                    JOIN courses co ON co.id = ct.course_id WHERE ct.textbook_id = t.id ORDER BY co.id)) AS course,
                 ({db.CHAPTER_LABEL}) AS label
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
    rows = [_app().row_to_api(r) for r in rows]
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
    items = build_items(db.q(db.QUESTION_SQL + " ORDER BY qs.id", fetch=True))
    configs = [{"name": c["name"], "config": json.loads(c["config"] or "{}"), "updated_at": c["updated_at"]}
               for c in db.q("SELECT name, config, updated_at FROM exam_configs", fetch=True)]
    return {"app": "QBank", "version": 4, "questions": items, "configs": configs}

BACKUP_DIR = os.path.join(runtime.DATA_DIR, "data", "backup")  # R3a: giữ tên cũ cho facade/test patch stats.BACKUP_DIR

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

def bulk_update(ids, chapter_id=None, bloom=None, task=None):
    """Đổi chương, mức Bloom và/hoặc dạng bài cho nhiều câu. Kiểm tra trùng trước khi đổi; lỗi thì không đổi câu nào."""
    ids = [int(i) for i in ids]
    if not ids:
        raise ValueError("Chưa chọn câu nào")
    if bloom is not None and int(bloom) not in BLOOM:
        raise ValueError("Mức Bloom không hợp lệ")
    if task is not None:
        task = "" if task == "_none" else tasks.resolve_task(task)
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
                raise ValueError(f"Câu {_app().code_of(r['id'])} sẽ trùng với câu {_app().code_of(clash[0][0])} trong chương đích; không đổi câu nào")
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
    items = build_items(db.q(db.QUESTION_SQL + " WHERE qs.chapter_id=? ORDER BY qs.id", (int(chapter_id),), fetch=True))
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
    rows = db.q(db.QUESTION_SQL + f" WHERE qs.id IN ({ph}) ORDER BY qs.id", ids, fetch=True)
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
    chapter_id = _app().ensure_chapter(course_list,
                                str(item.get("textbook", DEFAULT_COURSE)).strip() or DEFAULT_COURSE,
                                str(item.get("chapter_code", "Chung")).strip() or "Chung",
                                str(item.get("chapter_title", "")))
    for fname, b64 in (item.get("media_files") or {}).items():  # khôi phục file đính kèm từ bản sao lưu
        if MEDIA_NAME.fullmatch(str(fname)) and not os.path.exists(os.path.join(runtime.MEDIA_DIR, fname)):
            os.makedirs(runtime.MEDIA_DIR, exist_ok=True)
            with open(os.path.join(runtime.MEDIA_DIR, fname), "wb") as f:
                f.write(base64.b64decode(b64))
    if str(item.get("task") or "").lower() not in tasks.task_map():  # dạng bài riêng chưa có ở máy này: để app tự nhận dạng
        item["task"] = ""
    payload = validation.clean_question(dict(item, chapter_id=chapter_id))
    same, _, key = validation.check_duplicate(index, payload)
    if same and not allow_dup:
        raise ValueError(f"trùng câu {_app().code_of(same[0][0])} trong cùng chương (bỏ qua)")
    new_id = _app().insert_q(payload, keep_code=str(item.get("code") or "").strip() or None)
    index.setdefault(key, []).append((new_id, chapter_id, payload["content"]))
    pid = db.q("SELECT passage_id FROM questions WHERE id=?", (new_id,), True)[0]["passage_id"]
    if pid and item.get("passage_media") and not _app().passage_media(pid):  # file của đoạn: chỉ điền khi đoạn chưa có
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


__all__ = ['BACKUP_DIR', '_app', 'auto_backup', 'backup_loop', 'backup_payload', 'build_items', 'bulk_update', 'clear_chapter_questions', 'list_trash', 'record_usage', 'restore_from_trash', 'restore_item', 'stats', 'trash_questions', 'usage_counts', 'usage_map', 'write_chapter_backup']  # R3a: chỉ tên do module định nghĩa (không re-export import)
