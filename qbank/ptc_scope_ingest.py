"""Helper PTC trích xuất PDF giáo trình và nạp phạm vi (scope) vào QBank."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pypdf import PdfReader

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from ptc_client import QBankClient  # noqa: E402
from chapter_code import normalize_chapter_code  # noqa: E402


def extract_pdf_pages(
    pdf_path: str | Path,
    *,
    start_page: int = 1,
    end_page: int | None = None,
) -> list[dict[str, Any]]:
    """Đọc văn bản từng trang PDF (đánh số 1-based) bằng ``pypdf``."""
    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"Không tìm thấy file PDF: {path}")
    reader = PdfReader(str(path))
    total = len(reader.pages)
    s = max(1, int(start_page))
    e = min(total, int(end_page)) if end_page is not None else total
    pages: list[dict[str, Any]] = []
    for pno in range(s, e + 1):
        txt = (reader.pages[pno - 1].extract_text() or "").strip()
        pages.append({"page": pno, "text": txt})
    return pages


def ingest_chapter_scopes(
    textbook_id: int,
    items: list[dict[str, Any]],
    *,
    dry_run: bool = True,
    qb: QBankClient | None = None,
) -> dict[str, Any]:
    """Chuẩn hóa và nạp hàng loạt phạm vi bài học vào QBank (mặc định ``dry_run=True``)."""
    qb = qb or QBankClient()
    normalized: list[dict[str, Any]] = []
    for it in items:
        entry = {
            "chapter_code": normalize_chapter_code(it),
            "jlpt_level": str(it.get("jlpt_level") or "").strip(),
            "grammar_points": list(it.get("grammar_points") or []),
            "vocab_whitelist": list(it.get("vocab_whitelist") or []),
            "kanji_list": list(it.get("kanji_list") or []),
            "forbidden_patterns": list(it.get("forbidden_patterns") or []),
            "notes": str(it.get("notes") or "").strip(),
        }
        normalized.append(entry)
    return qb.call("import_chapter_scopes", textbook_id=int(textbook_id), items=normalized, dry_run=dry_run)


def _main() -> None:
    parser = argparse.ArgumentParser(description="Trích xuất trang PDF giáo trình cho PTC scope ingest")
    parser.add_argument("pdf_path")
    parser.add_argument("--start", type=int, default=1)
    parser.add_argument("--end", type=int, default=5)
    args = parser.parse_args()
    pages = extract_pdf_pages(args.pdf_path, start_page=args.start, end_page=args.end)
    print(json.dumps({"pages": len(pages), "items": pages}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _main()
