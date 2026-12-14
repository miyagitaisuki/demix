# Hướng dẫn cho mọi agent trong repo `demix` (QBank & Giáo trình)

## 1. Dọn rác repo hậu-merge & xoay vòng backup (Bắt buộc)
- **Kỷ luật file tạm:** Không xả script nháp, log, file trung gian vào root repo, `qbank/data/` hay thư mục OneDrive QBank; đặt trong thư mục scratch của phiên.
- **Trước khi commit & sau khi merge PR / hoàn tất đợt làm việc trên `main`:**
  1. Kiểm tra `git status` để dọn file nháp/tạm trước khi stage.
  2. Kiểm tra `python tools/clean_repo.py --include-onedrive --prune-branches --prune-worktrees` (mặc định `--dry-run`).
  3. Chạy `--apply` để dọn cache/build/xung đột OneDrive (`*.tmp` 0 byte chỉ xóa khi cũ >24h), xóa nhánh local đã merge (`git branch -d`), `git worktree prune`, và xoay vòng `data/backup/` (chỉ đếm file `size > 0` để giữ bản mới nhất; không đi xuyên symlink/junction).
  4. Tuyệt đối khóa an toàn: `qbank.db`, `assessment_platform.db`, `*.db-wal`, `*.db-shm`, `.env`/`.env.*`, `media/`, `cloudflared.exe`.

## 2. Kiểm tra đồng bộ trước khi commit
- Chạy `python tools/check_mcp_sync.py` và `python tools/check_db_sync.py` trong `qbank/`.

## 3. Sổ Cái Tổng
- Mọi sự kiện `COMMIT`, `PUSH`, `PR_OPEN`, `MERGE`, `CI_CHECK`, `BLOCKED`, `NOTE` phải ghi 1 dòng vào tab `demix` trên `Sổ Cái Tổng — Quản Lý Toàn Bộ Repo`.
