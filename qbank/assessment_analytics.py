"""Difficulty Calibration (Rasch/3PL Guessing) & User Feedback Loop cho QBank (Đã vá Lỗ hổng 3).

Cải tiến chuyên sâu:
1. Cold-start & cỡ mẫu tối thiểu (``min_n_rasch=30``): gắn ``calibration_status``
   (``"cold_start"`` / ``"provisional"`` / ``"calibrated"``), khóa kích hoạt tự động
   ``needs_review`` và ``weak_distractors`` khi chưa đủ mẫu thống kê.
2. Hiệu chỉnh xác suất đoán mò (Guessing parameter ``c=0.25``): tính ``adjusted_correct_rate``
   và ``adjusted_difficulty``.
3. Ma trận 2 chiều ``audio_replays`` x ``discrimination``:
   - ``avg_replays >= 2.5`` + ``discrimination >= 0.20`` -> ``"good_challenge_audio"`` (không báo lỗi TTS).
   - ``avg_replays >= 2.5`` + (``discrimination < 0.05`` hoặc ``flag_rate >= 0.15``) -> ``"tts_pronunciation_suspect"``
     (hạ ``audio_quality_score`` và bật ``trigger_auto_heal = True``).
4. Đồng bộ trực tiếp từ phòng thi QR (``ingest_qr_session``) có chống nạp trùng lũy đẳng.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import json
import math
from pathlib import Path
import re
import sqlite3
from typing import Any

import numpy as np

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "assessment_platform.db"
DEFAULT_QBANK_DB_PATH = Path(__file__).resolve().parent / "data" / "qbank.db"


def _norm_ds_char(ch: str) -> str:
    c = ch.upper()
    if c in ("Đ", "D", "O", "T", "1"):
        return "D"
    if c in ("S", "X", "F", "0"):
        return "S"
    return "_"


def _grade_qr_item(item: dict[str, Any], ans_given: Any) -> bool:
    qtype = str(item.get("qtype") or "TN").upper()
    correct_ans = str(item.get("answer") or "")
    given = str(ans_given or "").strip()
    if not given:
        return False
    if qtype == "TN":
        return given.upper() == correct_ans.strip().upper()
    if qtype == "DS":
        n_sub = max(1, len(item.get("options") or []))
        g_str = "".join(_norm_ds_char(c) for c in given)
        c_str = "".join(_norm_ds_char(c) for c in correct_ans)
        return len(g_str) == n_sub and g_str == c_str
    if qtype == "DT":
        accepted = [re.sub(r"\s+", " ", x).strip().lower() for x in re.split(r"\s*[|/]\s*", correct_ans) if x.strip()]
        return re.sub(r"\s+", " ", given).strip().lower() in accepted
    return False


class AssessmentAnalytics:
    """Thu thập User Events, hiệu chuẩn độ khó (Rasch + Guessing) và Feedback Loop."""

    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path))

    def _init_db(self) -> None:
        with self._connect() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS user_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    question_id INTEGER NOT NULL,
                    selected_option TEXT,
                    correct INTEGER NOT NULL,
                    time_spent_s REAL DEFAULT 0,
                    audio_replays INTEGER DEFAULT 0,
                    flagged INTEGER DEFAULT 0,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            con.execute("CREATE INDEX IF NOT EXISTS idx_ue_qid ON user_events(question_id)")
            con.execute("CREATE INDEX IF NOT EXISTS idx_ue_uid ON user_events(user_id)")
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS ingested_qr_attempts (
                    attempt_id INTEGER PRIMARY KEY,
                    session_id INTEGER NOT NULL,
                    ingested_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS question_calibration (
                    question_id INTEGER PRIMARY KEY,
                    attempts INTEGER NOT NULL,
                    calibration_status TEXT NOT NULL DEFAULT 'cold_start',
                    correct_rate REAL NOT NULL,
                    adjusted_correct_rate REAL NOT NULL DEFAULT 0,
                    avg_time_s REAL NOT NULL,
                    flags INTEGER NOT NULL,
                    avg_audio_replays REAL NOT NULL,
                    empirical_difficulty REAL NOT NULL,
                    adjusted_difficulty REAL NOT NULL DEFAULT 0,
                    rasch_b REAL,
                    discrimination REAL,
                    audio_quality_score INTEGER,
                    audio_signal_type TEXT DEFAULT 'normal',
                    trigger_auto_heal INTEGER NOT NULL DEFAULT 0,
                    needs_review INTEGER NOT NULL DEFAULT 0,
                    review_reasons_json TEXT,
                    distractor_stats_json TEXT,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            cols = {r[1] for r in con.execute("PRAGMA table_info(question_calibration)").fetchall()}
            for col_def in (
                ("calibration_status", "TEXT NOT NULL DEFAULT 'cold_start'"),
                ("adjusted_correct_rate", "REAL NOT NULL DEFAULT 0"),
                ("adjusted_difficulty", "REAL NOT NULL DEFAULT 0"),
                ("audio_signal_type", "TEXT DEFAULT 'normal'"),
                ("trigger_auto_heal", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if col_def[0] not in cols:
                    con.execute(f"ALTER TABLE question_calibration ADD COLUMN {col_def[0]} {col_def[1]}")

    def record_events(self, events: list[dict[str, Any]]) -> int:
        """Ghi nhận một lô sự kiện làm bài của học viên."""
        with self._connect() as con:
            for ev in events:
                con.execute(
                    """
                    INSERT INTO user_events (
                        user_id, question_id, selected_option, correct, time_spent_s, audio_replays, flagged
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(ev["user_id"]),
                        int(ev["question_id"]),
                        ev.get("selected_option"),
                        1 if ev.get("correct") else 0,
                        float(ev.get("time_spent_s") or 0.0),
                        int(ev.get("audio_replays") or 0),
                        1 if ev.get("flagged") else 0,
                    ),
                )
        return len(events)

    def calibrate_all(
        self,
        *,
        min_attempts_for_review: int = 30,
        min_n_rasch: int = 30,
        guessing_c: float = 0.25,
    ) -> list[dict[str, Any]]:
        """Hiệu chuẩn độ khó Rasch, hệ số đoán mò, độ phân biệt và ma trận 2 chiều audio_replays."""
        with self._connect() as con:
            rows = con.execute(
                "SELECT user_id, question_id, selected_option, correct, time_spent_s, audio_replays, flagged FROM user_events"
            ).fetchall()

        if not rows:
            return []

        by_q: dict[int, list[tuple[str, str | None, int, float, int, int]]] = defaultdict(list)
        by_u: dict[str, list[int]] = defaultdict(list)
        for uid, qid, sel, cor, ts, rep, flg in rows:
            by_q[int(qid)].append((str(uid), sel, int(cor), float(ts), int(rep), int(flg)))
            by_u[str(uid)].append(int(cor))

        # Ước lượng năng lực user & độ khó Rasch 1PL (Joint MLE 15 vòng lặp)
        user_theta: dict[str, float] = {}
        for uid, cs in by_u.items():
            p = min(0.95, max(0.05, sum(cs) / len(cs)))
            user_theta[uid] = math.log(p / (1.0 - p))

        q_b: dict[int, float] = {}
        for qid, evs in by_q.items():
            p = min(0.95, max(0.05, sum(e[2] for e in evs) / len(evs)))
            q_b[qid] = -math.log(p / (1.0 - p))

        for _ in range(15):
            for qid, evs in by_q.items():
                b = q_b[qid]
                grad = 0.0
                hess = 0.0
                for uid, _, cor, *_ in evs:
                    p = 1.0 / (1.0 + math.exp(-(user_theta[uid] - b)))
                    grad += -(cor - p)
                    hess += p * (1.0 - p)
                if hess > 1e-6:
                    q_b[qid] = max(-4.0, min(4.0, b + grad / hess))
            mean_b = sum(q_b.values()) / len(q_b)
            for qid in q_b:
                q_b[qid] -= mean_b
            for uid in user_theta:
                th = user_theta[uid]
                u_evs = [(q_b[int(qid)], int(cor)) for u, qid, _, cor, *_ in rows if u == uid]
                grad = 0.0
                hess = 0.0
                for b, cor in u_evs:
                    p = 1.0 / (1.0 + math.exp(-(th - b)))
                    grad += (cor - p)
                    hess += p * (1.0 - p)
                if hess > 1e-6:
                    user_theta[uid] = max(-4.0, min(4.0, th + grad / hess))

        user_mean_score = {uid: sum(cs) / len(cs) for uid, cs in by_u.items()}
        c_floor = max(0.0, min(0.5, float(guessing_c)))

        results: list[dict[str, Any]] = []
        with self._connect() as con:
            for qid, evs in sorted(by_q.items()):
                n = len(evs)
                if n < 10:
                    cal_status = "cold_start"
                elif n < min_n_rasch:
                    cal_status = "provisional"
                else:
                    cal_status = "calibrated"

                correct_rate = sum(e[2] for e in evs) / n
                adj_correct_rate = max(0.0, (correct_rate - c_floor) / (1.0 - c_floor)) if c_floor < 1.0 else 0.0
                avg_time = sum(e[3] for e in evs) / n
                flags = sum(e[5] for e in evs)
                flag_rate = flags / n
                avg_replays = sum(e[4] for e in evs) / n
                emp_diff = 1.0 - correct_rate
                adj_diff = 1.0 - adj_correct_rate

                x = np.array([e[2] for e in evs], dtype=float)
                y = np.array([user_mean_score[e[0]] for e in evs], dtype=float)
                if n >= 5 and np.std(x) > 1e-9 and np.std(y) > 1e-9:
                    disc = float(np.corrcoef(x, y)[0, 1])
                else:
                    disc = 0.0

                opt_counts: dict[str, int] = defaultdict(int)
                for _, sel, *_ in evs:
                    if sel:
                        opt_counts[str(sel).upper()] += 1
                opt_dist = {k: round(v / n, 4) for k, v in sorted(opt_counts.items())}
                # Chỉ báo distractor yếu khi cỡ mẫu đủ lớn (tránh báo động giả ở n=15..20)
                min_n_dist = max(30, min_n_rasch)
                weak_distractors = [k for k, r in opt_dist.items() if n >= min_n_dist and r < 0.03]

                # Ma trận 2 chiều audio_replays x discrimination
                audio_signal = "normal"
                trigger_auto_heal = False
                if avg_replays >= 2.5:
                    if disc >= 0.20 and flag_rate < 0.15:
                        audio_signal = "good_challenge_audio"
                        audio_score = max(80, round(100 - max(0.0, avg_replays - 2.0) * 6))
                    elif disc < 0.05 or flag_rate >= 0.15:
                        audio_signal = "tts_pronunciation_suspect"
                        trigger_auto_heal = True
                        audio_score = max(0, round(100 - max(0.0, avg_replays - 1.0) * 22))
                    else:
                        audio_signal = "high_replay_neutral"
                        audio_score = max(50, round(100 - max(0.0, avg_replays - 1.0) * 12))
                else:
                    audio_score = max(0, round(100 - max(0.0, avg_replays - 1.0) * 15))

                reasons: list[str] = []
                # Khóa kích hoạt tự động bằng thống kê khi chưa đủ ngưỡng min_attempts_for_review
                if n >= min_attempts_for_review:
                    if correct_rate < 0.15:
                        reasons.append(f"correct_rate quá thấp ({correct_rate:.0%})")
                    if flag_rate >= 0.15:
                        reasons.append(f"tỷ lệ báo lỗi cao ({flags}/{n})")
                    if disc < 0.0:
                        reasons.append(f"độ phân biệt âm (discrimination={disc:.2f})")
                    if trigger_auto_heal:
                        reasons.append(
                            f"audio nghe lại nhiều ({avg_replays:.1f}x) kèm phân biệt thấp/flag cao -> ưu tiên auto_heal_readings()"
                        )
                    if weak_distractors:
                        reasons.append(f"distractor kém (<3% chọn ở n={n}): {weak_distractors}")
                else:
                    # Ở giai đoạn provisional/cold_start chỉ bật review nếu nhiều học viên chủ động bấm cờ báo lỗi
                    if flags >= 3 and flag_rate >= 0.25:
                        reasons.append(f"nhiều báo lỗi trực tiếp trong giai đoạn {cal_status} ({flags}/{n})")
                        if trigger_auto_heal:
                            reasons.append("nghi lỗi phát âm TTS -> ưu tiên auto_heal_readings()")

                needs_review = bool(reasons)
                entry = {
                    "question_id": qid,
                    "attempts": n,
                    "calibration_status": cal_status,
                    "correct_rate": round(correct_rate, 4),
                    "adjusted_correct_rate": round(adj_correct_rate, 4),
                    "avg_time_s": round(avg_time, 2),
                    "flags": flags,
                    "avg_audio_replays": round(avg_replays, 2),
                    "empirical_difficulty": round(emp_diff, 4),
                    "adjusted_difficulty": round(adj_diff, 4),
                    "rasch_b": round(q_b[qid], 4),
                    "discrimination": round(disc, 4),
                    "audio_quality_score": audio_score,
                    "audio_signal_type": audio_signal,
                    "trigger_auto_heal": trigger_auto_heal,
                    "needs_review": needs_review,
                    "review_reasons": reasons,
                    "distractor_stats": {"distribution": opt_dist, "weak_distractors": weak_distractors},
                }
                results.append(entry)

                con.execute(
                    """
                    INSERT INTO question_calibration (
                        question_id, attempts, calibration_status, correct_rate, adjusted_correct_rate,
                        avg_time_s, flags, avg_audio_replays, empirical_difficulty, adjusted_difficulty,
                        rasch_b, discrimination, audio_quality_score, audio_signal_type,
                        trigger_auto_heal, needs_review, review_reasons_json, distractor_stats_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(question_id) DO UPDATE SET
                        attempts=excluded.attempts,
                        calibration_status=excluded.calibration_status,
                        correct_rate=excluded.correct_rate,
                        adjusted_correct_rate=excluded.adjusted_correct_rate,
                        avg_time_s=excluded.avg_time_s,
                        flags=excluded.flags,
                        avg_audio_replays=excluded.avg_audio_replays,
                        empirical_difficulty=excluded.empirical_difficulty,
                        adjusted_difficulty=excluded.adjusted_difficulty,
                        rasch_b=excluded.rasch_b,
                        discrimination=excluded.discrimination,
                        audio_quality_score=excluded.audio_quality_score,
                        audio_signal_type=excluded.audio_signal_type,
                        trigger_auto_heal=excluded.trigger_auto_heal,
                        needs_review=excluded.needs_review,
                        review_reasons_json=excluded.review_reasons_json,
                        distractor_stats_json=excluded.distractor_stats_json,
                        updated_at=CURRENT_TIMESTAMP
                    """,
                    (
                        qid, n, cal_status, entry["correct_rate"], entry["adjusted_correct_rate"],
                        entry["avg_time_s"], flags, entry["avg_audio_replays"],
                        entry["empirical_difficulty"], entry["adjusted_difficulty"],
                        entry["rasch_b"], entry["discrimination"], audio_score, audio_signal,
                        1 if trigger_auto_heal else 0, 1 if needs_review else 0,
                        json.dumps(reasons, ensure_ascii=False),
                        json.dumps(entry["distractor_stats"], ensure_ascii=False),
                    ),
                )
        return results

    def ingest_qr_session(
        self,
        session_id: int,
        *,
        qbank_db_path: str | Path = DEFAULT_QBANK_DB_PATH,
        min_attempts_for_review: int = 30,
    ) -> dict[str, Any]:
        """Đọc bài nộp của phòng thi QR từ ``qbank.db`` (chỉ đọc), ghi vào ``user_events`` và chạy hiệu chuẩn."""
        qdb = Path(qbank_db_path)
        if not qdb.is_file():
            raise FileNotFoundError(f"Không tìm thấy qbank.db: {qdb}")

        with self._connect() as con:
            already = {
                r[0]
                for r in con.execute(
                    "SELECT attempt_id FROM ingested_qr_attempts WHERE session_id=?", (int(session_id),)
                ).fetchall()
            }

        with sqlite3.connect(str(qdb)) as con:
            con.row_factory = sqlite3.Row
            cols = {r[1] for r in con.execute("PRAGMA table_info(student_attempts)").fetchall()}
            has_tele = "telemetry_json" in cols
            sel_tele = ", telemetry_json" if has_tele else ""
            rows = con.execute(
                f"SELECT id, student_code, questions_json, answers_json, started_at, submitted_at{sel_tele} "
                f"FROM student_attempts WHERE session_id=? AND status IN ('submitted', 'locked_cheat')",
                (int(session_id),),
            ).fetchall()

        new_events: list[dict[str, Any]] = []
        new_attempt_ids: list[int] = []
        for att in rows:
            aid = int(att["id"])
            if aid in already:
                continue
            qs = json.loads(att["questions_json"] or "[]")
            ans = json.loads(att["answers_json"] or "{}")
            tele = json.loads((att["telemetry_json"] if has_tele else "{}") or "{}")
            replays_map = tele.get("audio_replays") if isinstance(tele.get("audio_replays"), dict) else {}
            flagged_set = {str(x) for x in (tele.get("flagged") or [])}

            total_sec = 0.0
            try:
                if att["started_at"] and att["submitted_at"]:
                    t0 = datetime.fromisoformat(str(att["started_at"]))
                    t1 = datetime.fromisoformat(str(att["submitted_at"]))
                    total_sec = max(0.0, (t1 - t0).total_seconds())
            except Exception:
                total_sec = 0.0
            per_q_sec = round(total_sec / max(1, len(qs)), 2)

            for item in qs:
                if str(item.get("qtype") or "").upper() == "TL" or not item.get("id"):
                    continue
                qi = str(item.get("q_index"))
                given = ans.get(qi, "")
                is_ok = _grade_qr_item(item, given)
                new_events.append({
                    "user_id": f"qr_{session_id}_{att['student_code']}",
                    "question_id": int(item["id"]),
                    "selected_option": str(given or "").strip().upper()[:10] or None,
                    "correct": is_ok,
                    "time_spent_s": per_q_sec,
                    "audio_replays": int(replays_map.get(qi) or 0),
                    "flagged": qi in flagged_set,
                })
            new_attempt_ids.append(aid)

        if new_events:
            self.record_events(new_events)
        if new_attempt_ids:
            with self._connect() as con:
                for aid in new_attempt_ids:
                    con.execute(
                        "INSERT OR IGNORE INTO ingested_qr_attempts(attempt_id, session_id) VALUES (?, ?)",
                        (aid, int(session_id)),
                    )

        cal = self.calibrate_all(min_attempts_for_review=min_attempts_for_review)
        needs_rev = [r for r in cal if r["needs_review"]]
        return {
            "session_id": int(session_id),
            "attempts_ingested": len(new_attempt_ids),
            "events_recorded": len(new_events),
            "calibrated_questions": len(cal),
            "needs_review_count": len(needs_rev),
            "needs_review": needs_rev,
        }
