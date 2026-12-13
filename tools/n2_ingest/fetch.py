"""Tải URL công khai TQ đã duyệt (trafilatura/HTTP). Cấm vượt login/CAPTCHA."""
from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import urlparse

CORPUS_ENV = "DEMIX_N2_CORPUS_DIR"
ALLOWLIST_FILE = "allowlist_domains.txt"
_LOGIN_RE = re.compile(r"login|signin|sign-in|captcha|password|passwd|auth|verify-code", re.I)


def corpus_dir(explicit: str | None = None) -> Path:
    raw = (explicit or os.environ.get(CORPUS_ENV) or "").strip()
    if not raw:
        raise FileNotFoundError(f"chưa set {CORPUS_ENV}")
    p = Path(raw)
    if not p.is_dir():
        raise FileNotFoundError(f"thư mục corpus không tồn tại: {raw}")
    return p


def load_allowlist(corpus: Path) -> list[str]:
    f = corpus / ALLOWLIST_FILE
    if not f.is_file():
        raise FileNotFoundError(f"thiếu {ALLOWLIST_FILE} trong corpus (thầy tự thêm/bớt domain)")
    domains = [ln.strip().lower().lstrip(".") for ln in
               f.read_text(encoding="utf-8-sig").splitlines()]
    domains = [d for d in domains if d and not d.startswith("#")]
    if not domains:
        raise ValueError(f"{ALLOWLIST_FILE} rỗng — chưa duyệt domain nào")
    return domains


def refuse_url(url: str, allowlist: list[str]) -> str:
    """P0#1: chỉ URL công khai trong allowlist. Trả host đã chuẩn hoá."""
    u = (url or "").strip()
    if _LOGIN_RE.search(u):
        raise ValueError(f"từ chối URL nghi login/CAPTCHA: {u[:80]}")
    pr = urlparse(u)
    if pr.scheme not in ("http", "https") or not pr.hostname:
        raise ValueError(f"chỉ http/https công khai, từ chối: {u[:80]}")
    host = pr.hostname.lower()
    if not any(host == d or host.endswith("." + d) for d in allowlist):
        raise ValueError(f"domain ngoài allowlist, từ chối: {host}")
    return host


def _decode(r) -> str:
    """Đoán encoding khi server báo sai (xdf dùng GBK nhưng header latin).

    Chấp nhận cả object chỉ có .text (mock/fixture) — khi đó trả nguyên văn."""
    raw = getattr(r, "content", None)
    if raw is None:
        return getattr(r, "text", "") or ""
    try:
        t = raw.decode(r.encoding or "utf-8")
    except (UnicodeDecodeError, LookupError):
        t = ""
    if t and not re.search(r"[\x80-\xff]", t):
        return t
    for enc in (r.apparent_encoding, "gb18030", "utf-8"):
        try:
            if enc:
                return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return t


def fetch(url: str, allowlist: list[str], timeout: int = 30) -> dict:
    host = refuse_url(url, allowlist)
    try:
        import requests
    except ImportError as e:
        raise RuntimeError("thiếu requests — cài venv: pip install -r tools/n2_ingest/requirements.txt") from e
    r = requests.get(url, timeout=timeout, headers={"User-Agent": "DEMIX-N1v2/1.0 (research corpus)"})
    if r.status_code in (401, 403):
        raise ValueError(f"từ chối {r.status_code} (cần login/quyền): {url[:80]}")
    r.raise_for_status()
    html = _decode(r)
    if "captcha" in html[:2000].lower() and len(html) < 5000:
        raise ValueError(f"trang bắt CAPTCHA, từ chối: {url[:80]}")
    try:
        import trafilatura
    except ImportError as e:
        raise RuntimeError("thiếu trafilatura — cài venv: pip install -r tools/n2_ingest/requirements.txt") from e
    text = trafilatura.extract(html, include_comments=False) or ""
    if not text.strip():
        raise ValueError(f"trafilatura trích rỗng: {url[:80]}")
    return {"url": url, "host": host, "text": text}
