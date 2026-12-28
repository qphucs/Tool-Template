# Cấu hình máy chủ bản quyền

## Cấu hình Neon và web server

Chạy `license_server/schema.sql` trong SQL Editor của Neon. Trong thư mục `ai-video-studio`, tạo hoặc cập nhật `.env.local`:

```env
DATABASE_URL=<chuỗi-kết-nối-Neon>
```

Restart Next.js after updating `.env.local`. The license admin page automatically loads and manages licenses from the database. Admin API routes accept only localhost and private network hosts; do not expose the admin page publicly.

## Ứng dụng desktop

Tool CapCut desktop không còn hỏi key bản quyền: bấm đúp `Mo Tool.bat` ở thư mục gốc là mở thẳng tool, không cần bật máy chủ này. Máy chủ và trang quản trị key vẫn giữ lại cho web.

## Dùng trên máy khách qua Internet

Khi phát hành desktop app cho máy khác, triển khai Next.js lên host có HTTPS và Neon access. Đặt biến `CAPCUT_LICENSE_API_URL` trên máy khách thành URL HTTPS đầy đủ, ví dụ:

```text
https://ten-mien-cua-ban/api/license/validate
```

API nhận `POST application/json`:

```json
{"app":"capcut-tool","license_key":"<key-da-cap>"}
```

Key hợp lệ trả `valid: true`; key sai, hết hạn hoặc bị thu hồi trả `valid: false` với thông báo chung. API lưu SHA-256 của key và không ghi key thô vào database. Không dùng URL PostgreSQL làm `CAPCUT_LICENSE_API_URL`.

## Khóa key theo một thiết bị

Bản cập nhật schema thêm cột `bound_device_hash`. Chạy lại `license_server/schema.sql` trong Neon trước khi dùng phiên bản desktop mới. Lần xác thực thành công đầu tiên sẽ gắn key vào máy đó; các lần xác thực sau chỉ thành công trên cùng thiết bị. API chỉ nhận mã băm định danh thiết bị, không nhận MachineGuid thô. Không hỗ trợ chuyển key đã kích hoạt sang máy khác; cần cấp key mới cho máy mới.

Trong desktop app, tab **1. Học mẫu** có ô **Hướng dẫn AI khi chọn project để học**. Nội dung lưu cục bộ trong `data/settings.json` và được dùng trong bước AI chọn project. Phần phân tích timeline, beat và ô thay vẫn do bộ học công thức trong app thực hiện. Cần cấu hình model trong chính desktop app nếu muốn AI dùng hướng dẫn này.
