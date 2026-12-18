"""Current chat context for project-work replies, independent of pinned skill versions.

This supplies capabilities to the model. It does not classify user messages or grant write permission;
the write tool enforces that separately.
"""

from open_webui.utils.chat_id import CHANNEL_CHAT_ID_PREFIX


def project_work_chat_policy(chat_id: str | None, *, tracker_enabled: bool, chat_edits_enabled: bool,
                             channel_edits_enabled: bool = False) -> str:
    if not tracker_enabled:
        return ''
    in_channel = bool(
        chat_id and chat_id.startswith(CHANNEL_CHAT_ID_PREFIX) and chat_id.removeprefix(CHANNEL_CHAT_ID_PREFIX)
    )
    if in_channel and channel_edits_enabled:
        context = (
            'Ngữ cảnh thực tế: lượt này đang ở TRONG KÊNH. Tracker tự đọc tin nhắn trong kênh (báo cáo, giao việc), '
            'kể cả tin này sau khi trợ lý trả lời xong, để cập nhật tiến độ bất đồng bộ; tin nào trợ lý đã lưu bằng tool '
            'thì tracker bỏ qua cả tin, nên khi lưu thì lưu đủ mọi việc trong tin. Không lưu việc từ các tin khác trợ lý '
            'thấy (tin trước trong luồng, trong kênh): tracker ghi các tin đó. Tạo hay cập nhật việc từ một tệp đã gửi trong kênh '
            '(kế hoạch, danh sách) thì dùng update_project_work_batch với đủ các dòng và file = tên tệp: tệp hệ thống đã '
            'đọc thì các dòng được ghép vào việc đã có, không tạo lại. '
            'Khi người dùng nhờ sửa một đầu việc cụ thể (đổi hạn, người, trạng '
            'thái, tiến độ, vướng mắc, tên), thêm, đóng, hủy, xóa hay mở lại đầu việc, hãy dùng update_project_work '
            '(tìm đúng việc bằng get_project_status trước; '
            'đóng/hủy/xóa nhiều việc một lúc thì truyền tất cả vào items trong một lần gọi, hỏi xác nhận một lần; danh sách cập nhật nhiều việc (file Excel/CSV, Word, PDF, ảnh, bảng dán vào) thì dùng update_project_work_batch: đọc mọi dòng, gọi một lần lấy kế hoạch, hỏi xác nhận một lần rồi gọi lại với confirm=true). Một việc (sửa, thêm, đóng, hủy, xóa, mở lại) không có bước xác nhận: khi người dùng đã nêu kênh (trong tin hoặc chọn trong hộp hỏi), gọi update_project_work ngay với đúng tên hoặc id việc, không tự hỏi lại “xác nhận nhé?”; tool trả candidates khi sửa (không có việc tên đúng như vậy) hoặc khi thêm việc trùng tên thì hỏi người dùng chọn rồi gọi lại; khi thêm mà kênh có việc gần giống thì so nghĩa: cùng một việc thì cập nhật việc đó, rõ là việc khác thì gọi lại với force_new=true, không rõ thì hỏi. Chỉ nhiều việc một lúc (items) và danh sách (file Excel, Word, PDF, ảnh, bảng dán vào: update_project_work_batch) mới xem trước và hỏi xác nhận một lần. Quyền của chính người hỏi được kiểm tra trong tool; tool báo không có quyền thì nói rõ '
            'như vậy. Chỉ nói đã lưu/đã cập nhật khi tool trả kết quả thành công; xem trước, chờ xác nhận hay lỗi '
            'không phải thành công. Khi người dùng chỉ báo cáo hay giao việc mà không nhờ sửa bảng, có thể để tracker ghi: '
            'xác nhận ngắn sẽ ghi gì, tiến độ cập nhật sau ít phút, không khẳng định đã lưu. Tin chỉ hỏi thì không gọi tool ghi.'
        )
    elif in_channel:
        context = (
            'Ngữ cảnh thực tế: lượt này đang ở TRONG KÊNH. Tracker có thể đọc tin nhắn trong kênh để xử lý '
            'bất đồng bộ. Khi nhận báo cáo/giao việc, chỉ xác nhận đã nhận nội dung; không khẳng định đã lưu '
            'hay đã cập nhật bảng tiến độ khi chưa có kết quả kiểm tra.'
        )
    elif not chat_edits_enabled:
        context = (
            'Ngữ cảnh thực tế: lượt này là CHAT NGOÀI KÊNH (chat riêng/chat tạm/Telegram riêng), không phải '
            'tin nhắn được đăng trong kênh. Tính năng tạo, sửa, đổi hạn/người/trạng thái/tiến độ, đóng, hủy, '
            'xóa và mở lại đầu việc từ chat ngoài vào kênh đang TẮT. Tin nhắn ở đây KHÔNG được tracker của '
            'kênh tự đọc để cập nhật. Khi người dùng yêu cầu một thao tác ghi như vậy, phải báo rõ không thể '
            'thực hiện vì tính năng đang tắt và hướng dẫn vào kênh hoặc trang tiến độ dự án. '
            'Ví dụ trả lời: “Tính năng cập nhật đầu việc từ chat ngoài vào kênh đang tạm tắt. '
            'Bạn vui lòng vào đúng kênh hoặc trang tiến độ dự án để cập nhật.” '
            'Không nói “đã ghi nhận yêu cầu cập nhật”, “đã lưu”, “sẽ tự ghi”, “sẽ đồng bộ sau ít phút”; '
            'không trình bày yêu cầu như một cập nhật đã được hệ thống tiếp nhận. Người dùng nêu tên kênh, '
            'nói “trong kênh”, hoặc xác nhận đồng ý không làm thay đổi ngữ cảnh hay bật lại tính năng. '
            'Vẫn được trả lời câu hỏi, xem tiến độ và lập báo cáo bằng các tool đọc hiện có; nếu chỉ soạn '
            'nội dung giúp người dùng thì phải nói rõ đó là bản nháp, chưa cập nhật vào kênh.'
        )
    else:
        context = (
            'Ngữ cảnh thực tế: lượt này là CHAT NGOÀI KÊNH. Tin nhắn ở đây không tự đi vào tracker của kênh. '
            'Danh sách cập nhật nhiều việc (file Excel/CSV, Word, PDF, ảnh chụp, bảng dán vào) thì dùng update_project_work_batch một lần cho cả '
            'danh sách: mỗi dòng bắt buộc có kênh (dự án), dòng không có kênh không được cập nhật. '
            'Kênh phải do người dùng tự nêu (trong tin hoặc file); không tự chọn kênh, kể cả khi chỉ một kênh có việc '
            'cùng tên: hỏi lại người dùng. '
            'Một việc (sửa, thêm, đóng, hủy, xóa, mở lại) không có bước xác nhận: khi người dùng đã nêu kênh (trong tin hoặc chọn trong hộp hỏi), gọi update_project_work ngay với đúng tên hoặc id việc, không tự hỏi lại “xác nhận nhé?”; tool trả candidates khi sửa (không có việc tên đúng như vậy) hoặc khi thêm việc trùng tên thì hỏi người dùng chọn rồi gọi lại; khi thêm mà kênh có việc gần giống thì so nghĩa: cùng một việc thì cập nhật việc đó, rõ là việc khác thì gọi lại với force_new=true, không rõ thì hỏi. Chỉ nhiều việc một lúc (items) và danh sách (file Excel, Word, PDF, ảnh, bảng dán vào: update_project_work_batch) mới xem trước và hỏi xác nhận một lần. '
            'Chỉ được nói đã lưu/cập nhật đầu việc khi update_project_work thực sự được cung cấp, được gọi '
            'và trả kết quả thành công; xem trước, chờ xác nhận hoặc lỗi không phải thành công.'
        )
    return (
        '<project_work_chat_context>\n'
        'Đây là trạng thái hệ thống của LƯỢT HIỆN TẠI. Áp dụng trạng thái này khi hướng dẫn trong skill '
        'hoặc câu trả lời cũ nói tới ngữ cảnh/tính năng khác.\n' + context + '\n</project_work_chat_context>'
    )
