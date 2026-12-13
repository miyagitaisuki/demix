"""PR-N1: ingest N2 từ nguồn Trung Quốc (local only, không crawl).

Nguồn đọc từ ``DEMIX_N2_CORPUS_DIR`` (pilot: đề 07/2025, 12/2025, 07/2026,
Từ vựng–Ngữ pháp). OCR (yomitoku) + tách từ (lindera) đều TÙY CHỌN, lazy
import, chạy trên venv riêng (``tools/requirements-n2ingest.txt``), không
đóng gói vào QBank.exe.

Nguyên tắc cứng (4 P0 của Agi + 3 chốt của thầy):
1. Chỉ file local — từ chối URL/login/CAPTCHA.
2. Thiếu 4 PA → loại vào needs_review, cấm bịa đáp án; từng dòng qua
   ``validation.clean_question``.
3. Chỉ nạp câu tự soạn + từ vựng công cộng; ``notes`` ghi nguồn; không
   phân phối lại nội dung gốc (xem NOTICE.md — OpenJLPT CC BY-SA).
4. Dry-run mặc định; ``--apply`` kèm backup mẫu R1.5; status ``nhap``.
"""
