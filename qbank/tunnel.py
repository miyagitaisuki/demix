"""Cloudflare Quick Tunnel cho thi QR (tách từ app.py — R3b bước 6, module cuối).

Quản lý tiến trình `subprocess.Popen` + luồng đọc URL trong `_TUNNEL_STATE` (dict
mutable cấp module) + `_TUNNEL_LOCK`. State đường dẫn qua `runtime.*` tại call time.
"""
from __future__ import annotations

import atexit
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib import request as urlreq

import db
import qr_exam
import runtime
from config import *  # noqa: F401,F403  hằng nghiệp vụ

_TUNNEL_STATE = {"proc": None, "url": "", "error": ""}

_TUNNEL_LOCK = threading.Lock()

_CF_WIN_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"

_CF_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.I)

def find_cloudflared():
    """Tìm file thực thi cloudflared trong thư mục data hoặc PATH hệ thống."""
    local = os.path.join(runtime.DATA_DIR, "data", "cloudflared.exe" if sys.platform == "win32" else "cloudflared")
    if os.path.isfile(local):
        return local
    return shutil.which("cloudflared") or ""

def ensure_cloudflared():
    """Tải cloudflared.exe chính thức (chỉ lần đầu) nếu máy giáo viên chưa có."""
    exe = find_cloudflared()
    if exe:
        return exe
    if sys.platform != "win32":
        raise ValueError("Chưa cài cloudflared trên hệ thống")
    dest = os.path.join(runtime.DATA_DIR, "data", "cloudflared.exe")
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".part"
    try:
        req = urlreq.Request(_CF_WIN_URL, headers={"User-Agent": "QBank/2.0"})
        with urlreq.urlopen(req, timeout=60) as resp, open(tmp, "wb") as f:
            shutil.copyfileobj(resp, f)
        os.replace(tmp, dest)
    except Exception as e:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise ValueError(f"Không tải được cloudflared: {e}")
    return dest

def qr_tunnel_status():
    p = _TUNNEL_STATE.get("proc")
    running = p is not None and p.poll() is None
    if not running and p is not None:
        _TUNNEL_STATE["proc"] = None
        _TUNNEL_STATE["url"] = ""
    return {
        "running": running,
        "url": _TUNNEL_STATE["url"] if running else "",
        "installed": bool(find_cloudflared()),
        "error": _TUNNEL_STATE["error"],
    }

def qr_tunnel_start(session_id=None):
    with _TUNNEL_LOCK:
        st = qr_tunnel_status()
        if st["running"] and st["url"]:
            if session_id:
                db.q("UPDATE exam_sessions SET tunnel_url=? WHERE id=?", (st["url"], int(session_id)))
            return st
        exe = ensure_cloudflared()
        _TUNNEL_STATE["url"] = ""
        _TUNNEL_STATE["error"] = ""
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            [exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{runtime.PORT}"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", creationflags=flags,
        )
        _TUNNEL_STATE["proc"] = proc

        def _reader():
            try:
                for line in proc.stdout:
                    m = _CF_URL_RE.search(line)
                    if m and not _TUNNEL_STATE["url"]:
                        _TUNNEL_STATE["url"] = m.group(0).rstrip("/")
            except Exception:
                pass

        threading.Thread(target=_reader, daemon=True).start()
        deadline = time.time() + 25
        while time.time() < deadline:
            if _TUNNEL_STATE["url"]:
                break
            if proc.poll() is not None:
                _TUNNEL_STATE["error"] = "Cloudflared đã thoát bất ngờ"
                _TUNNEL_STATE["proc"] = None
                raise ValueError(_TUNNEL_STATE["error"])
            time.sleep(0.25)
        if not _TUNNEL_STATE["url"]:
            qr_tunnel_stop()
            raise ValueError("Hết thời gian chờ link Tunnel (kiểm tra kết nối Internet)")
        if session_id:
            db.q("UPDATE exam_sessions SET tunnel_url=? WHERE id=?", (_TUNNEL_STATE["url"], int(session_id)))
        return qr_tunnel_status()

def qr_tunnel_stop(session_id=None):
    p = _TUNNEL_STATE.get("proc")
    if p is not None:
        try:
            p.terminate()
            p.wait(timeout=3)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
    _TUNNEL_STATE["proc"] = None
    _TUNNEL_STATE["url"] = ""
    if session_id:
        db.q("UPDATE exam_sessions SET tunnel_url='' WHERE id=?", (int(session_id),))
    return {"running": False, "url": "", "installed": bool(find_cloudflared()), "error": ""}

atexit.register(qr_tunnel_stop)

__all__ = ["_TUNNEL_STATE","_TUNNEL_LOCK","find_cloudflared","ensure_cloudflared","qr_tunnel_status","qr_tunnel_start","qr_tunnel_stop"]
