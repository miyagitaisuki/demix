"""Tách từ tiếng Nhật bằng lindera (chốt c — không fugashi). Lazy import."""
from __future__ import annotations

import os

INSTALL_HINT = ("chưa có lindera — dựng venv riêng rồi cài: "
                "D:/AI/venvs/n2ingest/Scripts/python -m pip install "
                "-r qbank/tools/requirements-n2ingest.txt")
DICT_ENV = "LINDERA_DICTIONARY_URI"  # ví dụ file:///D:/AI/venvs/n2ingest/share/ipadic


def require_lindera():
    try:
        import lindera  # noqa: F401
    except ImportError as e:
        raise RuntimeError(INSTALL_HINT) from e
    import lindera
    return lindera


def build_tokenizer(dictionary: str | None = None):
    """Tokenizer lindera. Từ điển: tham số > $LINDERA_DICTIONARY_URI > embedded://ipadic.

    Wheel lindera trên PyPI không kèm từ điển embedded — lần đầu thầy tải/giải
    nén IPADIC vào local rồi set LINDERA_DICTIONARY_URI=file:///... (xem README)."""
    lindera = require_lindera()
    uri = dictionary or os.environ.get(DICT_ENV) or "embedded://ipadic"
    builder = lindera.TokenizerBuilder()
    builder.set_dictionary(uri)
    return builder.build()


def tokenize(text: str, dictionary: str | None = None) -> list[dict]:
    """Tách từ → [{surface, reading, pos}]."""
    tok = build_tokenizer(dictionary)
    out = []
    for t in tok.tokenize(text):
        try:
            detail = t.get_detail(7)
        except Exception:
            detail = ""
        dets = t.details if hasattr(t, "details") else []
        out.append({"surface": t.surface if hasattr(t, "surface") else str(t),
                    "reading": detail or "",
                    "pos": (dets[0] if dets else "")})
    return out
