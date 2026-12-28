# Kịch bản test: SLA việc quá hạn

## Quy định cần kiểm tra

- Việc **chưa hoàn thành** khi hết 5 ngày làm việc sau hạn là **Không đạt SLA**. Chỉ cập nhật tiến độ thì vẫn không đạt.
- Email SLA gửi vào **ngày làm việc thứ 1, 3 và 5** sau hạn. Luồng này tách khỏi email nhắc việc, gửi cả cho người đã tắt email nhắc việc.
- Không tính thứ 7, Chủ nhật và ngày nghỉ đã khai báo ở Nhắc việc định kỳ.
- "Không đạt SLA" được ghi vào ngày làm việc thứ 6. Đây không phải trạng thái của việc: việc vẫn cập nhật được bình thường.

## Chuẩn bị

> **Chỉ test trên môi trường thử có dữ liệu thử.** Bật SLA trên server có dữ liệu thật sẽ gửi email thật cho mọi người có việc quá hạn tính từ ngày bắt đầu.

1. Tài khoản: **Admin**; **Lan** (chủ kênh); **An** và **Bình** (thành viên, không phải quản lý kênh), có email nhận được thư.
2. Tạo kênh `test-sla`, thêm An và Bình. Để quyền sửa của kênh ở mức "Mọi thành viên (toàn quyền)".
3. Trang giám sát → Chỉnh sửa cấu hình → Email:
   - Khai báo hộp thư gửi và gửi thử thành công.
   - Bật **SLA việc quá hạn: gửi email và ghi nhận**.
   - **SLA: tính việc có hạn từ ngày**: `2026-12-21`.
   - **SLA: giờ gửi email**: đặt `23:59` để lượt tự động không chạy trước khi test.
4. An vào Cài đặt → Thông báo, **tắt** email nhắc việc.

## Phần A. Test trong một buổi

Không cần chờ 5 ngày: tạo việc có hạn lùi về trước. Ngày trong bảng ứng với **ngày test là thứ Ba 29/12/2026**. Test ngày khác thì chọn hạn sao cho đúng số ngày làm việc ở cột 3, và lùi ngày bắt đầu tính SLA về trước hạn sớm nhất, trừ việc A7.

| Việc | Hạn | Ngày làm việc đã qua | Phụ trách | Trạng thái |
|---|---|---|---|---|
| A1 | 28/12/2026 | 1 | An | Đang làm |
| A2 | 25/12/2026 | 2 | An | Đang làm |
| A3 | 24/12/2026 | 3 | An | Đang làm |
| A4 | 22/12/2026 | 5 | Bình | Đang làm |
| A5 | 21/12/2026 | 6 | An | Đang làm |
| A6 | 21/12/2026 | 6 | Bình | Hoàn thành |
| A7 | 18/12/2026 | 7 | An | Đang làm |
| A8 | 21/12/2026 | 6 | (không giao) | Đang làm |

Admin mở **Công việc của tôi → SLA → Chạy ngay**.

| # | Thao tác | Kết quả đúng |
|---|---|---|
| 1 | Xem hộp thư An | Đúng 1 email, có A1 (nhắc lần 1/3) và A3 (nhắc lần 2/3), dù An đã tắt email nhắc việc. Không có A2, A5, A7 |
| 2 | Xem hộp thư Bình | Đúng 1 email, có A4 (nhắc lần 3/3), hạn chót 29/12/2026 |
| 3 | Lan mở tab SLA | "Không đạt SLA" có A5, ghi "Chưa hoàn thành" và "Chưa gửi đủ 3 email". Không có A6 (đã xong) và A7 (hạn trước ngày bắt đầu) |
| 4 | Xem cuối tab SLA của Lan | A8 nằm ở "Không tính được" |
| 5 | Admin bấm **Chạy ngay** lần nữa | Email đã gửi: 0, Không đạt SLA: 0. Không ai nhận email trùng |
| 6 | An mở tab SLA | Chỉ thấy việc của An, không có nút Miễn trừ |
| 7 | An sửa tiến độ A5 thành 80% | Lưu được. A5 vẫn "Không đạt SLA" |
| 8 | An báo hoàn thành A5 | Lưu được. A5 vẫn "Không đạt SLA", ghi "Hoàn thành muộn" |
| 9 | An sửa hạn A3 sang 15/01/2027 trên màn hình kênh | Báo chờ quản lý kênh duyệt. Hạn A3 vẫn là 24/12, mục chờ duyệt có "Đề nghị sửa «A3»" |
| 10 | An tự bấm Duyệt đề nghị đó | Bị từ chối: chỉ quản lý kênh được duyệt |
| 11 | Lan bấm Duyệt | Hạn A3 thành 15/01/2027, A3 rời khỏi danh sách đang nhắc |
| 12 | An nhắn trong kênh: "A1 dời hạn sang 20/01/2027", chờ K9 tổng hợp | Hạn A1 giữ nguyên, có đề nghị ở mục chờ duyệt |
| 13 | Lan nhắn dời hạn A4 sang 20/01/2027 | Áp dụng ngay, không cần duyệt |
| 14 | Lan bấm Miễn trừ A5 | Để trống lý do thì không lưu được. Nhập lý do: thành "Đã miễn trừ", hiện tên Lan và lý do, số đếm giảm 1 |
| 15 | Lan bấm Bỏ miễn trừ | A5 trở lại "Không đạt SLA" |

## Phần B. Test theo ngày thật

Kiểm tra lượt chạy tự động và ngày nghỉ. Đặt lại giờ gửi `08:30`. Ngày nghỉ phải có `01-01`. Tạo việc B1 giao cho An, B2 giao cho Bình, cùng hạn **25/12/2026** (tạo trước 08:30 ngày 28/12; nếu trễ hơn thì dời toàn bộ mốc theo cùng cách tính).

| Ngày | Là ngày làm việc thứ | Kết quả đúng |
|---|---|---|
| T2 28/12 | 1 | Email lần 1/3 |
| T3 29/12 | 2 | Không gửi |
| T4 30/12 | 3 | Email lần 2/3 |
| T5 31/12 | 4 | Không gửi. **Bình báo hoàn thành B2** |
| T6 01/01 đến CN 03/01 | Nghỉ | Không gửi |
| T2 04/01 | 5 | An nhận email lần 3/3. Bình không nhận |
| T3 05/01 | 6 | B1 thành "Không đạt SLA" trong **tháng 01/2027**, đủ 3/3 email. B2 không bị ghi nhận |

## Phần C. Lỗi gửi và quyền xem

| # | Thao tác | Kết quả đúng |
|---|---|---|
| 1 | Nhập sai mật khẩu hộp thư gửi, tạo việc quá hạn 1 ngày làm việc, bấm Chạy ngay | Báo có email lỗi. Tab SLA hiện lý do ở việc đó |
| 2 | Sửa lại mật khẩu, bấm Chạy ngay trong cùng ngày | Email được gửi, dòng lỗi biến mất |
| 3 | Tài khoản HR thuộc nhóm có quyền "Bảng giờ mọi dự án", không ở trong kênh | Tab SLA thấy việc không đạt của mọi dự án, không có nút Miễn trừ |
| 4 | Bỏ quyền của nhóm đó | HR chỉ còn thấy việc của mình |
| 5 | Tắt SLA | Không gửi email SLA. Thành viên lại dời được hạn việc quá hạn. Kết quả đã ghi vẫn xem được |

## Phần D. Báo cáo, file Excel và gửi theo yêu cầu

Dùng dữ liệu sau khi làm xong phần A. Hỏi Knight trong **chat riêng**, trừ D7.

| # | Thao tác | Kết quả đúng |
|---|---|---|
| D1 | Admin vào Cài đặt quản trị → Cài đặt chung, xem phần SLA việc quá hạn | Có công tắc, ngày bắt đầu, giờ gửi, kênh áp dụng. Chọn "Chỉ các kênh được chọn" mà không chọn kênh nào thì không lưu được |
| D2 | Chỉ chọn kênh `test-sla`, lưu, rồi tạo việc quá hạn ở kênh khác và bấm Chạy ngay | Việc ở kênh khác không có email và không bị ghi nhận |
| D3 | Lan mở tab SLA, bấm **Xuất Excel** | Tải về `bao-cao-sla-YYYY-MM.xlsx` có 6 sheet. Dòng Tổng ở "Theo nhân viên" bằng số dòng tương ứng ở "Chi tiết" |
| D4 | An bấm Xuất Excel | File chỉ có việc và giờ của An |
| D5 | Lan hỏi Knight: "Ai không đạt SLA tháng này?" | Số khớp tab SLA. Knight không tự tính từ hạn |
| D6 | Lan: "Xuất Excel báo cáo SLA tháng này" | Knight gửi đúng file của hệ thống, cùng số với D3 |
| D7 | Lan hỏi câu D5 **trong kênh** | Chỉ có SLA của Lan, Knight hướng dẫn hỏi ở chat riêng |
| D8 | Lan gửi file mẫu Excel của mình: "Điền số SLA tháng này vào mẫu này" | Mẫu được điền từ số của hệ thống. Cột không có dữ liệu để trống và được nêu tên. Tổng khớp D3 |
| D9 | Lan: "10 phút nữa gửi báo cáo SLA cho tôi qua email" | Lưu ngay, hiện ở tab SLA. Đến giờ Lan nhận đúng 1 email kèm Excel, sau đó lịch biến mất |
| D10 | Lan: "Ngày 3 hằng tháng gửi báo cáo SLA cho An" | Knight cho xem lại người nhận, ngày, tháng báo cáo và hỏi đồng ý. Đồng ý rồi mới lưu |
| D11 | Lan nhờ gửi tới một địa chỉ ngoài công ty, không có tài khoản | Không lưu, Knight nói rõ địa chỉ không gửi được |
| D12 | Lan bấm Hủy bỏ ở tab SLA, hoặc nhờ Knight hủy lịch D10 | Lịch biến mất, không gửi nữa |
| D13 | Không nhờ gửi gì, để qua ngày 1 và ngày 3 | Không có báo cáo nào tự gửi |
