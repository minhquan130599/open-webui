"""Current chat context for project-work replies, independent of pinned skill versions.

This supplies capabilities to the model. It does not classify user messages or grant write permission;
the write tool enforces that separately.
"""

from open_webui.utils.chat_id import CHANNEL_CHAT_ID_PREFIX


def project_work_chat_policy(chat_id: str | None, *, tracker_enabled: bool, chat_edits_enabled: bool) -> str:
    if not tracker_enabled:
        return ''
    in_channel = bool(
        chat_id and chat_id.startswith(CHANNEL_CHAT_ID_PREFIX) and chat_id.removeprefix(CHANNEL_CHAT_ID_PREFIX)
    )
    if in_channel:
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
            'Chỉ được nói đã lưu/cập nhật đầu việc khi update_project_work thực sự được cung cấp, được gọi '
            'và trả kết quả thành công; xem trước, chờ xác nhận hoặc lỗi không phải thành công.'
        )
    return (
        '<project_work_chat_context>\n'
        'Đây là trạng thái hệ thống của LƯỢT HIỆN TẠI. Áp dụng trạng thái này khi hướng dẫn trong skill '
        'hoặc câu trả lời cũ nói tới ngữ cảnh/tính năng khác.\n' + context + '\n</project_work_chat_context>'
    )
