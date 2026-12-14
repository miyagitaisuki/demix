# Hướng dẫn cho mọi agent trong repo `demix` (QBank & Giáo trình)

## 1. Quy tắc Dọn rác Repo 2 lớp & Cấm `git clean -fdx` (Bắt buộc)
- **Nhịp 1 — Chặn rác TRƯỚC commit/merge (bắt buộc):**
  - Luôn chạy `git status --short` và `git diff --stat` trước khi báo xong.
  - Không xả script nháp, log, file trung gian (`scratch/`, `migration*`, `audit_*.py`, `*.orig.*`, `*.patch`, `*.tmp`, `*.bak`...) vào root repo, `qbank/data/` hay thư mục OneDrive QBank; đặt trong thư mục scratch của phiên và khóa `.gitignore` để rác không lọt vào lịch sử Git.
- **Nhịp 2 — Dọn đĩa local NGAY SAU merge:**
  - Xóa nhánh local đã merge (`git branch -d`, không dùng `-D`), dọn worktree cũ (`git worktree remove` + `git worktree prune`), xóa `scratch/` của PR vừa khép.
  - Kiểm tra `python tools/clean_repo.py --include-onedrive --prune-branches --prune-worktrees` (mặc định `--dry-run`) rồi chạy `--apply`.
- **Cấm tuyệt đối `git clean -fdx`:** Không bao giờ tự chạy lệnh này; luôn kiểm tra bằng `--dry-run` hoặc `git clean -nd` trước khi xóa bất kỳ file untracked nào.
- **Ranh giới Rust-First & 4 rào chắn `tools/clean_repo.py`:**
  1. Khóa cứng an toàn: `qbank.db`, `assessment_platform.db`, `*.db-wal`, `*.db-shm`, `.env`/`.env.*`, `media/`, `cloudflared.exe`.
  2. OneDrive `.tmp` 0 byte chỉ xóa khi `mtime > 24h`.
  3. Xoay vòng `data/backup/` chỉ đếm file `size > 0`.
  4. Khóa `realpath` (không đi xuyên symlink/junction).
  - `tools/clean_repo.py` CHỈ dùng riêng cho `demix`; tuyệt đối KHÔNG chép script `.py` sang các repo Rust (`IZUMI_STUDIO_RUST`, `IZUMI_RIG`, `IZUMI_TALK_RUST`, `zoom-zalo-grader`).

## 2. Kiểm tra đồng bộ trước khi commit
- Chạy `python tools/check_mcp_sync.py` và `python tools/check_db_sync.py` trong `qbank/`.

## 3. Quy ước Agent & Sổ Cái Tổng
- **Quy ước Agent (cập nhật 2026-12-14):** Hermes Agent chỉ còn duy nhất 1 bot là `Aoi`; `Izumi` là tên trợ lý Antigravity. Không ghi tham chiếu tới các bot đã xóa.
- Mọi sự kiện `COMMIT`, `PUSH`, `PR_OPEN`, `MERGE`, `CI_CHECK`, `SYNC`, `BLOCKED`, `NOTE` phải ghi 1 dòng vào tab `demix` trên `Sổ Cái Tổng — Quản Lý Toàn Bộ Repo`.
