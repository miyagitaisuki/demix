# Security Policy

Repo này **công khai** và chứa mã nguồn QBank + đề luyện nghe. Vui lòng đọc phần dưới trước khi mở issue.

## Báo lỗi bảo mật

- **Không** mở issue công khai cho lỗ hổng chưa được vá.
- Gửi email cho chủ repo (địa chỉ trong phần commit/`git log`) với tiêu đề bắt đầu bằng `[SECURITY]`.
- Mô tả: phiên bản (`qbank/VERSION`), bước tái hiện, ảnh hưởng dự kiến, mức độ (thấp/trung bình/cao).
- Thời gian phản hồi mục tiêu: xác nhận trong 7 ngày, bản vá hoặc hướng khắc phục trong 30 ngày.

## Phạm vi

Trong phạm vi: mã Python trong `qbank/`, `giaotrinh/`, workflow trong `.github/workflows/`, hook trong `.githooks/`, mẫu nhập/template.
Ngoài phạm vi: nội dung học thuật (câu hỏi, đáp án) — báo như issue thường; dữ liệu cá nhân của học viên do người triển khai tự chịu trách nhiệm (repo không kèm CSDL).

## Nguyên tắc bắt buộc cho người đóng góp

1. **Không commit bí mật**: token, `client_secret*.json`, `.env`, khoá PEM, CSDL `*.db`. `.gitignore` ở gốc đã chặn sẵn; nếu lỡ commit thì coi như khoá đã lộ — thu hồi ngay, không chỉ xoá file.
2. **Không commit dữ liệu thật**: kết quả thi, thông tin học viên, file ghi âm buổi học.
3. **Bật hook trước khi commit**: `git config core.hooksPath .githooks`. Hook nay **fail-closed** — thiếu `qbank/`, thiếu Python hoặc script kiểm tra đều chặn commit.
4. **Workflow GitHub Actions**: khai báo `permissions:` tối thiểu và pin action theo SHA khi thêm job mới.

## Phiên bản được hỗ trợ

Chỉ nhánh `main` (bản mới nhất trong `qbank/VERSION`) được vá bảo mật.
