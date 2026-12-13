# Dựng từ điển lindera (làm 1 lần trên máy thầy)

Wheel `lindera` trên PyPI **không kèm từ điển**. `segment.py` đọc từ điển theo
thứ tự: tham số `dictionary=` > `$LINDERA_DICTIONARY_URI` > `embedded://ipadic`.

Cách dựng IPADIC local (ví dụ):
1. Tải `mecab-ipadic-2.7.0-20070801.tar.gz` (Nara Institute) về máy.
2. Giải nén ra `D:/AI/venvs/n2ingest/share/ipadic/`.
3. Dùng hàm `lindera.build_dictionary(...)` trong venv để biên dịch, hoặc dùng
   bản đã biên dịch sẵn cho lindera 7 (thư mục chứa `lex.csv`, `matrix.def`...).
4. Set biến môi trường User: `LINDERA_DICTIONARY_URI=file:///D:/AI/venvs/n2ingest/share/ipadic`.

Kiểm tra: `D:/AI/venvs/n2ingest/Scripts/python -c "import sys;
sys.path.insert(0,'D:/AI/demix-r1/qbank/tools');
from n2_ingest.segment import tokenize; print(tokenize('図書館で本を借りました。'))"`
phải trả về các token kèm reading/pos. Khi chưa có từ điển, `tokenize` báo lỗi
rõ ràng (không bịa kết quả) — pipeline chuẩn hoá JSON vẫn chạy không cần nó.
