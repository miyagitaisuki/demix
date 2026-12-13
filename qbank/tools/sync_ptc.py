"""Đồng bộ 1 lệnh toàn bộ file PTC/workflow/test từ Git repo sang OneDrive và chạy pytest.

Quy tắc an toàn SQLite + OneDrive (Đã vá Lỗ hổng 5):
- Chỉ đồng bộ mã nguồn Python/HTML tĩnh; TUYỆT ĐỐI không copy thô file ``.db``/``.db-wal``/``.db-shm``
  khi DB đang mở để tránh xung đột khóa OneDrive và hỏng WAL.
- Khi cần sao lưu database giữa ổ cục bộ và OneDrive, bắt buộc dùng ``safe_sqlite_backup()``
  sử dụng API ``sqlite3.Connection.backup()`` nguyên tử của SQLite.
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

SRC_DIR = Path(r"D:\AI\qbank\qbank")
DST_DIR = Path(r"C:\Users\miyag\OneDrive - qnu.edu.vn\ADM\1 Nhật Bản học\QBank")

FILES = [
    "app.py",
    "mcp_manifest.json",
    "ptc_client.py",
    "ptc_listening_bridge.py",
    "ptc_scope_ingest.py",
    "semantic_dedup.py",
    "quality_score.py",
    "assessment_analytics.py",
    "exam_psychometrics.py",
    "mau_nhap/mau_nhap_cau_hoi.docx",
    "mau_nhap/mau_nhap_cau_hoi.csv",
    "tools/sync_ptc.py",
    "workflows/generate_batch.py",
    "workflows/audit_bank_ai.py",
    "tests/test_dang_bai.py",
    "tests/test_ptc_client.py",
    "tests/test_assessment_platform.py",
]


def safe_sqlite_backup(src_db: str | Path, dst_db: str | Path) -> Path:
    """Sao lưu SQLite an toàn bằng ``sqlite3.Connection.backup`` (không copy file WAL thô)."""
    src_path = Path(src_db)
    dst_path = Path(dst_db)
    if not src_path.is_file():
        raise FileNotFoundError(f"Không tìm thấy DB nguồn: {src_path}")
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(src_path)) as src_con, sqlite3.connect(str(dst_path)) as dst_con:
        src_con.backup(dst_con)
    return dst_path


def sync_and_test(src: Path = SRC_DIR, dst: Path = DST_DIR, *, extra_files: list[str] | None = None) -> int:
    for rel in FILES + (extra_files or []):
        s = src / rel
        d = dst / rel
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(s, d)
        print(f"Synced: {rel}")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(dst / "tests" / "test_ptc_client.py"),
            str(dst / "tests" / "test_assessment_platform.py"),
            "-q",
        ],
        cwd=str(dst),
    )
    return proc.returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sync PTC & Assessment Platform files to OneDrive safely")
    parser.add_argument("--include-qr-ui", action="store_true", help="Đồng bộ kèm app.py và static/thi.html")
    parser.add_argument("--backup-db-to", help="Sao lưu an toàn assessment_platform.db sang đường dẫn đích")
    args = parser.parse_args()

    extras = ["app.py", "static/thi.html"] if args.include_qr_ui else None
    code = sync_and_test(extra_files=extras)
    if code == 0 and args.backup_db_to:
        db_src = DST_DIR / "data" / "assessment_platform.db"
        if db_src.is_file():
            out = safe_sqlite_backup(db_src, args.backup_db_to)
            print(f"Safe SQLite backup completed -> {out}")
    raise SystemExit(code)
