"""Cầu nối PTC giữa textts và QBank cho bài nghe JLPT.

Tự động chuyển đổi cú pháp furigana ``{漢字|かな}`` (QBank) <-> ``漢字{かな}`` (textts),
áp dụng bộ vai chuẩn JLPT (``[0] ぎんが``, ``[1] まい``, ``[2] にせ``), kiểm tra kịch bản,
tạo MP3 bằng AivisSpeech (``auto_qc=True``), lưu câu hỏi ``status="nhap"`` vào QBank và gắn audio/ảnh.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

_QBANK_DIR = Path(__file__).resolve().parent
_TEXTTS_TOOLS_DIR = Path(os.environ.get("TEXTTS_TOOLS_DIR") or r"d:\AI\ttts\textts\ai_tools")

for _p in (str(_QBANK_DIR), str(_TEXTTS_TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from ptc_client import QBankClient, audit_question_rules  # noqa: E402

# Hỗ trợ import TexttsClient kể cả khi 2 file cùng tên ptc_client
import importlib.util as _ilu  # noqa: E402


def _load_textts_client_cls():
    cached = sys.modules.get("textts_ptc_client")
    if cached is not None and hasattr(cached, "TexttsClient"):
        return cached.TexttsClient
    spec = _ilu.spec_from_file_location("textts_ptc_client", _TEXTTS_TOOLS_DIR / "ptc_client.py")
    if spec is None or spec.loader is None:
        raise ImportError(f"Không tìm thấy {_TEXTTS_TOOLS_DIR / 'ptc_client.py'}")
    mod = _ilu.module_from_spec(spec)
    sys.modules["textts_ptc_client"] = mod
    spec.loader.exec_module(mod)
    return mod.TexttsClient


DEFAULT_JLPT_ROLES: dict[str, dict[str, str]] = {
    "0": {"voice": "38453056", "name": "ぎんが"},
    "1": {"voice": "1431611904", "name": "まい"},
    "2": {"voice": "1937616896", "name": "にせ"},
}

_RE_QBANK_RUBY = re.compile(r"\{([^{}|]+)\|([^{}|]+)\}")
_RE_TEXTTS_RUBY = re.compile(r"([\u4E00-\u9FFF々ヶ]+)\{([^{}|]+)\}")
_RE_ROLE_LINE = re.compile(r"^\[(\d+)\]\s(.*)$")
_JP_CHAR = r"[\u3041-\u3096\u30A1-\u30FA\u30FC\u4E00-\u9FFF]"
_RE_JP_SPACE = re.compile(rf"({_JP_CHAR})([ \u3000]+)({_JP_CHAR})")


def qbank_ruby_to_textts(text: str) -> str:
    """Đổi ``{漢字|かな}`` (QBank) sang ``漢字{かな}`` (textts)."""
    return _RE_QBANK_RUBY.sub(r"\1{\2}", text)


def textts_ruby_to_qbank(text: str) -> str:
    """Đổi ``漢字{かな}`` (textts) sang ``{漢字|かな}`` (QBank)."""
    return _RE_TEXTTS_RUBY.sub(r"{\1|\2}", text)


def validate_listening_item(item: dict[str, Any]) -> list[str]:
    """Kiểm tra tiền kì (pre-flight) quy chuẩn câu nghe JLPT trước khi gọi TTS."""
    errors: list[str] = []
    task = str(item.get("task") or "").strip()
    opts = item.get("options") or []
    ans = str(item.get("answer") or "").strip().upper()
    if task == "nghe-sokuji":
        if len(opts) != 3:
            errors.append(f"task='nghe-sokuji' bắt buộc đúng 3 lựa chọn (hiện có {len(opts)})")
        if ans not in ("A", "B", "C"):
            errors.append(f"task='nghe-sokuji' phải có answer thuộc A/B/C (nhận {ans!r})")
    elif task.startswith("nghe-"):
        if len(opts) != 4:
            errors.append(f"task={task!r} bắt buộc đúng 4 lựa chọn (hiện có {len(opts)})")
        if ans not in ("A", "B", "C", "D"):
            errors.append(f"task={task!r} phải có answer thuộc A/B/C/D (nhận {ans!r})")

    raw_script = str(item.get("script") or "").strip()
    if not raw_script:
        errors.append("Thiếu 'script' để tạo audio")
        return errors

    lines = [ln.strip() for ln in raw_script.splitlines() if ln.strip()]
    non_pause = [ln for ln in lines if not ln.startswith("[pause=")]
    if not non_pause or not non_pause[0].startswith("[0] "):
        errors.append("Dòng thoại đầu tiên của script bắt buộc phải là vai dẫn '[0] '")

    for idx, ln in enumerate(non_pause, 1):
        m = _RE_ROLE_LINE.match(ln)
        if not m:
            errors.append(f"Dòng thoại {idx} thiếu thẻ vai '[N] ': {ln[:40]!r}")
            continue
        body_no_ruby = _RE_TEXTTS_RUBY.sub(r"\1", _RE_QBANK_RUBY.sub(r"\1", m.group(2)))
        if "\u3000" in body_no_ruby or _RE_JP_SPACE.search(body_no_ruby):
            errors.append(f"Dòng thoại {idx} chứa dấu cách tách từ tiếng Nhật: {ln[:40]!r}")

    return errors


def create_listening_question(
    item: dict[str, Any],
    *,
    qb: QBankClient | None = None,
    tts: Any = None,
    check_script: bool = True,
    check_duplicates: bool = False,
    auto_qc: bool = True,
    auto_heal: bool = True,
) -> dict[str, Any]:
    """Tạo trọn vẹn 1 câu nghe JLPT: pre-flight -> textts audio (AivisSpeech) -> QBank question -> attach_audio/image."""
    qb = qb or QBankClient()
    if tts is None:
        TexttsClient = _load_textts_client_cls()
        tts = TexttsClient()

    preflight_errors = validate_listening_item(item)
    if preflight_errors:
        raise ValueError(f"Câu nghe không đạt pre-flight JLPT: {preflight_errors}")

    raw_script = str(item.get("script") or "").strip()
    tts_script = qbank_ruby_to_textts(raw_script)

    # Chuẩn bị transcript cho QBank nếu người gọi chưa truyền riêng
    transcript = str(item.get("transcript") or "").strip()
    if not transcript:
        lines = [ln for ln in raw_script.splitlines() if not ln.strip().startswith("[pause=")]
        transcript = textts_ruby_to_qbank("\n".join(lines))

    q_payload = {
        "chapter_id": item["chapter_id"],
        "qtype": item.get("qtype", "TN"),
        "task": item["task"],
        "bloom": item.get("bloom", 2),
        "content": item["content"],
        "options": item.get("options") or [],
        "answer": item["answer"],
        "solution": item.get("solution", ""),
        "transcript": transcript,
        "translation": item.get("translation", ""),
        "tags": item.get("tags", "auto-generated,listening,aivis"),
    }

    rule_errors = [i for i in audit_question_rules(q_payload) if i["severity"] == "error"]
    if rule_errors:
        raise ValueError(f"Câu hỏi vi phạm rule cứng JLPT: {rule_errors}")

    if check_duplicates:
        dup_res = qb.check_duplicates([{
            "chapter_id": q_payload["chapter_id"],
            "qtype": q_payload["qtype"],
            "task": q_payload["task"],
            "content": q_payload["content"],
            "options": q_payload["options"],
            "answer": q_payload["answer"],
            "transcript": q_payload["transcript"],
        }])
        first_dup = (dup_res.get("results") or [{}])[0]
        if first_dup.get("status") not in (None, "mới") or first_dup.get("violations"):
            raise ValueError(f"Câu hỏi bị trùng hoặc vi phạm check_duplicates: {first_dup}")

    level = item.get("level")
    if check_script:
        sc = tts.check_script(tts_script, level=level)
        script_errors = [i for i in (sc.get("issues") or []) if i.get("level") == "error"]
        if script_errors:
            raise ValueError(f"Kịch bản lỗi textts_check_script: {script_errors}")

    roles = item.get("roles") or DEFAULT_JLPT_ROLES
    # Tính mã hash lũy đẳng (script + roles + level) để tái sử dụng MP3 nếu đã render trước đó
    cache_sig = f"{tts_script}||{json.dumps(roles, sort_keys=True, ensure_ascii=False)}||{level or ''}"
    audio_hash = hashlib.sha256(cache_sig.encode("utf-8")).hexdigest()[:12]
    det_name = item.get("filename") or f"jlpt_ch{item['chapter_id']}_{item['task']}_{audio_hash}"

    mp3_path: str | None = None
    audio_res: dict[str, Any] = {}
    reused_cached = False
    if hasattr(tts, "get_output"):
        try:
            prev = tts.get_output(det_name)
            cand = (prev.get("files") or {}).get("audio") or (prev.get("files") or {}).get(f"{det_name}.mp3")
            if cand and os.path.isfile(cand):
                mp3_path = cand
                reused_cached = True
                audio_res = {"files": {"audio": cand}, "duration_s": None, "qc": None, "reused_cache": True}
        except Exception:
            mp3_path = None

    healed_info: dict[str, Any] | None = None
    if not mp3_path:
        audio_res = tts.create_audio(
            title=item.get("audio_title") or det_name,
            filename=det_name,
            script=tts_script,
            roles=roles,
            level=level,
            slow=False,
            srt=False,
            worksheet=False,
            auto_qc=auto_qc,
            engine="aivis",
        )
        mp3_path = (audio_res.get("files") or {}).get("audio")
        if auto_qc and auto_heal and (audio_res.get("qc") or {}).get("suspicious"):
            healed_info = auto_heal_readings(tts_script, audio_res.get("qc"), tts=tts, apply=True)
            if healed_info.get("applied"):
                healed_name = f"{det_name}_healed"
                audio_res = tts.create_audio(
                    title=item.get("audio_title") or healed_name,
                    filename=healed_name,
                    script=tts_script,
                    roles=roles,
                    level=level,
                    slow=False,
                    srt=False,
                    worksheet=False,
                    auto_qc=auto_qc,
                    engine="aivis",
                )
                mp3_path = (audio_res.get("files") or {}).get("audio") or mp3_path
    if not mp3_path:
        raise RuntimeError(f"textts không trả về đường dẫn audio: {audio_res}")

    q_res = qb.create_question(**q_payload, status="nhap")
    qid = q_res["id"]
    qb.attach_audio(qid, mp3_path, target="question", replace=True)

    image_path = item.get("image_path")
    if image_path:
        qb.call("attach_image", question_id=qid, file_path=image_path, target="question", replace=True)

    out: dict[str, Any] = {
        "id": qid,
        "code": q_res.get("code"),
        "audio": mp3_path,
        "audio_hash": audio_hash,
        "reused_cached_audio": reused_cached,
        "duration_s": audio_res.get("duration_s"),
        "qc": audio_res.get("qc"),
    }
    if healed_info is not None:
        out["healed"] = healed_info
    return out


def create_listening_batch(
    items: list[dict[str, Any]],
    *,
    qb: QBankClient | None = None,
    tts: Any = None,
    check_script: bool = True,
    check_duplicates: bool = True,
    auto_qc: bool = True,
    auto_heal: bool = True,
) -> dict[str, Any]:
    """Tạo hàng loạt câu nghe JLPT và gom báo cáo kết quả + cảnh báo QC phát âm."""
    qb = qb or QBankClient()
    if tts is None:
        TexttsClient = _load_textts_client_cls()
        tts = TexttsClient()
    tts.ensure_ready()

    created: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        try:
            res = create_listening_question(
                item,
                qb=qb,
                tts=tts,
                check_script=check_script,
                check_duplicates=check_duplicates,
                auto_qc=auto_qc,
                auto_heal=auto_heal,
            )
            created.append(res)
        except Exception as exc:
            errors.append({"index": idx, "chapter_id": item.get("chapter_id"), "error": str(exc)})
    return {"created": created, "errors": errors}


def extract_annotated_readings(tts_script: str) -> list[dict[str, str]]:
    """Trích các cặp ``(word, reading)`` từ cú pháp ``漢字{かな}`` trong kịch bản."""
    seen: set[tuple[str, str]] = set()
    out: list[dict[str, str]] = []
    for word, reading in _RE_TEXTTS_RUBY.findall(tts_script):
        pair = (word.strip(), reading.strip())
        if pair[0] and pair[1] and pair not in seen:
            seen.add(pair)
            out.append({"word": pair[0], "reading": pair[1]})
    return out


def auto_heal_readings(
    tts_script: str,
    qc_info: dict[str, Any] | None,
    *,
    tts: Any = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Đối chiếu dòng đọc lệch ``score < 0.9`` với chú âm trong kịch bản để đề xuất/lưu ``add_reading``."""
    bad = (qc_info or {}).get("suspicious") or []
    if not bad:
        return {"suspicious_count": 0, "candidates": [], "applied": []}

    script_lines = [ln.strip() for ln in tts_script.splitlines() if ln.strip() and not ln.strip().startswith("[pause=")]
    candidates: list[dict[str, Any]] = []
    seen_words: set[str] = set()

    for row in bad:
        # id dạng L1, L2... hoặc câu hiển thị
        line_idx = None
        rid = str(row.get("id") or "")
        if rid.upper().startswith("L") and rid[1:].isdigit():
            line_idx = int(rid[1:]) - 1
        target_line = script_lines[line_idx] if (line_idx is not None and 0 <= line_idx < len(script_lines)) else tts_script
        for pair in extract_annotated_readings(target_line):
            if pair["word"] not in seen_words:
                seen_words.add(pair["word"])
                candidates.append({**pair, "line_id": rid, "score": row.get("score"), "heard": row.get("heard")})

    applied: list[dict[str, Any]] = []
    if apply and candidates:
        if tts is None:
            TexttsClient = _load_textts_client_cls()
            tts = TexttsClient()
        for c in candidates:
            applied.append(tts.add_reading(c["word"], c["reading"]))

    return {"suspicious_count": len(bad), "candidates": candidates, "applied": applied}


def export_listening_exam(
    title: str,
    mondai_spec: list[dict[str, Any]],
    *,
    level: str | None = None,
    roles: dict[str, dict[str, Any]] | None = None,
    bell: bool = True,
    auto_qc: bool = True,
    qb: QBankClient | None = None,
    tts: Any = None,
) -> dict[str, Any]:
    """Lấy câu nghe từ QBank theo từng Mondai, đổi furigana và xuất đề nghe hoàn chỉnh qua textts."""
    qb = qb or QBankClient()
    if tts is None:
        TexttsClient = _load_textts_client_cls()
        tts = TexttsClient()
    tts.ensure_ready()

    mondai_payload: list[dict[str, Any]] = []
    for m in mondai_spec:
        questions: list[dict[str, Any]] = []
        for qid in m.get("question_ids") or []:
            q = qb.get_question(int(qid))
            transcript = str(q.get("transcript") or "").strip()
            if not transcript:
                raise ValueError(f"Câu {qid} ({q.get('code')}) thiếu transcript để ghép đề nghe")
            questions.append({
                "script": qbank_ruby_to_textts(transcript),
                "options": [qbank_ruby_to_textts(str(o)) for o in (q.get("options") or [])],
                "answer": q.get("answer"),
            })
        mondai_payload.append({
            "title": m.get("title") or "問題",
            "guide": qbank_ruby_to_textts(str(m.get("guide") or "")),
            "questions": questions,
        })

    return tts.create_exam(
        title=title,
        mondai=mondai_payload,
        level=level,
        roles=roles or DEFAULT_JLPT_ROLES,
        bell=bell,
        auto_qc=auto_qc,
        engine="aivis",
    )
