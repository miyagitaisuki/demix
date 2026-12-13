"""Nguồn local cho PR-N1: resolve DEMIX_N2_CORPUS_DIR + liệt kê file, từ chối URL."""
from __future__ import annotations

import os
import re
from pathlib import Path

CORPUS_ENV = "DEMIX_N2_CORPUS_DIR"
STRUCTURED_SUFFIXES = {".json", ".csv"}
SCAN_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".tiff", ".bmp", ".webp"}
_URL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


def refuse_url(value: str) -> None:
    """P0#1: chỉ file local — URL/login/CAPTCHA đều bị từ chối."""
    if _URL_RE.match(value.strip()):
        raise ValueError(f"chỉ file local, từ chối URL: {value[:80]}")


def resolve_corpus(explicit: str | None = None) -> Path:
    raw = explicit or os.environ.get(CORPUS_ENV) or ""
    raw = raw.strip()
    if not raw:
        raise FileNotFoundError(
            f"chưa có nguồn: đặt {CORPUS_ENV} trỏ vào thư mục corpus "
            "(pilot: 07/2025, 12/2025, 07/2026, Từ vựng–Ngữ pháp)"
        )
    refuse_url(raw)
    p = Path(raw)
    if not p.is_dir():
        raise FileNotFoundError(f"thư mục corpus không tồn tại: {raw}")
    return p


def discover(corpus: Path) -> list[dict]:
    """Liệt kê file ingest được: json/csv (structured), pdf/ảnh (scan, cần OCR)."""
    out = []
    for f in sorted(corpus.rglob("*")):
        if not f.is_file() or f.name.startswith("."):
            continue
        suf = f.suffix.lower()
        if suf in STRUCTURED_SUFFIXES:
            out.append({"path": f, "kind": "structured"})
        elif suf in SCAN_SUFFIXES:
            out.append({"path": f, "kind": "scan"})
    return out
