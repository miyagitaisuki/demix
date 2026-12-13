"""Lớp CSDL dùng chung: kết nối, schema, migration, q()/ensure_column (R3a bước 2).

State đường dẫn đọc qua `runtime.*` tại thời điểm gọi (không from-import giá trị).
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import datetime

try:
    from qbank import runtime
except ImportError:  # chạy flat trong thư mục qbank
    import runtime

def backup_before_migration():
    """Chép nguyên file CSDL trước khi nâng cấp cấu trúc, để có thể quay lại nếu có sự cố."""
    backup_dir = os.path.join(os.path.dirname(runtime.DB_PATH), "backup")
    os.makedirs(backup_dir, exist_ok=True)
    dest = os.path.join(backup_dir, f"qbank_truoc_nang_cap_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db")
    shutil.copy2(runtime.DB_PATH, dest)
    print(f"Đã sao lưu CSDL trước khi nâng cấp: {dest}", flush=True)

def ensure_column(table, col, decl):
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            conn.commit()
            return True
    return False

def migrate_if_needed():
    """Chuyển CSDL cũ (questions có cột chapter dạng chữ) sang cấu trúc học phần/giáo trình/chương."""
    if not os.path.exists(runtime.DB_PATH):
        return
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(questions)")]
        if "chapter" not in cols:
            return
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("ALTER TABLE questions RENAME TO questions_old")
        conn.commit()
    q("""CREATE TABLE courses(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE)""")
    q("""CREATE TABLE textbooks(id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id INTEGER NOT NULL REFERENCES courses(id), name TEXT NOT NULL, UNIQUE(course_id, name))""")
    q("""CREATE TABLE chapters(id INTEGER PRIMARY KEY AUTOINCREMENT,
            textbook_id INTEGER NOT NULL REFERENCES textbooks(id), code TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '', UNIQUE(textbook_id, code))""")
    q("""CREATE TABLE questions(id INTEGER PRIMARY KEY AUTOINCREMENT,
            chapter_id INTEGER NOT NULL REFERENCES chapters(id), bloom INTEGER NOT NULL,
            qtype TEXT NOT NULL DEFAULT 'TN', content TEXT NOT NULL, options TEXT NOT NULL DEFAULT '[]',
            answer TEXT NOT NULL DEFAULT '', solution TEXT NOT NULL DEFAULT '')""")
    migrate_textbook_links()  # đưa textbooks về cấu trúc nhiều-nhiều trước khi ghi dữ liệu mới
    # Dữ liệu cũ không có học phần/giáo trình: đưa vào một nhóm "Chưa phân loại" để người dùng gán lại.
    # Mỗi mã chương cũ thành một chương trong giáo trình "Chưa phân loại"
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        codes = [r[0] for r in conn.execute("SELECT DISTINCT chapter FROM questions_old")]
    for code in codes:
        ensure_chapter(DEFAULT_COURSE, DEFAULT_COURSE, code)
    q("""INSERT INTO questions(id, chapter_id, bloom, qtype, content, options, answer, solution)
         SELECT o.id, (SELECT c.id FROM chapters c JOIN textbooks t ON t.id=c.textbook_id
                       JOIN course_textbooks ct ON ct.textbook_id=t.id JOIN courses co ON co.id=ct.course_id
                       WHERE co.name=? AND t.name=? AND c.code=o.chapter),
                o.bloom, o.qtype, o.content, o.options, o.answer, o.solution
         FROM questions_old o""", (DEFAULT_COURSE, DEFAULT_COURSE))
    with closing(sqlite3.connect(runtime.DB_PATH)) as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("DROP TABLE questions_old")
        conn.commit()

def migrate_passages():
    """Đoạn văn cũ (chữ giống hệt trong cùng chương) thành đối tượng riêng có mã. Chạy lại an toàn."""
    for r in q("SELECT DISTINCT chapter_id, passage FROM questions WHERE passage <> '' AND passage_id IS NULL", fetch=True):
        pid = resolve_passage(r["chapter_id"], r["passage"])
        q("UPDATE questions SET passage_id=? WHERE chapter_id=? AND passage=? AND passage_id IS NULL",
          (pid, r["chapter_id"], r["passage"]))

def migrate_textbook_links():
    """Giáo trình dùng chung được nhiều học phần: textbooks không còn course_id, học phần nối với giáo trình
    qua course_textbooks. Giáo trình trùng tên (tạo riêng ở nhiều học phần) được gộp vào bản có id nhỏ nhất:
    chương trùng mã được gộp, câu và đoạn văn chuyển sang chương giữ lại. Không xóa câu hỏi nào."""
    if not os.path.exists(runtime.DB_PATH):
        return
    with closing(sqlite3.connect(runtime.DB_PATH, isolation_level=None)) as conn:
        conn.row_factory = sqlite3.Row
        cols = [r[1] for r in conn.execute("PRAGMA table_info(textbooks)")]
        if "course_id" not in cols:
            return
        conn.execute("PRAGMA foreign_keys = OFF")  # bật lại sau khi xong; cần tắt để đổi bảng cha
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("""CREATE TABLE IF NOT EXISTS course_textbooks(
                    course_id INTEGER NOT NULL REFERENCES courses(id),
                    textbook_id INTEGER NOT NULL REFERENCES textbooks(id),
                    PRIMARY KEY(course_id, textbook_id))""")
            rows = [dict(r) for r in conn.execute("SELECT id, course_id, name, code FROM textbooks ORDER BY id")]
            keep = {}  # tên giáo trình -> id giữ lại (nhỏ nhất)
            for r in rows:
                keep.setdefault(r["name"], r["id"])
            for r in rows:
                tgt = keep[r["name"]]
                if tgt == r["id"]:
                    continue
                print(f"Gộp giáo trình trùng tên '{r['name']}' (id {r['id']} -> {tgt})", flush=True)
                if r["code"]:
                    conn.execute("UPDATE textbooks SET code=? WHERE id=? AND code=''", (r["code"], tgt))
                for ch in [dict(c) for c in conn.execute("SELECT id, code FROM chapters WHERE textbook_id=?", (r["id"],))]:
                    same = conn.execute("SELECT id FROM chapters WHERE textbook_id=? AND code=?", (tgt, ch["code"])).fetchone()
                    if same:  # chương trùng mã: chuyển câu và đoạn sang chương giữ lại
                        conn.execute("UPDATE questions SET chapter_id=? WHERE chapter_id=?", (same[0], ch["id"]))
                        conn.execute("UPDATE passages SET chapter_id=? WHERE chapter_id=?", (same[0], ch["id"]))
                        conn.execute("DELETE FROM chapters WHERE id=?", (ch["id"],))
                    else:
                        conn.execute("UPDATE chapters SET textbook_id=? WHERE id=?", (tgt, ch["id"]))
            for r in rows:  # mọi học phần từng chứa giáo trình (kể cả bản bị gộp) nay nối với giáo trình giữ lại
                conn.execute("INSERT OR IGNORE INTO course_textbooks(course_id, textbook_id) VALUES(?, ?)",
                             (r["course_id"], keep[r["name"]]))
            for r in rows:
                if keep[r["name"]] != r["id"]:
                    conn.execute("DELETE FROM textbooks WHERE id=?", (r["id"],))
            conn.execute("""CREATE TABLE textbooks_new(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    code TEXT NOT NULL DEFAULT '')""")
            conn.execute("INSERT INTO textbooks_new(id, name, code) SELECT id, name, code FROM textbooks")
            conn.execute("DROP TABLE textbooks")
            conn.execute("ALTER TABLE textbooks_new RENAME TO textbooks")
            bad = conn.execute("PRAGMA foreign_key_check").fetchall()
            if bad:
                raise RuntimeError(f"Sai khóa ngoại sau khi nâng cấp: {len(bad)} dòng")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON")

def q(sql, args=(), fetch=False):
    with closing(sqlite3.connect(runtime.DB_PATH, timeout=15.0)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 10000")
        conn.execute("PRAGMA foreign_keys = ON")
        cur = conn.execute(sql, args)
        rows = [dict(r) for r in cur.fetchall()] if fetch else None
        conn.commit()
        return rows


__all__ = ['CHAPTER_LABEL', 'PRIMARY_COURSE', 'QUESTION_SQL', 'backup_before_migration', 'ensure_column', 'migrate_if_needed', 'migrate_passages', 'migrate_textbook_links', 'q']  # R3a: chỉ tên do module định nghĩa (không re-export import)


# --- hằng SQL dùng chung (chuyển từ app.py để phá chu trình, R3a bước 4) ---
CHAPTER_LABEL = "t.name || ' / ' || ch.code || CASE WHEN ch.title <> '' THEN ' - ' || ch.title ELSE '' END"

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
