"""Programmatic Tool Calling (PTC) client dùng chung cho QBank trên Antigravity.

Tái sử dụng trực tiếp các tool handler và hàm gọi REST API từ ``mcp_server.py``
để giữ nguyên toàn bộ kiểm tra nghiệp vụ, ``dry_run=True`` mặc định và quy tắc
``audio_engine="aivis"`` mà không trùng lặp code.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
import random
import re
import sys
from pathlib import Path
from typing import Any, Iterator

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import importlib.util as _ilu  # noqa: E402


def _load_local_mcp_server():
    mod = sys.modules.get("qbank_mcp_server")
    if mod is not None:
        return mod
    existing = sys.modules.get("mcp_server")
    if existing is not None and hasattr(existing, "ApiError") and hasattr(existing, "TOOL_BY_NAME"):
        sys.modules["qbank_mcp_server"] = existing
        return existing
    spec = _ilu.spec_from_file_location("qbank_mcp_server", _HERE / "mcp_server.py")
    if spec is None or spec.loader is None:
        raise ImportError(f"Không tìm thấy {_HERE / 'mcp_server.py'}")
    mod = _ilu.module_from_spec(spec)
    sys.modules["qbank_mcp_server"] = mod
    sys.modules.setdefault("mcp_server", mod)
    spec.loader.exec_module(mod)
    return mod


mcp_server = _load_local_mcp_server()
ApiError = mcp_server.ApiError

# Các quy tắc kiểm định cứng theo chuẩn biên soạn JLPT
LINGUISTIC_TERMS = (
    "主語", "目的語", "修飾語", "品詞", "活用形",
    "機能語", "受け手", "話し手", "反対語",
    "修飾", "終助詞", "敬体", "常体", "媒介", "同義語",
    "違いは何ですか", "文法の誤り", "文法的に正しい", "文法的に誤っている",
    "説明しなさい", "なぜですか",
)
AMBIGUOUS_PRONOUNS = ("私", "彼", "彼女", "筆者", "その人", "この人", "あの人")

# Khoảng trắng thường hoặc full-width nằm giữa 2 ký tự tiếng Nhật (kana/kanji/chouonpu)
_JP_CHAR = r"[\u3041-\u3096\u30A1-\u30FA\u30FC\u4E00-\u9FFF]"
_RE_JP_SPACE = re.compile(rf"({_JP_CHAR})([ \u3000]+)({_JP_CHAR})")
_RE_RUBY = re.compile(r"\{([^{}]+)\}")
_RE_KANJI = re.compile(r"[\u4E00-\u9FFF]")
_RE_BLANK = re.compile(r"_{3,}|＿{3,}")
_RE_MD_BOLD = re.compile(r"\*\*[^*]+\*\*")
_RE_OPT_PREFIX = re.compile(r"^[A-Ea-e][\.．\)]\s+")
_RE_UNDERLINE_OR_BRACKET = re.compile(r"<u>(.*?)</u>|「(.*?)」|【(.*?)】")
_POSITION_DEPENDENT_OPTS = ("すべて正しい", "どちらも正しい", "どれでもない")


def infer_course_code(textbook_code: str, chapter_code: str, default_course_code: str = "") -> str:
    """Suy luận mã học phần mục tiêu (TN1..TN5) theo đúng lộ trình đào tạo cho từng chương.

    - MN1 (Bài 1–18): TN1
    - MN2 (Bài 19–36): TN2; (Bài 37–50): TN3
    - TRY3 (TRY31..TRY312 = Ch.1-1..6-2): TN4; (TRY313+ = Ch.6-3/7-1+): TN5
    - TG3 (B01..B06): TN4; (B07+): TN5
    - KJN3 (SM01..SM03 = Tuần 1..3): TN4; (SM04+ = Tuần 4+): TN5
    """
    tc = str(textbook_code or "").strip().upper()
    cc = str(chapter_code or "").strip().upper()
    m = re.search(r"(\d+)$", cc)
    num = int(m.group(1)) if m else 0
    if tc == "MN1":
        return "TN1"
    if tc == "MN2":
        return "TN3" if num >= 37 else "TN2"
    if tc == "TRY3":
        return "TN5" if num >= 313 else "TN4"
    if tc == "TG3":
        return "TN5" if num >= 7 else "TN4"
    if tc == "KJN3":
        return "TN5" if num >= 4 else "TN4"
    return str(default_course_code or "").strip()


class QBankClient:
    """Client Python mỏng cho QBank MCP/REST API phục vụ PTC."""

    def __init__(self, base_url: str | None = None):
        self.base_url = (base_url or os.environ.get("QBANK_URL") or mcp_server.BASE_URL).rstrip("/")
        if self.base_url != mcp_server.BASE_URL:
            mcp_server.BASE_URL = self.base_url

    def call(self, tool_name: str, **kwargs: Any) -> Any:
        """Gọi bất kỳ tool nào trong ``mcp_server.TOOL_BY_NAME``."""
        tool = mcp_server.TOOL_BY_NAME.get(tool_name)
        if not tool:
            raise ApiError(f"Không có công cụ QBank {tool_name!r}")
        return tool["handler"](kwargs)

    # ---- Đọc cấu trúc & ngữ cảnh ----
    def list_tree(self, include_scope: bool = False) -> dict[str, Any]:
        return self.call("list_tree", include_scope=include_scope)

    def get_chapter_context(self, chapter_id: int, sample_limit: int = 5) -> dict[str, Any]:
        return self.call("get_chapter_context", chapter_id=chapter_id, sample_limit=sample_limit)

    def list_tasks(self) -> Any:
        return self.call("list_tasks")

    def list_templates(self) -> Any:
        return self.call("list_templates")

    def bank_stats(self) -> Any:
        return self.call("bank_stats")

    def difficulty_report(self) -> Any:
        return self.call("difficulty_report")

    def list_questions(self, **filters: Any) -> dict[str, Any]:
        return self.call("list_questions", **filters)

    def get_question(self, question_id: int) -> dict[str, Any]:
        """Lấy chi tiết đầy đủ một câu hỏi qua REST API."""
        return mcp_server.api("GET", f"/api/questions/{int(question_id)}")

    def iter_questions(
        self,
        *,
        course_id: int | None = None,
        textbook_id: int | None = None,
        chapter_id: int | None = None,
        bloom: int | None = None,
        qtype: str | None = None,
        task: str | None = None,
        status: str | None = None,
        query: str | None = None,
        per: int = 50,
        full: bool = True,
    ) -> Iterator[dict[str, Any]]:
        """Duyệt qua toàn bộ câu hỏi khớp bộ lọc bằng phân trang tự động.

        Khi ``full=True``, trả về nguyên bản item từ ``/api/questions`` (không bị cắt 300 ký tự)
        để script PTC kiểm định chính xác ``content``, ``options``, ``answer``.
        """
        per = min(max(int(per), 1), 100)
        page = 0
        seen = 0
        while True:
            params = {
                "course_id": course_id,
                "textbook_id": textbook_id,
                "chapter_id": chapter_id,
                "bloom": bloom,
                "qtype": qtype,
                "task": task,
                "status": status,
                "q": query,
                "per": per,
                "page": page,
            }
            res = mcp_server.api("GET", "/api/questions", params)
            items = res.get("items") or []
            if not items:
                break
            for item in items:
                if not full:
                    yield {
                        "id": item.get("id"),
                        "code": item.get("code"),
                        "qtype": item.get("qtype"),
                        "task": item.get("task", ""),
                        "bloom": item.get("bloom"),
                        "status": item.get("status"),
                        "content": (item.get("content") or "")[:300],
                    }
                else:
                    yield item
                seen += 1
            total = int(res.get("total") or 0)
            if seen >= total or len(items) < per:
                break
            page += 1

    # ---- Kiểm trùng & ghi dữ liệu an toàn ----
    def check_duplicates(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return self.call("check_duplicates", items=items)

    def create_question(self, **kwargs: Any) -> dict[str, Any]:
        """Tạo câu hỏi mới, luôn mặc định ``status='nhap'`` và ``audio_engine='aivis'``."""
        kwargs.setdefault("status", "nhap")
        if kwargs.get("audio_script"):
            kwargs["audio_engine"] = "aivis"
        return self.call("create_question", **kwargs)

    def create_questions_batch(
        self,
        items: list[dict[str, Any]],
        *,
        status: str = "nhap",
        max_workers: int = 4,
    ) -> dict[str, Any]:
        """Tạo hàng loạt câu hỏi song song qua ThreadPoolExecutor (giữ nguyên rule an toàn)."""
        if not items:
            return {"created": [], "errors": []}
        workers = max(1, min(int(max_workers), 8))
        created: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        def _submit(idx: int, raw: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            payload = dict(raw)
            payload["status"] = status
            if payload.get("audio_script"):
                payload["audio_engine"] = "aivis"
            res = self.call("create_question", **payload)
            if isinstance(res, dict):
                res["index"] = idx
            return idx, res

        with ThreadPoolExecutor(max_workers=workers) as pool:
            fut_to_idx = {pool.submit(_submit, i, item): i for i, item in enumerate(items)}
            ordered: dict[int, dict[str, Any]] = {}
            for fut in as_completed(fut_to_idx):
                try:
                    idx, res = fut.result()
                    ordered[idx] = res
                except Exception as exc:
                    errors.append({"error": str(exc), "index": fut_to_idx[fut]})
            for i in sorted(ordered):
                created.append(ordered[i])
        errors.sort(key=lambda e: int(e.get("index", 0)))
        return {"created": created, "errors": errors}

    def attach_audio(
        self,
        question_id: int,
        file_path: str,
        *,
        target: str = "question",
        replace: bool = True,
        transcript: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "question_id": question_id,
            "file_path": file_path,
            "target": target,
            "replace": replace,
        }
        if transcript is not None:
            payload["transcript"] = transcript
        return self.call("attach_audio", **payload)

    def update_question(self, question_id: int, dry_run: bool = True, confirm: bool = False, **fields: Any) -> dict[str, Any]:
        return self.call("update_question", question_id=question_id, dry_run=dry_run, confirm=confirm, **fields)

    def set_status(self, ids: list[int], status: str, dry_run: bool = True, batch_size: int = 200) -> dict[str, Any]:
        if len(ids) <= batch_size:
            return self.call("set_status", ids=ids, status=status, dry_run=dry_run)
        chunks = [ids[i : i + batch_size] for i in range(0, len(ids), batch_size)]
        results = [self.call("set_status", ids=c, status=status, dry_run=dry_run) for c in chunks]
        return {
            "ok": all(r.get("ok", True) for r in results if isinstance(r, dict)),
            "dry_run": dry_run,
            "status": status,
            "batches": len(results),
            "total_ids": len(ids),
            "results": results,
        }

    def create_exam(self, **kwargs: Any) -> dict[str, Any]:
        kwargs.setdefault("dry_run", True)
        return self.call("create_exam", **kwargs)

    def precheck_qr_session(self, session_id: int) -> dict[str, Any]:
        """Pre-flight QC toàn bộ câu hỏi của một phòng thi QR qua REST API ``/api/qr-sessions/{id}/precheck``."""
        return mcp_server.api("GET", f"/api/qr-sessions/{int(session_id)}/precheck")


def _strip_ruby_tags(text: str) -> str:
    """Thay ``{漢字|かな}`` bằng phần Kanji để kiểm tra dấu cách hoặc từ cấm chính xác hơn."""
    return _RE_RUBY.sub(lambda m: m.group(1).split("|", 1)[0], text)


def _check_ruby_syntax(text: str) -> list[str]:
    errors: list[str] = []
    depth = 0
    for ch in text:
        if ch == "{":
            depth += 1
            if depth > 1:
                errors.append("Ngoặc ruby lồng nhau '{...{...}'")
                break
        elif ch == "}":
            depth -= 1
            if depth < 0:
                errors.append("Dư dấu đóng ngoặc '}' trong ruby")
                break
    if depth > 0:
        errors.append("Thiếu dấu đóng ngoặc '}' trong ruby")
    for m in _RE_RUBY.finditer(text):
        inner = m.group(1)
        if "|" not in inner:
            errors.append(f"Ruby thiếu '|': {{{inner}}}")
        else:
            kanji, kana = inner.split("|", 1)
            if not kanji.strip() or not kana.strip():
                errors.append(f"Ruby rỗng vế kanji hoặc kana: {{{inner}}}")
    return errors


def _extract_unannotated_kanji(text: str) -> set[str]:
    """Lấy các chữ Kanji đứng ngoài ``{漢字|かな}``."""
    without_ruby = _RE_RUBY.sub("", text)
    return set(_RE_KANJI.findall(without_ruby))


def audit_question_rules(
    question: dict[str, Any],
    allowed_kanji: set[str] | None = None,
    *,
    require_ruby_sync: bool = False,
    check_links: bool = False,
) -> list[dict[str, str]]:
    """Kiểm tra nhanh các lỗi cứng JLPT trên 1 câu hỏi (không tốn token LLM).

    Trả về danh sách issue ``{"rule", "severity", "field", "message"}``.
    """
    issues: list[dict[str, str]] = []
    qtype = str(question.get("qtype") or "").upper()
    task = str(question.get("task") or "").strip()
    options = question.get("options") or []

    text_fields: list[tuple[str, str]] = []
    for fname in ("content", "passage", "transcript"):
        val = question.get(fname)
        if isinstance(val, str) and val.strip():
            text_fields.append((fname, val))
    if isinstance(options, list):
        for idx, opt in enumerate(options, 1):
            if isinstance(opt, str) and opt.strip():
                text_fields.append((f"option_{idx}", opt))

    for fname, raw in text_fields:
        for msg in _check_ruby_syntax(raw):
            issues.append({"rule": "ruby_syntax", "severity": "error", "field": fname, "message": msg})

        if _RE_MD_BOLD.search(raw):
            issues.append({
                "rule": "markdown_bold",
                "severity": "error",
                "field": fname,
                "message": "Không dùng Markdown '**...**' (QBank chỉ hỗ trợ thẻ HTML '<u>...</u>')",
            })

        plain = _strip_ruby_tags(raw)
        if _RE_JP_SPACE.search(plain):
            issues.append({
                "rule": "jp_space",
                "severity": "error",
                "field": fname,
                "message": "Có dấu cách (space/full-width) giữa các chữ tiếng Nhật",
            })

        for term in LINGUISTIC_TERMS:
            if term in plain:
                issues.append({
                    "rule": "linguistic_term",
                    "severity": "error",
                    "field": fname,
                    "message": f"Chứa thuật ngữ ngôn ngữ học cấm: {term}",
                })

        for pron in AMBIGUOUS_PRONOUNS:
            if pron in plain:
                issues.append({
                    "rule": "ambiguous_pronoun",
                    "severity": "warning",
                    "field": fname,
                    "message": f"Chứa đại từ dễ mơ hồ: {pron} (cần kiểm tra ngữ cảnh)",
                })

        if allowed_kanji is not None and (fname in ("content", "passage") or fname.startswith("option_")):
            extra = _extract_unannotated_kanji(raw) - allowed_kanji
            if extra:
                issues.append({
                    "rule": "scope_kanji",
                    "severity": "warning",
                    "field": fname,
                    "message": f"Kanji ngoài scope chưa gắn furigana: {''.join(sorted(extra))}",
                })

    # Kiểm tra lộ ruby ở từ đang hỏi trong kanji-doc
    if task == "kanji-doc":
        content_raw = str(question.get("content") or "")
        for m in _RE_UNDERLINE_OR_BRACKET.finditer(content_raw):
            target_span = next((g for g in m.groups() if g), "")
            if _RE_RUBY.search(target_span):
                issues.append({
                    "rule": "kanji_doc_leak",
                    "severity": "error",
                    "field": "content",
                    "message": f"Lộ đáp án furigana trong từ đang hỏi của kanji-doc: {target_span}",
                })

    # Kiểm tra đồng bộ furigana cho N5/N4: content, passage và options đều phải gắn {漢字|かな}
    # (bỏ qua từ đang hỏi nằm trong <u>...</u>/「」 của kanji-doc, và options của kanji-viet/kanji-doc)
    if require_ruby_sync:
        for fname, raw in text_fields:
            if fname == "transcript":
                continue
            if fname.startswith("option_") and task in ("kanji-doc", "kanji-viet"):
                continue
            target = raw
            if task in ("kanji-doc", "kanji-viet") and fname == "content":
                target = _RE_UNDERLINE_OR_BRACKET.sub("", raw)
            extra = _extract_unannotated_kanji(re.sub(r"</?u>", "", target))
            if extra:
                issues.append({
                    "rule": "furigana_sync",
                    "severity": "warning",
                    "field": fname,
                    "message": f"Còn Kanji chưa gắn {{漢字|かな}}: {''.join(sorted(extra))}",
                })

    # Kiểm tra câu nghe thiếu vai dẫn [0] hoặc thiếu liên kết media/passage
    if task.startswith("nghe-"):
        transcript = str(question.get("transcript") or "").strip()
        if transcript and "[0]" not in transcript:
            issues.append({
                "rule": "listening_roles",
                "severity": "warning",
                "field": "transcript",
                "message": "Câu nghe thiếu vai dẫn '[0]' (ぎんが) trong transcript",
            })
        if check_links:
            media = question.get("media") or []
            p_media = question.get("passage_media") or []
            has_audio = any((m or {}).get("kind") == "audio" for m in (list(media) + list(p_media)))
            if not has_audio:
                issues.append({
                    "rule": "cross_check_links",
                    "severity": "error",
                    "field": "media",
                    "message": "Câu nghe thiếu file âm thanh (media/passage_media)",
                })
            if not transcript:
                issues.append({
                    "rule": "cross_check_links",
                    "severity": "warning",
                    "field": "transcript",
                    "message": "Câu nghe thiếu transcript để đối chiếu QC",
                })

    if check_links and (task.startswith("doc-") or task == "np-doanvan"):
        has_passage = bool(str(question.get("passage") or "").strip()) or bool(question.get("passage_id"))
        if not has_passage:
            issues.append({
                "rule": "cross_check_links",
                "severity": "error",
                "field": "passage",
                "message": "Câu đọc hiểu thiếu đoạn văn (passage/passage_id)",
            })

    if task == "np-sapxep":
        content_raw = str(question.get("content") or "")
        if "★" not in content_raw:
            issues.append({
                "rule": "sapxep_missing_star",
                "severity": "error",
                "field": "content",
                "message": "Câu sắp xếp (np-sapxep) phải có dấu '★'",
            })

    if qtype == "DT":
        content = str(question.get("content") or "")
        blanks = _RE_BLANK.findall(content)
        if len(blanks) != 1:
            issues.append({
                "rule": "dt_blank",
                "severity": "error",
                "field": "content",
                "message": f"Câu điền từ (DT) phải có đúng 1 cụm '___' (hiện có {len(blanks)})",
            })

    if qtype == "DS":
        content = str(question.get("content") or "")
        if "(Đ/S)" in content or "Đ/S" in content:
            issues.append({
                "rule": "ds_format",
                "severity": "error",
                "field": "content",
                "message": "Câu Đúng/Sai (DS) không được dùng ký hiệu 'Đ/S', dùng 'O/Xを付けてください。'",
            })
        ans = str(question.get("answer") or "").strip().upper()
        if not isinstance(options, list) or not options or len(ans) != len(options) or any(ch not in ("D", "S") for ch in ans):
            issues.append({
                "rule": "ds_format",
                "severity": "error",
                "field": "answer",
                "message": "answer của câu DS phải là chuỗi 'D'/'S' có độ dài bằng số mệnh đề trong options",
            })

    if qtype == "TN":
        if not isinstance(options, list) or len(options) < 2:
            issues.append({
                "rule": "options_invalid",
                "severity": "error",
                "field": "options",
                "message": "Câu trắc nghiệm (TN) thiếu danh sách phương án hợp lệ",
            })
        else:
            norm = [str(o).strip() for o in options]
            if any(not x for x in norm):
                issues.append({
                    "rule": "options_invalid",
                    "severity": "error",
                    "field": "options",
                    "message": "Có phương án bị rỗng",
                })
            elif len(set(norm)) != len(norm):
                issues.append({
                    "rule": "options_invalid",
                    "severity": "error",
                    "field": "options",
                    "message": "Có phương án bị trùng nội dung",
                })

            for idx, opt_text in enumerate(norm, 1):
                if _RE_OPT_PREFIX.match(opt_text):
                    issues.append({
                        "rule": "option_prefix",
                        "severity": "error",
                        "field": f"option_{idx}",
                        "message": f"Không tự ghi tiền tố 'A. '/'B. ' ở đầu phương án: {opt_text[:20]}",
                    })
                plain_opt = _strip_ruby_tags(opt_text)
                if any(bad in plain_opt for bad in _POSITION_DEPENDENT_OPTS):
                    issues.append({
                        "rule": "position_dependent_option",
                        "severity": "error",
                        "field": f"option_{idx}",
                        "message": f"Phương án phụ thuộc vị trí bị cấm: {plain_opt}",
                    })

            # Kiểm tra số lượng lựa chọn theo task
            expected_counts: tuple[int, ...] | None = None
            if task == "doc-tfng":
                expected_counts = (3,)
            elif task == "doc-tieude":
                expected_counts = (5,)
            elif task == "nghe-sokuji":
                expected_counts = (3, 4)
            elif task:
                expected_counts = (4,)
            if expected_counts and len(norm) not in expected_counts:
                issues.append({
                    "rule": "task_option_count",
                    "severity": "error",
                    "field": "options",
                    "message": f"Dạng '{task}' yêu cầu {expected_counts} lựa chọn (hiện có {len(norm)})",
                })

            # Cảnh báo đáp án đúng dài bất thường (> 2x trung bình phương án nhiễu)
            ans_letter = str(question.get("answer") or "").strip().upper()
            if len(ans_letter) == 1 and "A" <= ans_letter <= "E":
                ans_idx = ord(ans_letter) - ord("A")
                if 0 <= ans_idx < len(norm):
                    lens = [len(_strip_ruby_tags(x)) for x in norm]
                    ans_len = lens[ans_idx]
                    others = [l for i, l in enumerate(lens) if i != ans_idx]
                    avg_other = sum(others) / len(others) if others else 0
                    if avg_other > 0 and ans_len > 6 and ans_len > 2.0 * avg_other:
                        issues.append({
                            "rule": "answer_length_outlier",
                            "severity": "warning",
                            "field": "options",
                            "message": f"Đáp án đúng ({ans_letter}) dài {ans_len} ký tự, gấp >2 lần trung bình phương án nhiễu ({avg_other:.1f})",
                        })

    return issues


_KANJI_NUM_MAP = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_RE_FIRST_NUM = re.compile(r"(\d+(?:\.\d+)?)|([一二三四五六七八九十])")


def _extract_leading_number(text: str) -> float | None:
    plain = _strip_ruby_tags(str(text or "")).replace(",", "")
    m = _RE_FIRST_NUM.search(plain)
    if not m:
        return None
    if m.group(1):
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return float(_KANJI_NUM_MAP.get(m.group(2), 0))


def _is_naturally_ordered_options(options: list[Any]) -> bool:
    """Phát hiện phương án đang xếp theo thứ tự số/ngày/giờ/giá tiền tăng hoặc giảm dần."""
    if not isinstance(options, list) or len(options) < 3:
        return False
    nums = [_extract_leading_number(str(o)) for o in options]
    if any(x is None for x in nums):
        return False
    vals = [float(x) for x in nums if x is not None]
    if len(set(vals)) < len(vals):
        return False
    is_asc = all(vals[i] < vals[i + 1] for i in range(len(vals) - 1))
    is_desc = all(vals[i] > vals[i + 1] for i in range(len(vals) - 1))
    return is_asc or is_desc


def auto_fix_safe(
    question: dict[str, Any],
    *,
    remove_jp_spaces: bool = True,
) -> dict[str, Any]:
    """Tự động sửa các lỗi cơ học 100% chắc chắn trên bản sao của câu hỏi.

    Nếu câu hỏi gắn cờ ``allow_wakachigaki=True`` hoặc người gọi truyền
    ``remove_jp_spaces=False`` (ví dụ câu N5 sơ cấp tách từ có chủ đích),
    giữ nguyên khoảng trắng giữa các từ tiếng Nhật.
    """
    q = dict(question)
    strip_spaces = remove_jp_spaces and not bool(q.get("allow_wakachigaki"))

    def _clean_text(text: str) -> str:
        text = re.sub(r"\*\*([^*]+)\*\*", r"<u>\1</u>", text)
        if strip_spaces:
            while _RE_JP_SPACE.search(text):
                text = _RE_JP_SPACE.sub(r"\1\3", text)
        return text

    for fname in ("content", "passage", "transcript"):
        if isinstance(q.get(fname), str):
            val = _clean_text(q[fname])
            if fname == "content" and q.get("task") == "np-sapxep":
                val = re.sub(r"[＿_]{2,}\s*[＿_]{2,}\s*★\s*[＿_]{2,}", "＿＿＿ ＿＿＿ ★ ＿＿＿", val)
            q[fname] = val

    if isinstance(q.get("options"), list):
        fixed_opts = []
        for opt in q["options"]:
            s = str(opt).strip()
            s = _RE_OPT_PREFIX.sub("", s)
            s = _clean_text(s)
            fixed_opts.append(s)
        q["options"] = fixed_opts

    return q


def _can_shuffle_tn(q: dict[str, Any]) -> bool:
    if str(q.get("qtype") or "").upper() != "TN":
        return False
    if bool(q.get("lock_option_order")):
        return False
    task = str(q.get("task") or "").strip()
    # Không đảo phương án của câu nghe (vì audio đọc 1-2-3-4 hoặc gắn tranh) và câu TFNG
    if task in ("doc-tfng",) or task.startswith("nghe-"):
        return False
    opts = q.get("options") or []
    ans = str(q.get("answer") or "").strip().upper()
    if not (isinstance(opts, list) and 2 <= len(opts) <= 5 and len(ans) == 1 and 0 <= (ord(ans) - ord("A")) < len(opts)):
        return False
    # Không đảo nếu các phương án đang xếp theo thứ tự tự nhiên (số/ngày tháng/giờ/giá tiền tăng hoặc giảm dần)
    if _is_naturally_ordered_options(opts):
        return False
    return True


def shuffle_question_options(question: dict[str, Any], target_letter: str | None = None, rng: random.Random | None = None) -> dict[str, Any]:
    """Đảo thứ tự ``options`` và cập nhật lại ``answer`` tương ứng cho câu TN."""
    q = dict(question)
    if not _can_shuffle_tn(q):
        return q
    opts = list(q["options"])
    ans_idx = ord(str(q["answer"]).strip().upper()) - ord("A")
    correct_text = opts[ans_idx]
    others = [o for i, o in enumerate(opts) if i != ans_idx]
    (rng or random).shuffle(others)

    if target_letter:
        t_idx = ord(target_letter.upper()) - ord("A")
        t_idx = max(0, min(t_idx, len(opts) - 1))
    else:
        t_idx = (rng or random).randrange(len(opts))

    new_opts = others[:t_idx] + [correct_text] + others[t_idx:]
    q["options"] = new_opts
    q["answer"] = chr(ord("A") + t_idx)
    return q


def balance_batch_answers(items: list[dict[str, Any]], *, seed: int = 42, lock_tasks: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    """Phân bổ đều vị trí đáp án đúng (A/B/C/D...) cho cả lô câu hỏi TN.

    ``lock_tasks``: các mã dạng bài không bị đảo phương án (vd ``("np-sapxep",)`` khi lời giải ghi theo chữ cái).
    """
    rng = random.Random(seed)
    out: list[dict[str, Any]] = []
    counter = 0
    for item in items:
        if str(item.get("task") or "") not in lock_tasks and _can_shuffle_tn(item):
            n = len(item["options"])
            target = chr(ord("A") + (counter % n))
            counter += 1
            out.append(shuffle_question_options(item, target_letter=target, rng=rng))
        else:
            out.append(dict(item))
    return out


def _question_hash(q: dict[str, Any]) -> str:
    payload = json.dumps(
        {
            "content": q.get("content"),
            "options": q.get("options"),
            "answer": q.get("answer"),
            "passage": q.get("passage"),
            "transcript": q.get("transcript"),
            "task": q.get("task"),
            "qtype": q.get("qtype"),
            "status": q.get("status"),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def audit_bank_delta(
    client: QBankClient,
    snapshot_path: str | Path,
    *,
    check_links: bool = True,
    **filters: Any,
) -> dict[str, Any]:
    """Quét tăng dần (Delta Audit): bỏ qua câu ``da_duyet`` không đổi kể từ lần quét trước."""
    snap_file = Path(snapshot_path)
    old_snap: dict[str, dict[str, str]] = {}
    if snap_file.is_file():
        try:
            old_snap = json.loads(snap_file.read_text(encoding="utf-8"))
        except Exception:
            old_snap = {}

    new_snap: dict[str, dict[str, str]] = {}
    flagged: list[dict[str, Any]] = []
    scanned = 0
    skipped = 0
    audited = 0

    for q in client.iter_questions(**filters):
        scanned += 1
        qid = str(q.get("id"))
        h = _question_hash(q)
        st = str(q.get("status") or "")
        new_snap[qid] = {"hash": h, "status": st}

        prev = old_snap.get(qid)
        if st == "da_duyet" and prev and prev.get("hash") == h:
            skipped += 1
            continue

        audited += 1
        issues = audit_question_rules(q, check_links=check_links)
        if issues:
            flagged.append({
                "id": q.get("id"),
                "code": q.get("code"),
                "qtype": q.get("qtype"),
                "status": st,
                "issues": issues,
            })

    snap_file.parent.mkdir(parents=True, exist_ok=True)
    snap_file.write_text(json.dumps(new_snap, ensure_ascii=False), encoding="utf-8")
    return {
        "scanned": scanned,
        "skipped_unchanged": skipped,
        "audited": audited,
        "flagged_count": len(flagged),
        "flagged": flagged,
    }


def audit_bank(
    client: QBankClient,
    *,
    only_score_below: int | None = None,
    check_links: bool = False,
    **filters: Any,
) -> dict[str, Any]:
    """Quét toàn bộ câu hỏi khớp bộ lọc; hỗ trợ lọc theo ``only_score_below`` (0-100)."""
    from quality_score import score_question

    flagged: list[dict[str, Any]] = []
    total_scanned = 0
    for q in client.iter_questions(**filters):
        total_scanned += 1
        if only_score_below is not None:
            sc = score_question(q, check_links=check_links)
            if sc["final_score"] < int(only_score_below):
                flagged.append({
                    "id": q.get("id"),
                    "code": q.get("code"),
                    "qtype": q.get("qtype"),
                    "status": q.get("status"),
                    "final_score": sc["final_score"],
                    "grade": sc["grade"],
                    "issues": sc["issues"],
                })
        else:
            issues = audit_question_rules(q, check_links=check_links)
            if issues:
                flagged.append({
                    "id": q.get("id"),
                    "code": q.get("code"),
                    "qtype": q.get("qtype"),
                    "status": q.get("status"),
                    "issues": issues,
                })
    return {
        "scanned": total_scanned,
        "flagged_count": len(flagged),
        "flagged": flagged,
    }


def _main() -> None:
    parser = argparse.ArgumentParser(description="QBank PTC Client CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_audit = sub.add_parser("audit", help="Quét lỗi cứng JLPT trên ngân hàng câu hỏi")
    p_audit.add_argument("--course-id", type=int)
    p_audit.add_argument("--textbook-id", type=int)
    p_audit.add_argument("--chapter-id", type=int)
    p_audit.add_argument("--status")
    p_audit.add_argument("--qtype")

    args = parser.parse_args()
    client = QBankClient()
    if args.cmd == "audit":
        report = audit_bank(
            client,
            course_id=args.course_id,
            textbook_id=args.textbook_id,
            chapter_id=args.chapter_id,
            status=args.status,
            qtype=args.qtype,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _main()
