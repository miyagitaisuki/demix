"""Cập nhật từ GitHub Releases (tách từ app.py — R3b bước 4, module lá).

Không phụ thuộc db/tasks; state qua `runtime.*` tại call time.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib import request as urlreq

import runtime
from config import *  # noqa: F401,F403  hằng nghiệp vụ

UPDATE_REPO = os.environ.get("QBANK_UPDATE_REPO", "miyagitaisuki/demix")

UPDATE_TAG_PREFIX = "qbank-v"  # release của QBank có tag dạng qbank-v1.2.3

UPDATE_ASSET = "QBank.exe"

UPDATE_MCP_ASSET = "QBankMCP.exe"  # MCP server đi kèm; có trong release thì cập nhật cùng lúc

UPDATE_HOSTS = ("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com")

UPDATE_DIR = os.path.join(runtime.DATA_DIR, "data", "update")  # file tải về tạm, nằm cạnh dữ liệu nên không mất khi cập nhật

def read_version():
    try:
        with open(os.path.join(runtime.RES_DIR, "VERSION"), encoding="utf-8") as f:
            return f.read().strip() or "0.0.0"
    except OSError:
        return "0.0.0"

def parse_version(v):
    """'1.2.3' hoặc 'qbank-v1.2.3' thành (1, 2, 3); không đọc được thì None."""
    m = re.fullmatch(r"(?:qbank-)?v?(\d+)\.(\d+)\.(\d+)", (v or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None

def safe_download_url(url):
    """Chỉ tải từ HTTPS và các máy chủ file của GitHub."""
    u = urlparse(url or "")
    return u.scheme == "https" and (u.hostname or "") in UPDATE_HOSTS

def pick_update(releases, current):
    """Chọn bản mới nhất (bỏ qua nháp, bản thử, tag không phải qbank-v*, release thiếu QBank.exe).
    Trả về dict nếu mới hơn bản đang chạy, không thì None."""
    cur = parse_version(current)
    best = None
    for r in releases:
        tag = r.get("tag_name") or ""
        ver = parse_version(tag)
        if r.get("draft") or r.get("prerelease") or ver is None or not tag.startswith(UPDATE_TAG_PREFIX):
            continue
        asset = next((a for a in r.get("assets") or [] if a.get("name") == UPDATE_ASSET), None)
        if asset is None or not safe_download_url(asset.get("browser_download_url")):
            continue
        if best is None or ver > best[0]:
            best = (ver, asset, r)
    if best is None or cur is None or best[0] <= cur:
        return None
    ver, asset, r = best
    mcp = next((a for a in r.get("assets") or [] if a.get("name") == UPDATE_MCP_ASSET
                and safe_download_url(a.get("browser_download_url"))), None)
    return {"version": ".".join(map(str, ver)), "url": asset["browser_download_url"],
            "size": asset.get("size") or 0, "digest": asset.get("digest") or "", "notes": r.get("body") or "",
            "mcp": {"url": mcp["browser_download_url"], "size": mcp.get("size") or 0,
                    "digest": mcp.get("digest") or ""} if mcp else None}

def fetch_releases():
    req = urlreq.Request(f"https://api.github.com/repos/{UPDATE_REPO}/releases?per_page=30",
                         headers={"Accept": "application/vnd.github+json", "User-Agent": "QBank-updater"})
    with urlreq.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))

def latest_update():
    try:
        releases = fetch_releases()
    except (URLError, HTTPError, OSError, ValueError) as e:
        raise UpdateError(f"Không kiểm tra được bản cập nhật ({e}). Hãy kiểm tra kết nối mạng.")
    return pick_update(releases, APP_VERSION)

def can_self_update():
    """Chỉ tự thay file khi đang chạy QBank.exe đóng gói trên Windows."""
    return bool(getattr(sys, "frozen", False)) and os.name == "nt"

def check_update():
    upd = latest_update()
    return {"current": APP_VERSION, "available": upd is not None,
            "latest": upd["version"] if upd else APP_VERSION,
            "notes": upd["notes"] if upd else "", "can_install": can_self_update(), "releases_url": RELEASES_PAGE}

def download_update(upd, name="QBank.new.exe"):
    os.makedirs(UPDATE_DIR, exist_ok=True)
    new_path = os.path.join(UPDATE_DIR, name)
    h, size = hashlib.sha256(), 0
    try:
        with urlreq.urlopen(urlreq.Request(upd["url"], headers={"User-Agent": "QBank-updater"}), timeout=60) as resp, \
                open(new_path, "wb") as f:
            while chunk := resp.read(1 << 16):
                f.write(chunk)
                h.update(chunk)
                size += len(chunk)
    except (URLError, HTTPError, OSError) as e:
        raise UpdateError(f"Tải bản cập nhật thất bại ({e}).")
    with open(new_path, "rb") as f:
        head = f.read(2)
    digest = upd.get("digest") or ""
    bad = head != b"MZ" or (upd["size"] and size != upd["size"]) or (
        digest.startswith("sha256:") and digest[len("sha256:"):] != h.hexdigest())
    if bad:
        os.remove(new_path)
        raise UpdateError("File tải về không đúng (sai định dạng, kích thước hoặc checksum). Đã hủy cập nhật.")
    return new_path

def swap_exe(new_path, current_path):
    """Windows cho đổi tên file .exe đang chạy nhưng không ghi đè được: đổi bản cũ thành .old rồi đưa bản mới vào chỗ cũ."""
    old_path = current_path + ".old"
    if os.path.exists(old_path):
        os.remove(old_path)  # bản .old của lần cập nhật trước, không còn chạy
    os.replace(current_path, old_path)
    try:
        os.replace(new_path, current_path)
    except OSError:
        os.replace(old_path, current_path)  # lỗi thì trả lại bản cũ
        raise
    return old_path

def swap_mcp_exe(new_path, target):
    """Đưa QBankMCP.exe mới vào cạnh QBank.exe (Claude đang chạy bản cũ vẫn được: đổi tên được file đang chạy).
    Lỗi không làm hỏng lần cập nhật app; bản mới có hiệu lực khi khởi động lại Claude."""
    try:
        if os.path.exists(target):
            swap_exe(new_path, target)
        else:
            os.replace(new_path, target)
        return True
    except OSError:
        return False

def install_update():
    if not can_self_update():
        raise ValueError("Chỉ cập nhật tự động khi chạy QBank.exe trên Windows. Hãy tải bản mới từ trang Releases.")
    upd = latest_update()
    if upd is None:
        raise ValueError("Đang là bản mới nhất, không có gì để cài.")
    auto_backup()  # sao lưu dữ liệu của hôm nay trước khi thay file
    new_path = download_update(upd)
    mcp_new = download_update(upd["mcp"], "QBankMCP.new.exe") if upd.get("mcp") else None  # tải đủ rồi mới thay
    swap_exe(new_path, sys.executable)
    if mcp_new:
        swap_mcp_exe(mcp_new, os.path.join(os.path.dirname(sys.executable), UPDATE_MCP_ASSET))
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([sys.executable, "--after-update"], close_fds=True, creationflags=flags)
    return upd["version"]

def cleanup_old_exe():
    """Xóa bản .old của lần cập nhật trước (nếu đã tắt được)."""
    if getattr(sys, "frozen", False):
        for old in (sys.executable + ".old",
                    os.path.join(os.path.dirname(sys.executable), UPDATE_MCP_ASSET + ".old")):
            try:
                os.remove(old)
            except OSError:
                pass


__all__ = ["UPDATE_REPO","UPDATE_TAG_PREFIX","UPDATE_ASSET","UPDATE_MCP_ASSET","UPDATE_HOSTS","UPDATE_DIR","read_version","parse_version","safe_download_url","pick_update","fetch_releases","latest_update","can_self_update","check_update","download_update","swap_exe","swap_mcp_exe","install_update","cleanup_old_exe"]
