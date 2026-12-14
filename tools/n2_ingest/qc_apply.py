"""PR-N2v2: QC & nạp thẳng 02_cleaned_json/ vào qbank.db nội bộ (status="nhap").

Mặc định **dry-run**: chỉ đọc + QC, không ghi DB.
``--apply`` mới: backup DB (mẫu R1.5) → đảm bảo textbook/chapter →
insert từng payload qua ``validation.clean_question`` + ``app.insert_q``.

Không chạm qbank/** lúc import: mọi import qbank (runtime, validation,
app, ptc_client, quality_score) đều lazy trong hàm, để pytest nhẹ
tools/n2_ingest vẫn xanh khi thiếu venv nặng.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import sys
from difflib import SequenceMatcher
from pathlib import Path

_HERE = Path(__file__).resolve().parent
REPO = _HERE.parent.parent  # D:/AI/qbank
for _p in (str(_HERE.parent), str(REPO), str(REPO / "qbank")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from n2_ingest.normalize import TASKS_20  # noqa: E402  (nhẹ, không chạm qbank)

HTML_TRASH = ("<p", "<div", "<span", "<br", "&nbsp;", "**")
NEAR_DUP_THRESHOLD = 0.92
LOCK_TASKS = ("np-sapxep",)

# Fallback khi chưa nạp được qbank.jlpt_axis (giữ đúng 20 task N1v2).
_FALLBACK_PART = {
    "kanji-doc": "moji_goi", "kanji-viet": "moji_goi",
    "tv-ngucanh": "moji_goi", "tv-dongnghia": "moji_goi",
    "tv-cachdung": "moji_goi",
    "np-chon": "bunpou_dokkai", "np-sapxep": "bunpou_dokkai",
    "np-doanvan": "bunpou_dokkai", "np-timloi": "bunpou_dokkai",
    "doc-noidung": "bunpou_dokkai", "doc-thongtin": "bunpou_dokkai",
    "doc-tieude": "bunpou_dokkai", "doc-tonghop": "bunpou_dokkai",
    "doc-chutruong": "bunpou_dokkai",
    "nghe-kadai": "choukai", "nghe-point": "choukai",
    "nghe-gaiyo": "choukai", "nghe-hatsuwa": "choukai",
    "nghe-sokuji": "choukai", "nghe-tonghop": "choukai",
}


_OPT_LINE_RE = re.compile(r"(?m)^[A-D]\.\s.*$")


def _dup_key_fallback(content, options):
    import re as _re

    _ignore = _re.compile(r"[\s。、，．,.!?！？「」『』“”\"'()（）]+")
    return _ignore.sub("", (str(content) + "".join(str(o) for o in options)).lower())


def canonical_key(content, options) -> str:
    """Khóa chống trùng bất biến với thứ tự phương án.

    `balance_batch_answers` xáo trộn A–D sau QC, nên khóa chặn trùng phải
    loại bỏ thứ tự: cắt các dòng `X. ...` khỏi content, sắp xếp options.
    Không có sắp xếp này, chạy lại pipeline sẽ nạp trùng 13/20 câu
    (twin shuffled chỉ đạt SequenceMatcher 0.68–0.92).
    """
    stem = _OPT_LINE_RE.sub("", str(content or ""))
    opts = sorted(str(o) for o in (options or []))
    try:
        from validation import dup_key as _dup_key  # type: ignore
    except ImportError:
        return _dup_key_fallback(stem, opts)
    return _dup_key(stem, opts)


def task_to_section(task: str) -> str:
    """Mã task → section; ưu tiên qbank.jlpt_axis, fallback bảng nội bộ."""
    try:
        from jlpt_axis import task_to_part  # type: ignore

        part = task_to_part(task)
        if part:
            return part
    except (ImportError, ValueError):
        pass
    return _FALLBACK_PART.get((task or "").strip(), "")


def load_cleaned(out_dir: str | Path) -> list[dict]:
    """Đọc 02_cleaned_json/<task>.json (20 task). Thiếu thư mục → []."""
    out = Path(out_dir)
    if not out.is_dir():
        return []
    rows: list[dict] = []
    for task in TASKS_20:
        f = out / f"{task}.json"
        if not f.is_file():
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        items = data if isinstance(data, list) else data.get("items", [])
        for it in items:
            if isinstance(it, dict):
                r = dict(it)
                r.setdefault("task", task)
                r.setdefault("sources", [])
                rows.append(r)
    return rows


def source_tags(sources: list) -> str:
    """URL/nguồn dài → thẻ ngắn (mỗi thẻ ≤30 ký tự, tối đa 15 thẻ)."""
    tags: list[str] = []
    for s in sources or []:
        low = str(s).lower()
        if "pipiwaiyu" in low:
            t = "nguon-pipiwaiyu"
        elif "xdf" in low:
            t = "nguon-xdf"
        elif "nihonez" in low:
            t = "nguon-nihonez"
        elif "okjlpt" in low:
            t = "nguon-okjlpt"
        elif low.startswith("local:"):
            t = "nguon-local"
        else:
            t = "nguon-khac"
        if t not in tags:
            tags.append(t)
    tags.append("n2v2")
    return ",".join(tags[:15])


def build_payload(row: dict, chapter_id: int) -> dict:
    """Hàng cleaned → payload QBank (content kèm 4 PA như mẫu pilot #71)."""
    q = str(row.get("question") or "").strip()
    choices = [str(c).strip() for c in (row.get("choices") or []) if str(c).strip()]
    answer = str(row.get("answer") or "").strip().upper()
    task = str(row.get("task") or "").strip()
    body = q + "\n" + "\n".join(f"{L}. {c}" for L, c in zip("ABCD", choices))
    return {
        "chapter_id": chapter_id,
        "content": body,
        "qtype": "TN",
        "bloom": 2,
        "options": choices,
        "answer": answer,
        "solution": str(row.get("explanation") or "").strip()[:2000],
        "passage": str(row.get("passage") or "").strip()[:8000],
        "transcript": "",
        "translation": "",
        "task": task,
        "jlpt_level": "N2",
        "section": task_to_section(task),
        "status": "nhap",
        "tags": source_tags(row.get("sources") or []),
    }


def _has_html_trash(*texts: str) -> str | None:
    for t in texts:
        low = (t or "").lower()
        for pat in HTML_TRASH:
            if pat in low:
                return pat
    return None


def qc_one(
    row: dict,
    payload: dict,
    *,
    audit_fn=None,
    score_fn=None,
    db_keys: set | None = None,
    batch_keys: set | None = None,
    db_texts: list | None = None,
    batch_texts: list | None = None,
) -> tuple[bool, list[str]]:
    """QC 1 hàng. Trả (đạt, [lý do review]). Lỗi → review, không insert."""
    reasons: list[str] = []

    if row.get("disputed"):
        disp = row["disputed"] if isinstance(row["disputed"], list) else [row["disputed"]]
        reasons.append(f"disputed: {'; '.join(str(d)[:80] for d in disp)[:160]}")

    if len(payload.get("options") or []) != 4:
        reasons.append(f"số PA != 4 ({len(payload.get('options') or [])})")
    if (payload.get("answer") or "") not in ("A", "B", "C", "D"):
        reasons.append("đáp án không thuộc A–D")
    if not payload.get("section"):
        reasons.append(f"dạng bài lạ ngoài 20 task: {payload.get('task')!r}")

    trash = _has_html_trash(payload.get("content", ""), * (payload.get("options") or []))
    if trash:
        reasons.append(f"HTML rác/markdown: {trash}")

    if payload.get("task", "").startswith("nghe-") and not payload.get("transcript"):
        reasons.append("thiếu transcript/audio nghe (chờ M-05 AivisSpeech)")

    # 1) format-guard qua audit_question_rules (errors chặn, warnings cho qua).
    if audit_fn is None:
        try:
            from ptc_client import audit_question_rules as _audit  # type: ignore

            audit_fn = _audit
        except ImportError:
            audit_fn = None
    if audit_fn is not None:
        try:
            issues = audit_fn(payload, require_ruby_sync=True) or []
        except TypeError:
            issues = audit_fn(payload) or []
        errs = [i for i in issues if i.get("severity") == "error"]
        if errs:
            reasons.append("audit: " + "; ".join(str(e.get("message", ""))[:60] for e in errs[:3]))

    # 2) validation.clean_question (cần DB runtime) — gọi ở run(), ở đây chỉ
    # kiểm tra khi caller truyền clean_fn? Giữ chữ ký gọn: bỏ qua ở unit-test.
    # (run() sẽ gọi clean_question trước insert và đẩy lỗi vào review.)

    # 3) trùng y hệt (khóa bất biến thứ tự) trong batch + DB.
    key = canonical_key(payload.get("content", ""), payload.get("options") or [])
    if batch_keys is not None and key in batch_keys:
        reasons.append("trùng y hệt trong lô")
    if db_keys is not None and key in db_keys:
        reasons.append("trùng y hệt kho hiện có")

    # 4) gần giống ngữ nghĩa >= 0.92 (SequenceMatcher nhẹ, không cần torch).
    norm = key
    for pool, label in ((batch_texts or [], "trong lô"), (db_texts or [], "kho hiện có")):
        for other in pool:
            if not norm or not other or norm == other:
                continue
            sm = SequenceMatcher(None, norm, other, autojunk=False)
            if sm.real_quick_ratio() < NEAR_DUP_THRESHOLD:
                continue
            if sm.ratio() >= NEAR_DUP_THRESHOLD:
                reasons.append(f"gần giống >=0.92 {label}")
                break
        if reasons and reasons[-1].startswith("gần giống"):
            break

    # 5) quality_score Hard Veto <= 55 → review.
    if score_fn is None:
        try:
            from quality_score import score_question as _score  # type: ignore

            score_fn = _score
        except ImportError:
            score_fn = None
    if score_fn is not None:
        try:
            sc = score_fn(payload) or {}
            final = sc.get("final_score", 100)
            if isinstance(final, (int, float)) and final <= 55:
                reasons.append(f"quality_score veto: {final}")
        except (ValueError, TypeError):
            pass

    return (not reasons, reasons)


def _load_db_index(db_path: str) -> tuple[set, list]:
    """Trả (dup_keys, norm_texts) của toàn kho để chống trùng (khóa bất biến thứ tự)."""

    keys: set = set()
    texts: list = []
    con = sqlite3.connect(db_path)
    try:
        for content, options_json in con.execute("SELECT content, options FROM questions"):
            try:
                import json as _json

                opts = _json.loads(options_json)
            except ValueError:
                opts = []
            k = canonical_key(content, opts if isinstance(opts, list) else [])
            keys.add(k)
            texts.append(k)
    finally:
        con.close()
    return keys, texts


def ensure_textbook_chapter(db_path: str, textbook: str, chapter_code: str) -> tuple[int, int]:
    """Tìm/tạo textbook (theo tên) + chapter (theo code). Trả (textbook_id, chapter_id)."""
    con = sqlite3.connect(db_path)
    try:
        row = con.execute("SELECT id FROM textbooks WHERE name=?", (textbook,)).fetchone()
        if row:
            tid = int(row[0])
        else:
            cur = con.execute("INSERT INTO textbooks(name) VALUES(?)", (textbook,))
            tid = int(cur.lastrowid or 0)
        row = con.execute(
            "SELECT id FROM chapters WHERE textbook_id=? AND code=?", (tid, chapter_code)
        ).fetchone()
        if row:
            ch_id = int(row[0])
        else:
            cur = con.execute(
                "INSERT INTO chapters(textbook_id, code) VALUES(?, ?)", (tid, chapter_code)
            )
            ch_id = int(cur.lastrowid or 0)
        con.commit()
        return int(tid), int(ch_id)
    finally:
        con.close()


def backup_db(db_path: str) -> str:
    if not os.path.isfile(db_path):
        raise FileNotFoundError(f"không thấy CSDL: {db_path}")
    bdir = os.path.join(os.path.dirname(db_path), "backup")
    os.makedirs(bdir, exist_ok=True)
    target = os.path.join(bdir, f"pre_n2v2_{dt.datetime.now():%Y%m%d-%H%M%S}.db")
    shutil.copy2(db_path, target)
    if os.path.getsize(target) != os.path.getsize(db_path):
        raise RuntimeError("backup không khớp kích thước")
    return target


def _point_db(db_path: str) -> None:
    """Gán DB_PATH cho mọi bản runtime đã nạp (bài học R3a)."""
    for m in list(sys.modules.values()):
        f = getattr(m, "__file__", "") or ""
        if os.path.basename(f) == "runtime.py" and hasattr(m, "DB_PATH"):
            setattr(m, "DB_PATH", db_path)


def run(
    out_dir: str | Path,
    db_path: str | None,
    textbook: str,
    chapter_code: str,
    *,
    apply: bool = False,
) -> dict:
    """QC toàn bộ 02_cleaned_json/ rồi (tùy chọn) nạp vào qbank.db.

    Trả dict: {mode, rows, accepted, review, inserted, backup, ...}.
    """
    rows = load_cleaned(out_dir)
    db_keys: set | None = None
    db_texts: list | None = None
    if db_path and os.path.isfile(db_path):
        try:
            db_keys, db_texts = _load_db_index(db_path)
        except sqlite3.Error:
            db_keys, db_texts = set(), []

    try:
        from ptc_client import balance_batch_answers as _balance  # type: ignore

        balance_fn = _balance
    except ImportError:
        balance_fn = None

    accepted: list[tuple[dict, dict]] = []
    review: list[dict] = []
    batch_keys: set = set()
    batch_texts: list = []
    for r in rows:
        # chapter_id tạm 0 để QC (clean_question cần chương thật → check ở apply).
        payload = build_payload(r, chapter_id=0)
        ok, why = qc_one(
            r, payload, db_keys=db_keys, batch_keys=batch_keys,
            db_texts=db_texts, batch_texts=batch_texts,
        )
        if not ok:
            review.append({"task": r.get("task"), "question": str(r.get("question"))[:80],
                           "reasons": why, "sources": r.get("sources")})
            continue
        batch_keys.add(canonical_key(payload["content"], payload["options"]))
        batch_texts.append(canonical_key(payload["content"], payload["options"]))
        accepted.append((r, payload))

    # Cân bằng đáp án (khóa np-sapxep) cho lô đạt.
    payloads = [p for _, p in accepted]
    if balance_fn is not None and payloads:
        try:
            payloads = balance_fn(payloads, lock_tasks=LOCK_TASKS)
        except TypeError:
            payloads = balance_fn(payloads)
    accepted = [(accepted[i][0], payloads[i]) for i in range(len(payloads))]

    res: dict = {"mode": "apply" if apply else "dry-run", "rows": len(rows),
                 "accepted": len(accepted), "review": len(review),
                 "review_detail": review[:50], "inserted": [], "backup": None}
    if not apply:
        return res
    if not db_path or not os.path.isfile(db_path):
        raise FileNotFoundError(f"không thấy CSDL: {db_path}")
    if not accepted:
        # Không có hàng đạt → không backup/tạo chương/insert, trả dry thông tin.
        res.update(mode="apply (không có gì để nạp)", failed=0, failed_detail=[])
        return res
    backup = backup_db(db_path)
    _, ch_id = ensure_textbook_chapter(db_path, textbook, chapter_code)
    _point_db(db_path)
    import app as _app  # type: ignore  # noqa: E402
    import validation as _validation  # type: ignore  # noqa: E402

    _point_db(db_path)  # đặt SAU mọi import (app có thể reset runtime)
    ids: list[int] = []
    failed: list[dict] = []
    for r, p in accepted:
        p = dict(p)
        p["chapter_id"] = ch_id
        try:
            clean = _validation.clean_question(p)
        except ValueError as e:
            failed.append({"question": str(r.get("question"))[:80], "reasons": [f"clean_question: {e}"]})
            continue
        ids.append(_app.insert_q(clean))
    res.update(backup=backup, chapter=ch_id, inserted=ids,
               failed=len(failed), failed_detail=failed[:20],
               review_detail=(review + failed)[:50], review=len(review) + len(failed))
    return res
