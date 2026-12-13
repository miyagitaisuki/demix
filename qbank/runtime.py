"""State đường dẫn của QBank — nguồn duy nhất, đọc TẠI THỜI ĐIỂM GỌI (R3a).

Test patch `runtime.DB_PATH` để chạy trên CSDL tạm; module khác đọc qua `import runtime`
rồi `runtime.DB_PATH` trong thân hàm. CẤM `from runtime import DB_PATH` ở top-level.
"""

from __future__ import annotations

import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
if getattr(sys, "frozen", False):  # PyInstaller: tài nguyên trong _MEIPASS, dữ liệu cạnh .exe
    RES_DIR = sys._MEIPASS
    DATA_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    RES_DIR = DATA_DIR = BASE

DB_PATH = os.path.join(DATA_DIR, "data", "qbank.db")
TPL_DIR = os.path.join(DATA_DIR, "templates")
MEDIA_DIR = os.path.join(DATA_DIR, "data", "media")
STATIC = os.path.join(RES_DIR, "static")

PORT = int(os.environ.get("QBANK_PORT", "8765"))  # R3b: cổng HTTP (chuyển từ app.py)


def reset(data_dir: str | None = None, res_dir: str | None = None) -> None:
    """Đặt lại gốc dữ liệu/tài nguyên (test và chạy portable)."""
    global DATA_DIR, RES_DIR, DB_PATH, TPL_DIR, MEDIA_DIR, STATIC
    if data_dir:
        DATA_DIR = data_dir
    if res_dir:
        RES_DIR = res_dir
    DB_PATH = os.path.join(DATA_DIR, "data", "qbank.db")
    TPL_DIR = os.path.join(DATA_DIR, "templates")
    MEDIA_DIR = os.path.join(DATA_DIR, "data", "media")
    STATIC = os.path.join(RES_DIR, "static")


def ensure_dirs() -> None:
    for path in (os.path.dirname(DB_PATH), MEDIA_DIR, TPL_DIR):
        os.makedirs(path, exist_ok=True)
