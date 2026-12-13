"""PR-N1v2: ingest N2 từ URL công khai TQ (allowlist) + file local 01_raw_cn/.

Vùng code: repo-root ``tools/n2_ingest/`` — KHÔNG chạm ``qbank/**`` (không sửa,
không import). Venv riêng tại ``tools/n2_ingest/.venv`` (đã gitignore), tách
khỏi QBank.exe. Tuyệt đối không commit raw/cleaned/db (corpus + venv ngoài Git).

4 P0 của Agi + 3 chốt của thầy:
1. Chỉ URL công khai trong allowlist (``DEMIX_N2_CORPUS_DIR/allowlist_domains.txt``,
   thầy tự thêm/bớt) + file local — từ chối URL lạ/login/CAPTCHA + test.
2. Thiếu 4 PA → review, cấm bịa đáp án; làm sạch không bịa chữ (ngoài seed → disputed).
3. Mỗi dòng ghi nguồn (URL/file); không phân phối lại nội dung gốc.
4. Dry-run mặc định (không ghi file); lazy import + venv riêng.
"""
