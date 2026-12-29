# Demo lễ tân AI nhận đặt bàn

Nói chuyện với agent qua micro trên trình duyệt. Đặt bàn hiện ở màn hình nhân viên, và máy tự so dữ liệu với 30 kịch bản thử. Dữ liệu quán là giả định.

## Chạy

Cần Python 3.11 trở lên, Chrome hoặc Edge, tai nghe có micro và khóa OpenAI.

```bash
python -m venv .venv
```

```bash
source .venv/bin/activate        # Windows: .venv\Scripts\activate
```

```bash
pip install -r requirements-reservation.txt
```

Tạo file `.env` ở thư mục gốc với một dòng `OPENAI_API_KEY=...`, rồi:

```bash
python main.py --reservation
```

Mở <http://localhost:8000>.

| Trang | Dùng để |
|---|---|
| `/` | Gọi thử, xem phụ đề, chấm cuộc gọi |
| `/staff` | Đặt bàn mới, việc cần gọi lại, khóa suất |
| `/results` | So sánh model, tải CSV |

## Thử lần đầu

1. Chạy 01-01, 02-01 và 05-01 để biết kết nối và luồng chính ổn.
2. Sửa `prompt_ja.md` nếu cần, đổi tên **Đợt thử** mỗi lần sửa để không trộn kết quả.
3. Chạy đủ 30 kịch bản cho từng model. Đạt khi đúng từ 27/30 và không có lỗi chặn.

Kịch bản chạy trên dữ liệu mẫu riêng với đồng hồ cố định (thứ Ba 12/1/2027, 14:00) và không đụng tới màn hình nhân viên. Chọn "Gọi tự do" để đặt bàn theo giờ Nhật hiện tại và thấy nó ở `/staff`.

Máy chỉ chấm dữ liệu. Người thử phải nghe để chấm lời nói. Cảnh báo "có thể đã báo xong khi chưa ghi" chỉ là gợi ý dựa trên phụ đề.

## Cách hoạt động

```
Trình duyệt ──SDP──▶ backend ──SDP + cấu hình + khóa──▶ OpenAI
Trình duyệt ◀════════ âm thanh (WebRTC) ════════▶ OpenAI
backend ◀── sideband WebSocket: phụ đề, lệnh gọi hàm ──▶ OpenAI
```

| File | Việc |
|---|---|
| `store.yaml` | Bàn giao cho agent, giờ mở cửa, quy tắc, thông tin được phép trả lời |
| `prompt_ja.md` | Chỉ dẫn cho agent |
| `jp_datetime.py` | Đổi 「来週の土曜」, 「7時」 ra ngày giờ |
| `service.py` | Quy tắc quán, tìm suất, ghi |
| `tools.py` | Các hàm model được gọi và ba chốt chặn |
| `realtime.py` | Kết nối OpenAI, giá, độ trễ |
| `scenarios.yaml` | Dữ liệu mẫu và 30 kịch bản |

Ba chốt chặn trong `tools.py`:

1. Phải gọi `prepare_action` để lấy câu đọc lại và mã, rồi mới ghi được. Nội dung đổi thì mã cũ hết hiệu lực.
2. Mã chỉ dùng được sau khi agent đã nói câu tiếp theo và khách đã nói ít nhất một lượt sau đó. Backend không hiểu khách nói gì, nên một tiếng 「はい」 đệm cũng được tính là một lượt.
3. Câu báo thành công chỉ được trả cho model sau khi DB đã ghi.

## Giới hạn

- Chưa có đăng nhập. App chỉ nghe ở `127.0.0.1`; đừng mở ra mạng.
- Không lưu âm thanh. Phụ đề, lệnh gọi hàm, tên và số điện thoại được lưu ở `data/reservation.db`; xóa file này để làm lại từ đầu.
- Mỗi lúc một cuộc gọi, tự ngắt sau 5 phút.
- Giá trong `realtime.py` tra tháng 12/2026. Đối chiếu với trang sử dụng của OpenAI trước khi dùng để báo giá.
- Thời gian chờ bắt đầu từ lúc OpenAI nhận ra khách đã ngừng nói, nên người gọi cảm thấy lâu hơn con số này một chút.

## Khi có lỗi

| Hiện tượng | Cách xử lý |
|---|---|
| OpenAI từ chối (401) | Kiểm tra `OPENAI_API_KEY` |
| Báo lỗi về `transcription`, hoặc không có phụ đề của khách | Đặt `RESERVATION_TRANSCRIBE_MODEL=gpt-4o-transcribe` (ngừng ngày 26/02/2027), hoặc để trống để tắt phụ đề |
| Chờ kết nối âm thanh quá lâu | Tường lửa hoặc VPN đang chặn WebRTC (UDP) |
| Agent tự ngắt lời | Đeo tai nghe; nếu vẫn bị, đổi `eagerness` thành `low` trong `realtime.py` |

## Test

```bash
python -m pytest tests/reservation
```

Test dùng OpenAI giả lập nên không tốn tiền. Chúng kiểm tra nghiệp vụ và phần nối dây, không kiểm tra model nghe tiếng Nhật tốt đến đâu.
