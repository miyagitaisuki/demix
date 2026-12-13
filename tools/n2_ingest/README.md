# PR-N1v2 — ingest N2 từ URL công khai TQ + file local (không chạm qbank/**)

## Dựng venv (Python sẵn có, tách khỏi QBank.exe)
```
C:/Python315/python.exe -m venv tools/n2_ingest/.venv
tools/n2_ingest/.venv/Scripts/python -m pip install -r tools/n2_ingest/requirements.txt
```
(`.venv/` đã gitignore; tuyệt đối không commit raw/cleaned/db.)

## Allowlist domain (thầy tự thêm/bớt)
File `allowlist_domains.txt` đặt trong `DEMIX_N2_CORPUS_DIR` (1 domain/dòng,
`#` là ghi chú). Chỉ URL công khai thuộc domain này mới được tải; login/CAPTCHA/
domain lạ bị từ chối + test chặn.

## Chạy (mặc định dry-run, không ghi file)
```
tools/n2_ingest/.venv/Scripts/python tools/n2_ingest_cli.py --url-file urls.txt
tools/n2_ingest/.venv/Scripts/python tools/n2_ingest_cli.py --apply   # ghi 02_cleaned_json/ + manifest.csv
```

## Pipeline làm sạch (5 lỗi TQ + furigana + đối chiếu)
1. Kanji ngoài JIS X 0208 → chỉ map seed 1–1 (`seed_map.py`, ~120 chữ N2),
   đa nghĩa (`AMBIGUOUS`) hoặc ngoài seed → `disputed`. **Cấm OpenCC mù.**
2. NFC toàn văn. 3. Ngoặc về chuẩn Nhật + khoảng trắng. 4. ★ tách thành notes.
5. Giữ `<u>`; furigana chuẩn `{漢字|かな}` (sai mẫu → disputed).
Đối chiếu 2–3 nguồn cùng câu: lệch choices/answer → `disputed: lệch nguồn`.
Xuất `02_cleaned_json/<task>.json` (20 task) + `manifest.csv` (file, task,
số dòng, sha, nguồn, disputed) — vào corpus, ngoài Git.

## Test
```
C:/Python315/python.exe -m pytest tools/n2_ingest/tests -q   # fixtures synthetic + mock HTTP
```
