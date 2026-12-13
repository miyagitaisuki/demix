"""Kiểm thử chức năng phòng thi QR, check-in, đề riêng, đá phiên cũ và chống gian lận 1-2-3-4."""
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from http.server import HTTPServer

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import app  # noqa: E402
import tunnel  # noqa: E402
import db  # noqa: E402
import runtime  # noqa: E402


@pytest.fixture()
def qr_db(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "DB_PATH", str(tmp_path / "qbank.db"))
    monkeypatch.setattr(runtime, "TPL_DIR", str(tmp_path / "tpl"))
    media = tmp_path / "media"
    media.mkdir()
    monkeypatch.setattr(runtime, "MEDIA_DIR", str(media))
    app.init_storage()
    app.q("INSERT INTO courses(name, code) VALUES('Tiếng Nhật 1','TN1')")
    app.q("INSERT INTO textbooks(name, code) VALUES('Minna','MN1')")
    co = app.q("SELECT id FROM courses", fetch=True)[0]["id"]
    tb = app.q("SELECT id FROM textbooks", fetch=True)[0]["id"]
    app.q("INSERT INTO course_textbooks(course_id, textbook_id) VALUES(?,?)", (co, tb))
    app.q("INSERT INTO chapters(textbook_id, code, title) VALUES(?,?,?)", (tb, "B01", "Bài 1"))
    ch = app.q("SELECT id FROM chapters", fetch=True)[0]["id"]

    for i in range(6):
        q = app.clean_question({
            "chapter_id": ch, "qtype": "TN", "bloom": 1,
            "content": f"田中さんは {i+1} 時に（　）へ 行きます。",
            "options": ["学校", "図書館", "病院", "銀行"], "answer": "A", "solution": ""
        })
        q.update(code=f"TN{i+1:03d}", media="[]", passage="", passage_id=None, points=1, clo="", tags="", status="da_duyet")
        app.q(app.INSERT_Q, q)

    qds = app.clean_question({
        "chapter_id": ch, "qtype": "DS", "bloom": 1,
        "content": "次の文は正しいですか。", "options": ["山田さんは 学生です。"], "answer": "Đ", "solution": ""
    })
    qds.update(code="DS001", media="[]", passage="", passage_id=None, points=1, clo="", tags="", status="da_duyet")
    app.q(app.INSERT_Q, qds)

    qdt = app.clean_question({
        "chapter_id": ch, "qtype": "DT", "bloom": 1,
        "content": "木村さんは 日本___ 来ました。", "options": [], "answer": "から", "solution": ""
    })
    qdt.update(code="DT001", media="[]", passage="", passage_id=None, points=1, clo="", tags="", status="da_duyet")
    app.q(app.INSERT_Q, qdt)
    return ch


def _sections(ch):
    return [
        {"title": "Phần 1: TN", "qtype": "TN", "shuffle": True, "matrix": [{"chapter_id": ch, "bloom": 1, "n": 3}], "passages": []},
        {"title": "Phần 2: DS", "qtype": "DS", "shuffle": False, "matrix": [{"chapter_id": ch, "bloom": 1, "n": 1}], "passages": []},
        {"title": "Phần 3: DT", "qtype": "DT", "shuffle": False, "matrix": [{"chapter_id": ch, "bloom": 1, "n": 1}], "passages": []},
    ]


def test_qr_session_checkin_kick_and_grading(qr_db):
    res = app.qr_create_session({
        "title": "Kiểm tra Bài 1",
        "sections": _sections(qr_db),
        "duration_min": 20,
        "allow_unlisted": False,
        "shuffle": True,
        "text": "SV001, Nguyễn Văn A\nSV002, Trần Thị B",
    })
    scode = res["code"]
    sid = res["id"]

    # SV ngoài danh sách bị chặn khi allow_unlisted=False
    with pytest.raises(ValueError):
        app.qr_student_checkin({"session_code": scode, "student_code": "SV999", "student_name": "Lạ"})

    # SV001 & SV002 check-in
    c1 = app.qr_student_checkin({"session_code": scode, "student_code": "sv001"})
    c2 = app.qr_student_checkin({"session_code": scode, "student_code": "SV002"})
    assert c1["student_name"] == "Nguyễn Văn A"
    assert len(c1["questions"]) == 5
    assert all("answer" not in q for q in c1["questions"])  # không lộ đáp án

    # Đề SV001 và SV002 không giống hệt nhau về bộ câu/thứ tự đáp án
    sig1 = [(q["code"], q["options"]) for q in c1["questions"]]
    sig2 = [(q["code"], q["options"]) for q in c2["questions"]]
    assert sig1 != sig2

    # Đăng nhập ở thiết bị thứ 2 -> đá token cũ của SV001
    c1_new = app.qr_student_checkin({"session_code": scode, "student_code": "SV001"})
    assert c1_new["attempt_token"] != c1["attempt_token"]
    with pytest.raises(PermissionError):
        app.qr_student_answer({"session_code": scode, "attempt_token": c1["attempt_token"], "q_index": 1, "value": "A"})

    # SV001 trả lời đúng hết theo snapshot trong DB
    att = app.q("SELECT questions_json FROM student_attempts WHERE session_id=? AND student_code='SV001'", (sid,), True)[0]
    snap = json.loads(att["questions_json"])
    for q in snap:
        app.qr_student_answer({"session_code": scode, "attempt_token": c1_new["attempt_token"],
                               "q_index": q["q_index"], "value": q["answer"]})

    # Vi phạm 2 lần -> trừ 20%
    v1 = app.qr_student_violation({"session_code": scode, "attempt_token": c1_new["attempt_token"], "event_type": "tab_hidden"})
    assert v1["violation_count"] == 1 and v1["penalty_pct"] == 0 and not v1["locked"]
    v2 = app.qr_student_violation({"session_code": scode, "attempt_token": c1_new["attempt_token"], "event_type": "sidebar_resize"})
    assert v2["violation_count"] == 2 and v2["penalty_pct"] == 20 and not v2["locked"]

    sub1 = app.qr_student_submit({"session_code": scode, "attempt_token": c1_new["attempt_token"]})
    assert sub1["submitted"] is True and "final_score" not in sub1  # không lộ điểm cho SV

    # SV002 vi phạm 4 lần -> 0 điểm & tự khóa
    for _ in range(3):
        v = app.qr_student_violation({"session_code": scode, "attempt_token": c2["attempt_token"], "event_type": "window_blur"})
        assert not v["locked"]
    v4 = app.qr_student_violation({"session_code": scode, "attempt_token": c2["attempt_token"], "event_type": "window_blur"})
    assert v4["violation_count"] == 4 and v4["penalty_pct"] == 100 and v4["locked"] is True

    detail = app.qr_get_session_detail(sid)
    by_code = {s["student_code"]: s for s in detail["students"]}
    assert by_code["SV001"]["raw_score"] == 5.0
    assert by_code["SV001"]["final_score"] == 4.0  # trừ 20%
    assert by_code["SV002"]["status"] == "locked_cheat"
    assert by_code["SV002"]["final_score"] == 0.0

    # Xuất CSV/XLSX & lưu thống kê
    csv_bytes, _, _ = app.qr_export_session(sid, "csv")
    assert "SV001" in csv_bytes.decode("utf-8-sig")
    xlsx_bytes, _, _ = app.qr_export_session(sid, "xlsx")
    assert xlsx_bytes[:2] == b"PK"
    stat = app.qr_record_session_stats(sid)
    assert stat["added"] > 0


def test_qr_admin_blocked_for_non_localhost(qr_db, monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), app.Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # giả lập request từ Host LAN (không phải localhost/127.0.0.1)
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/questions", headers={"Host": f"192.168.1.10:{port}"})
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req)
        assert exc.value.code == 403

        # route công khai /thi vẫn mở
        req_pub = urllib.request.Request(f"http://127.0.0.1:{port}/thi", headers={"Host": f"192.168.1.10:{port}"})
        with urllib.request.urlopen(req_pub) as resp:
            assert resp.status == 200

        # giả lập request qua Cloudflare Tunnel cũng bị chặn route admin
        req_cf = urllib.request.Request(f"http://127.0.0.1:{port}/api/qr-sessions", headers={"Host": "abc-123.trycloudflare.com"})
        with pytest.raises(urllib.error.HTTPError) as exc2:
            urllib.request.urlopen(req_cf)
        assert exc2.value.code == 403
    finally:
        srv.shutdown()
        srv.server_close()


def test_qr_tunnel_start_stop(qr_db, monkeypatch):
    res = app.qr_create_session({"title": "Tunnel Test", "sections": _sections(qr_db), "duration_min": 15})
    sid = res["id"]

    class FakeProc:
        def __init__(self):
            self.stdout = iter(["2026-11-18 INF +---+\n", "2026-11-18 INF | https://demo-qbank.trycloudflare.com |\n"])
            self._alive = True

        def poll(self):
            return None if self._alive else 0

        def terminate(self):
            self._alive = False

        def wait(self, timeout=None):
            self._alive = False

    monkeypatch.setattr(tunnel, "ensure_cloudflared", lambda: "cloudflared.exe")
    monkeypatch.setattr(tunnel.subprocess, "Popen", lambda *a, **kw: FakeProc())

    st = app.qr_tunnel_start(sid)
    assert st["running"] is True
    assert st["url"] == "https://demo-qbank.trycloudflare.com"
    detail = app.qr_get_session_detail(sid)
    assert detail["session"]["tunnel_url"] == "https://demo-qbank.trycloudflare.com"

    st2 = app.qr_tunnel_stop(sid)
    assert st2["running"] is False
    detail2 = app.qr_get_session_detail(sid)
    assert detail2["session"]["tunnel_url"] == ""


def test_qr_create_session_quick_mode(qr_db):
    res = app.qr_create_session({
        "title": "Quick Multi-Part",
        "quick": [
            {"title": "Phần TN", "chapter_ids": [qr_db], "num_questions": 3, "qtype": "TN"},
            {"title": "Phần DS", "chapter_ids": [qr_db], "num_questions": 1, "qtype": "DS"},
            {"title": "Phần DT", "chapter_ids": [qr_db], "num_questions": 1, "qtype": "DT"},
        ],
        "duration_min": 10,
    })
    c = app.qr_student_checkin({"session_code": res["code"], "student_code": "SV100", "student_name": "Test"})
    assert len(c["questions"]) == 5
    assert [q["section_title"] for q in c["questions"]] == ["Phần TN", "Phần TN", "Phần TN", "Phần DS", "Phần DT"]


def test_qr_batch_answer_and_submit_merge(qr_db):
    res = app.qr_create_session({
        "title": "Batch Sync", "sections": _sections(qr_db), "duration_min": 15, "shuffle": False
    })
    scode = res["code"]
    sid = res["id"]
    c = app.qr_student_checkin({"session_code": scode, "student_code": "SV200", "student_name": "Batch"})
    tok = c["attempt_token"]
    att = app.q("SELECT questions_json FROM student_attempts WHERE session_id=? AND student_code='SV200'", (sid,), True)[0]
    snap = json.loads(att["questions_json"])

    # Gửi batch 3 câu đầu qua /api/test/answer
    first_three = {str(q["q_index"]): q["answer"] for q in snap[:3]}
    ans_res = app.qr_student_answer({"session_code": scode, "attempt_token": tok, "answers": first_three})
    assert ans_res["ok"] is True and ans_res["submitted"] is False and ans_res["remaining_sec"] > 0

    # Gửi 2 câu cuối kèm lúc submit (mô phỏng offline queue xả khi nộp bài)
    last_two = {str(q["q_index"]): q["answer"] for q in snap[3:]}
    sub = app.qr_student_submit({"session_code": scode, "attempt_token": tok, "answers": last_two})
    assert sub["submitted"] is True

    detail = app.qr_get_session_detail(sid)
    st = [s for s in detail["students"] if s["student_code"] == "SV200"][0]
    assert st["final_score"] == 5.0


def test_qr_show_result_modes(qr_db):
    res = app.qr_create_session({
        "title": "Practice Detail", "sections": _sections(qr_db),
        "duration_min": 10, "shuffle": False, "show_result": "detail",
    })
    scode = res["code"]
    sid = res["id"]
    c = app.qr_student_checkin({"session_code": scode, "student_code": "SV300", "student_name": "Luyện tập"})
    att = app.q("SELECT questions_json FROM student_attempts WHERE session_id=? AND student_code='SV300'", (sid,), True)[0]
    snap = json.loads(att["questions_json"])
    answers = {str(q["q_index"]): q["answer"] for q in snap}
    sub = app.qr_student_submit({"session_code": scode, "attempt_token": c["attempt_token"], "answers": answers})
    assert sub["submitted"] is True
    assert sub["final_score"] == 5.0 and sub["max_score"] == 5.0
    assert len(sub["review"]) == 5 and all(r["is_correct"] for r in sub["review"])


def test_qr_lobby_proctor_actions_and_summary(qr_db):
    res = app.qr_create_session({
        "title": "Lobby Class", "sections": _sections(qr_db),
        "duration_min": 15, "use_lobby": True,
    })
    sid = res["id"]
    scode = res["code"]

    # SV vào phòng chờ trước khi GV bấm Bắt đầu
    w1 = app.qr_student_checkin({"session_code": scode, "student_code": "SV401", "student_name": "An"})
    assert w1["waiting"] is True
    assert "questions" not in w1

    # GV bấm Bắt đầu làm bài -> SV poll checkin nhận được đề
    app.qr_update_session(sid, {"status": "open"})
    c1 = app.qr_student_checkin({"session_code": scode, "student_code": "SV401"})
    assert c1["waiting"] is False and len(c1["questions"]) == 5

    # SV bị khóa vì vi phạm 4 lần -> GV Reset VP mở khóa lại & cộng 5 phút
    for _ in range(4):
        app.qr_student_violation({"session_code": scode, "attempt_token": c1["attempt_token"], "event_type": "blur"})
    assert app.qr_get_session_detail(sid)["students"][0]["status"] == "locked_cheat"

    app.qr_attempt_action(sid, {"student_code": "SV401", "action": "reset_viol"})
    st = app.qr_get_session_detail(sid)["students"][0]
    assert st["status"] == "doing" and st["violation_count"] == 0

    t_res = app.qr_attempt_action(sid, {"student_code": "SV401", "action": "add_time", "minutes": 5})
    assert t_res["ok"] is True

    # GV ép thu bài toàn phòng & kiểm tra summary thống kê nhanh
    f_res = app.qr_force_submit_all(sid)
    assert f_res["submitted_count"] == 1
    detail = app.qr_get_session_detail(sid)
    assert detail["session"]["status"] == "closed"
    assert detail["summary"]["submitted_total"] == 1
    assert len(detail["summary"]["hardest_questions"]) == 5


def test_qr_name_only_checkin_and_soft_cheat(qr_db):
    res = app.qr_create_session({
        "title": "Name Only Soft", "sections": _sections(qr_db),
        "duration_min": 15, "strict_cheat": False, "blur_grace_sec": 5, "shuffle": False,
    })
    scode = res["code"]
    sid = res["id"]

    # Check-in chỉ cần nhập Họ tên (không truyền student_code)
    c = app.qr_student_checkin({"session_code": scode, "student_name": "Nguyễn Thị Minh"})
    assert c["student_code"] == "NGUYEN THI MINH"
    assert c["student_name"] == "Nguyễn Thị Minh"
    assert c["blur_grace_sec"] == 5

    # Sinh viên lỡ F5 nhập lại không dấu vẫn khớp đúng attempt
    c2 = app.qr_student_checkin({"session_code": scode, "student_name": "nguyen thi minh"})
    assert c2["student_code"] == "NGUYEN THI MINH"

    # Vi phạm 5 lần khi strict_cheat=False -> không khóa, không trừ điểm
    for _ in range(5):
        v = app.qr_student_violation({"session_code": scode, "attempt_token": c2["attempt_token"], "event_type": "blur"})
        assert v["locked"] is False and v["penalty_pct"] == 0 and v["strict_cheat"] is False

    att = app.q("SELECT questions_json FROM student_attempts WHERE session_id=?", (sid,), True)[0]
    answers = {str(q["q_index"]): q["answer"] for q in json.loads(att["questions_json"])}
    app.qr_student_submit({"session_code": scode, "attempt_token": c2["attempt_token"], "answers": answers})
    st = app.qr_get_session_detail(sid)["students"][0]
    assert st["status"] == "submitted" and st["final_score"] == 5.0 and st["penalty_pct"] == 0
