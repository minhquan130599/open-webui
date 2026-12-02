# Kiến trúc xử lý nguồn và kế hoạch thao tác

Nhánh triển khai: `feature/tracker-evidence-pipeline`. Điểm vào vẫn là worker hiện có trong `service.py`.
`TRACKER_EVIDENCE_PIPELINE=true` là mặc định của nhánh này. Không cần thêm bảng database: các trường mới nằm
trong JSON trạng thái và bản ghi lịch sử hiện có. Việc đổi nhánh không tự sửa các đầu việc sai đã có.

## Đường đi dữ liệu

```mermaid
flowchart LR
    A[Tin nhắn và tệp] --> B[Đóng gói nguồn có địa chỉ]
    B --> C{Khối nguồn đã xử lý và còn hợp lệ?}
    C -->|Có| D[Dùng lại liên kết đã kiểm tra]
    C -->|Chưa| E[LLM lập kế hoạch]
    E --> F[Kiểm tra hợp đồng và chạy thử trên bản sao]
    F --> G[LLM rà soát ngữ nghĩa và độ bao phủ]
    G --> H[Kiểm tra kế hoạch cuối]
    H --> I[Áp dụng trên bản sao]
    D --> J[Kế hoạch cho phần tin nhắn]
    I --> J
    J --> K[Ghi trạng thái và biên nhận trong một giao dịch]
```

LLM quyết định có đầu việc hay không, quan hệ giữa các việc, người thực hiện, trạng thái và ý nghĩa của số liệu.
Luồng mới không dùng regex, từ khóa, độ giống tên hoặc danh sách câu chào để nhận biết/ghép đầu việc. Chẳng hạn,
tin `ok` vẫn được đưa đến model. Việc bỏ tin do tài khoản tự động, kiểm tra quyền đọc tệp và chọn parser theo định
dạng là kiểm tra dữ liệu/quyền, không phải nhận biết nghiệp vụ.

Code kiểm tra những điều có thể xác định chính xác: schema, ID tồn tại, tên tài khoản đi cùng ID, alias đã khai báo,
trích dẫn có nguyên văn trong nguồn, kiểu dữ liệu, ngày giờ, phạm vi thao tác và tính nhất quán của kết quả. Code
không tự đổi một tỷ lệ thành tiến độ hoặc đoán người báo cáo là người được giao. Các kiểm tra hợp đồng không chứng
minh model đã hiểu đúng; vì vậy kế hoạch hợp lệ về cấu trúc vẫn được rà soát ngữ nghĩa trước khi áp dụng.

## Đầu vào

`evidence_sources.py` chỉ đọc và đóng gói nguồn:

- XLSX/XLSM đọc trực tiếp tệp gốc, giữ sheet, số dòng, tọa độ ô, giá trị, công thức và vùng gộp. Không đợi OCR/text
  pipeline và không gọi LLM để đọc workbook. Duyệt các ô lưu thực tế, tránh quét một hình chữ nhật khổng lồ do định dạng.
- CSV/TSV đọc bằng parser bảng. XLS/XLSB/ODS đi qua adapter pandas sẵn có; mức giữ công thức/vùng gộp không bằng XLSX.
- Văn bản tài liệu chia thành các đoạn có offset, không lấy mẫu rồi bỏ phần cuối. DOCX/PDF vẫn phụ thuộc chất lượng
  text mà file pipeline cung cấp. Ảnh qua bước chép chữ của vision rồi đưa vào cùng luồng nguồn.
- Workbook chia tối đa 40 dòng hoặc khoảng 16.000 ký tự dữ liệu mỗi khối. Các giới hạn là vận chuyển dữ liệu,
  không phải điều kiện chọn dòng có việc. Dòng mở đầu và dòng ngay trước khối được giữ làm ngữ cảnh, không được
  code coi mặc định là header. Ô dài đơn lẻ được giữ nguyên, nên có thể cần xử lý riêng nếu vượt cửa sổ model.

Mỗi lượt model nhận nguồn, ID và tên người có trong kênh, ứng viên đầu việc, danh sách chờ/đã đóng, cấu hình vai trò,
ngày của nguồn và JSON Schema đầu ra. Tên người ngoài danh sách được giữ trong `owners.unresolved`; model không
được gán một UUID khác để điền cho đủ. `owners.account_names` bắt buộc khớp đúng tên tài khoản của từng ID.

Khi toàn bộ danh sách việc vượt ngân sách prompt, tìm ứng viên bằng embedding, không quay về ghép từ khóa.
Danh sách chờ và kho đã đóng cũng dùng chung ngân sách. Nếu embedding không có, model nhận một phần danh sách
kèm số lượng không hiển thị; nguồn không đủ để xác định việc phải chuyển chờ xác nhận.

## Đầu ra và áp dụng

`Plan` gồm `operations`, `outcomes` cho từng nguồn và `row_outcomes` cho từng dòng bảng. Ví dụ rút gọn:

```json
{
  "operations": [{
    "ref": "new_A",
    "action": "create",
    "changes": {"ten": "Chuẩn hóa tài liệu", "trang_thai": "dang_lam"},
    "owners": {
      "user_ids": ["account-id"],
      "account_names": {"account-id": "Tên tài khoản đầy đủ"}
    },
    "evidence": [{"source": "m1", "quote": "chuẩn hóa tài liệu"}],
    "reason": "Nguồn giao phần việc này"
  }],
  "outcomes": [{
    "source": "m1", "kind": "operations", "operation_refs": ["new_A"], "reason": "Tạo việc"
  }]
}
```

Code cấp ID thật cho `new_A`. Thao tác sau trong cùng kế hoạch có thể dùng `target="new_A"`. Không chấp nhận
ID tự bịa như số thứ tự `1`, `4`. Không ghép hai việc chỉ vì cùng tên. `reopen` giữ ID, `repeat` tạo ID mới.

`update` có thể nêu danh sách ID, hoặc model chọn `scope` trên quan hệ có cấu trúc: ID người phụ trách, nhóm,
trạng thái, địa chỉ nguồn `msg:/file:` hoặc toàn kênh. Code áp dụng truy vấn đó trên toàn bộ trạng thái, theo thứ tự
thao tác, không chỉ top-k ứng viên. Điều kiện khác loại kết hợp AND; nhiều giá trị trong cùng trường kết hợp OR.
Phạm vi không khớp việc nào bị chặn. Chọn đúng ý nghĩa của phạm vi vẫn là trách nhiệm của LLM.

Người phụ trách, đầu mối và người phối hợp là các trường riêng. Không chạy lại bộ ghép tên cũ sau kế hoạch; việc
thành viên gia nhập kênh cũng không được tự thay đổi các ID đã xác định bởi luồng mới.

Mỗi lượt có một lần lập kế hoạch và một lần rà soát ngữ nghĩa, mỗi giai đoạn sửa hợp đồng tối đa một lần nếu lỗi.
Chỉ kế hoạch cuối được áp dụng. Một kế hoạch không hợp lệ sau sửa không ghi dở dang: nguồn được giữ trong danh
sách chờ, cùng lỗi và câu trả lời model. Lỗi kết nối/đọc nguồn để worker chạy lại, không đánh dấu nguồn đã xong.
Dòng bảng cần xác nhận cũng tạo mục chờ và ngăn lưu cache cho lần diễn giải đó.

Biên nhận ghi ID, thao tác, bằng chứng, lý do, trạng thái áp dụng và dữ liệu trước/sau. Lịch sử lưu cả câu trả lời
nguyên bản, kế hoạch đã parse, giai đoạn, thời gian và lỗi kiểm tra để phân biệt lỗi model với lỗi áp dụng code.
Prompt của bước chat chỉ nhận bản rút gọn kết quả tệp; lịch sử kiểm toán giữ đầy đủ.

`context_changes` cập nhật tổng quan, quyết định, rủi ro và bước tiếp theo bằng các thay thế tường minh có bằng
chứng. Model nhận đầy đủ giá trị cũ và schema của các danh sách này, phải giữ các mục không liên quan. Không có
thay đổi thì giữ nguyên; code không ghép chúng theo độ giống câu chữ. Thay đổi phần tổng quan cũng làm mất hiệu
lực cache diễn giải phụ thuộc trạng thái đó.

Trước commit, worker kiểm tra lại phiên bản trạng thái và phiên bản tin nhắn đã đọc. Nếu người dùng sửa dữ liệu
trong lúc model chạy, bỏ kết quả cũ và xếp chạy lại, giữ watermark. Các kiểm thử đồng thời hiện chạy trên SQLite;
vẫn cần thử tải và giao dịch đồng thời trên PostgreSQL trước khi đưa lên diện rộng.

## Cache và số lần gọi model

Có hai lớp: cache dữ liệu đọc theo hash tệp/phiên bản parser và cache kế hoạch đã rà soát theo khối nguồn, prompt,
phiên bản kiến trúc và ngữ cảnh. Cache kế hoạch chỉ dùng lại khi các việc đã liên kết còn tồn tại và nội dung chưa
đổi. Nguồn phụ thuộc ngày/giờ phải giữ cùng mốc thời gian; nguồn độc lập thời gian có thể dùng lại khi gửi bản giống
nhau. Đổi ngữ cảnh đầu bảng, phần nối tiếp hoặc cấu hình liên quan làm mất hiệu lực cache.

Không dùng sự khác nhau của ô để đoán loại thao tác. Khối thay đổi được đưa lại cho LLM. Các khối không đổi được
dùng lại theo liên kết ID đã kiểm tra, đồng thời bổ sung nguồn mới. Cache trong trạng thái giới hạn 512 mục;
biên nhận đầy đủ nằm trong lịch sử, không bị xóa theo việc loại cache.

Với B khối chưa có cache và một đoạn chat, bình thường có `2B + 2` lần gọi model: lập/rà soát từng khối, rồi
lập/rà soát tin nhắn. Khi có tệp ở các thời điểm khác nhau, chat trước tệp sau được áp dụng trước để giữ thứ tự
thời gian; mỗi đoạn chat cần 2 lượt. Không gom tất cả tệp lên trước toàn bộ tin nhắn.
Khi toàn bộ khối dùng lại được, chỉ còn 2 lần cho tin nhắn. Số này chưa tính sửa hợp đồng, continuation, lỗi mạng
và OCR ảnh. Các khối hiện chạy tuần tự để khối sau nhìn thấy kết quả trước; nhiều kênh vẫn dùng hàng đợi/lease hiện có.

Đo đọc trực tiếp trên W ngày 02/12/2026: `SOCMR_HT_Ke_hoach_trien_khai_v3.6.2.xlsx`, 25.009 byte, 107 dòng có dữ liệu,
5 khối, khoảng **0,49 giây**. Đây chỉ là đọc và đóng gói, không phải benchmark LLM toàn file. Log cũ ghi khoảng
757 giây cho cả lô có file này và 29 lượt model. Không suy ra mức tăng tốc toàn tuyến từ số đọc 0,49 giây.

## Kiểm tra và triển khai

Các test mới: `test_evidence.py`, `test_evidence_worker.py`, `test_evidence_media.py`. Bộ test cũ chủ động chọn
đường legacy qua fixture vì các câu trả lời giả của chúng dùng schema delta cũ. Khi chạy test database, luôn đặt
`DATA_DIR` vào thư mục scratch riêng. Ví dụ từ thư mục `backend` với môi trường dependency đầy đủ:

```powershell
$env:DATA_DIR = Join-Path $env:TEMP ('tracker-tests-' + [guid]::NewGuid())
$env:WEBUI_SECRET_KEY = 'local-test-only'
$env:USE_SLIM_DOCKER = 'true'
python -m pytest open_webui/tracker/tests/test_evidence.py open_webui/tracker/tests/test_evidence_worker.py open_webui/tracker/tests/test_evidence_media.py -q
```

Kết quả trên máy phát triển ngày 02/12/2026:

- **57 test mới qua**; Ruff của các module/test mới và `git diff --check` qua.
- Lượt hồi quy mở rộng: **152 qua, 8 lỗi, 1 bỏ qua**. Đối chiếu cùng bộ trên HEAD trước sửa:
  **96 qua, đúng cùng 8 lỗi, 1 bỏ qua**. Lượt này chạy trước khi bổ sung test thứ tự chat/tệp cuối cùng;
  sau đó toàn bộ 57 test mới được chạy lại và qua.
- Không tính `test_perf_monitor.py` trong lượt đối chiếu trên vì môi trường test cục bộ thiếu các dependency
  router/retrieval của module đó. Tám lỗi có sẵn nằm trong `test_mywork` (4), `test_llm_failover` (1),
  `test_report` (1), `test_tracker` (2); không ghi nhận chúng là lỗi mới của kiến trúc.
- Thử LLM thật bằng một tiến trình Python riêng trên W, nạp module mới trong bộ nhớ, tắt ghi telemetry và không
  gọi hàm ghi tracker. Tin `93c0b769-40ac-4289-8e6b-3d5117f62ea6` ghi nhận phần system đã hoàn thành với tên
  Thiết nhưng không gán một ID người khác khi Thiết vắng trong danh sách, đồng thời giữ phần advance tiếp theo.
  Lượt cuối khoảng 57 giây, gồm lập kế hoạch và rà soát; đây là một ca kiểm tra, không phải SLA.
- Tin `b953987f-de13-46cb-badb-879ba6d7fc71` được chuyển chờ xác nhận trong lượt thử sau sửa hợp đồng người
  phụ trách; không tự gán các việc nghiệp vụ cho tài khoản Knight. Cần đối chiếu thêm với toàn bộ lịch sử/tệp
  của kênh để phân biệt việc cần làm và việc đã hoàn thành. Không coi hai ca đơn lẻ này là bộ đánh giá độ chính xác.

Các kiểm thử giả lập model kiểm tra tính đúng của việc kiểm tra/áp dụng kế hoạch và cache. Chúng không đo khả
năng hiểu tiếng Việt của LLM. Hiện chưa chạy benchmark LLM toàn bộ workbook hoặc toàn bộ danh sách kênh rà soát.

Rollback code path bằng `TRACKER_EVIDENCE_PIPELINE=false` rồi restart worker. Cấu hình này bật lại bộ nhận biết cũ
có heuristic, chỉ dành cho rollback được chủ động chọn. Không xóa trạng thái hoặc tự chạy tổng hợp lại trên server.
Trước triển khai: chạy trên bản sao dữ liệu các kênh đã rà soát, đối chiếu việc sai/thiếu, người phụ trách, trạng thái,
số lần gọi, thời gian toàn tuyến và thử rebuild. Hai tin nhắn thử LLM riêng lẻ không đủ chứng minh độ chính xác toàn bộ.

Giới hạn hiện tại: model vẫn có thể hiểu sai dù đã rà soát; tìm ứng viên chưa phải truy vấn tương tác để mở rộng
ngữ cảnh; nguồn quá lớn đơn lẻ có thể vượt cửa sổ; chưa benchmark tải nhiều kênh trên PostgreSQL. Những trường
quyết định/rủi ro/bước tiếp theo dùng thay thế danh sách đầy đủ, cần kiểm tra việc model giữ đủ các mục cũ khi
chạy dữ liệu dài. Cần đánh giá riêng trước khi mở rộng phạm vi sử dụng.
