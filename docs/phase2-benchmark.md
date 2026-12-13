# Đánh giá và kết quả cải tiến Pha 2

Notebook: [Face Check-in Phase 2 Benchmark trên Kaggle](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-benchmark) (bản lưu trong repo: [face-checkin-phase2-benchmark.ipynb](benchmark/phase2/face-checkin-phase2-benchmark.ipynb)).
Số liệu gốc: [kaggle-final-5e5091b](benchmark/phase2/kaggle-final-5e5091b/) (và đợt đo tách nhánh trước đó tại [kaggle-23020023-3b8f8df](benchmark/phase2/kaggle-23020023-3b8f8df/)).

Sau khi tiếp nhận mã nguồn từ Pha 1, nhóm tiến hành đo lại trên cùng cấu hình Kaggle CPU 4 vCPU để xác định nút thắt thực tế, triển khai 3 cải tiến trọng tâm và chạy đối chứng trước/sau trên cùng dữ liệu mẫu.

| Hạng mục kiểm tra | Trước cải tiến | Sau cải tiến | Kết quả |
|---|---:|---:|---|
| Điểm danh (`POST /api/v1/checkins`, 4 luồng), độ trễ `p95` | 599,09 ms | 224,98 ms | Giảm 62,45% |
| Điểm danh (`POST /api/v1/checkins`, 4 luồng), Throughput | 8,59 req/s | 25,40 req/s | Tăng 195,82% |
| Điểm danh (`POST /api/v1/checkins`, 4 luồng), RAM Peak | 907.440 KiB | 529.416 KiB | Giảm 41,66% |
| Đọc & so khớp 1.000 hồ sơ hỗn hợp (nửa khác mô hình AI), `p95` | 87,29 ms | 1,00 ms | Giảm 98,85% |
| Đọc & so khớp 1.000 hồ sơ cùng mô hình AI, `p95` | 95,29 ms | 1,26 ms | Giảm 98,68% |
| Điểm danh toàn luồng 1.000 hồ sơ cùng mô hình AI (4 luồng), `p95` | 881,07 ms | 239,29 ms | Giảm 72,84% |
| Tra cứu lịch sử (`GET /api/v1/checkins`, 4 luồng), `p95` | 49,38 ms | 48,70 ms | Giảm 1,39% (giữ nguyên) |
| Kiểm tra toàn vẹn dữ liệu khi phát sinh lỗi (50 lượt) | 10/10 ca ghi dở | 0/50 ca ghi dở | Sạch dữ liệu dở |

## 1. Lý do chọn 3 cải tiến từ đề xuất Pha 1

Trong tài liệu bàn giao [đề xuất cải tiến Pha 2](phase-2-improvements.md), nhóm Pha 1 liệt kê 9 vấn đề (`V01` đến `V09`), đồng thời lưu ý chỉ nên chọn 2 đến 3 cải tiến có mục tiêu đo kiểm rõ ràng thay vì thêm hạ tầng khi chưa có bằng chứng. Dựa trên kết quả đo lại bản gốc, nhóm chốt 3 mục ưu tiên cao (`P1`) có tác động trực tiếp nhất và giữ nguyên 6 mục còn lại.

| Mã | Thuộc tính chất lượng | Quyết định Pha 2 | Lý do |
|---|---|---|---|
| V01 | `P1` · Hiệu năng | Chọn làm | CPU chạm ngưỡng 100% và độ trễ `p95` tăng nhanh khi tăng tải đồng thời; cần giải quyết nút thắt suy luận mô hình AI trên CPU. |
| V02 | `P1` · Khả năng mở rộng | Chọn làm | Hệ thống đang tải toàn bộ hồ sơ khuôn mặt về ứng dụng, giải mã và chuẩn hóa lại mỗi lượt điểm danh; nhóm tối ưu bằng lọc SQL kết hợp composite index và cache ma trận trong RAM mà không phải dựng thêm Redis hay cơ sở dữ liệu vector. |
| V03 | `P1` · Toàn vẹn dữ liệu | Chọn làm | Khi phát sinh lỗi nghiệp vụ khác sau bước ghi tạm, giao dịch database vẫn bị lưu lại và để sót bản ghi dở; sửa được gọn ở tầng xử lý phiên làm việc mà vẫn giữ nguyên API contract. |
| V04 | `P1` · Bảo mật | Giữ nguyên | Xác thực thiết bị kiosk, giới hạn tần suất hay kiểm tra người thật phụ thuộc vào bài toán triển khai phần cứng và sẽ làm thay đổi API công khai hiện tại. |
| V09 | `P1` · Độ chính xác | Giữ nguyên | Đánh giá tỷ lệ nhận sai hoặc bỏ sót cần bộ ảnh người thật có quyền sử dụng, nằm ngoài phạm vi benchmark tải trên Kaggle CPU. |
| V05–V08 | `P2` · Sẵn sàng, Vận hành, Tin cậy, Contract | Hoãn lại | Thuộc nhóm ưu tiên thấp hơn, phù hợp để mở rộng sau khi đã xử lý xong 3 vấn đề cốt lõi ở trên. |

## 2. Cải tiến 1: Giảm tải suy luận khuôn mặt (Hiệu năng · V01)

### Hiện trạng và số đo bản gốc

Trên bản gốc Pha 1, khi tăng số luồng gọi `POST /api/v1/checkins` từ 1 lên 8 trên máy Kaggle 4 vCPU, CPU nhanh chóng bão hòa và độ trễ tăng rất mạnh. Ở mức 1 luồng, độ trễ `p95` là 170,11 ms (Throughput 6,30 req/s, RAM Peak 576.336 KiB). Lên 4 luồng, `p95` tăng thành 599,09 ms (Throughput 8,59 req/s, RAM Peak 907.440 KiB). Tới 8 luồng, `p95` lên tới 1.018,11 ms (Throughput 9,51 req/s, RAM Peak 1.230.108 KiB). Khi đo tách riêng bước xử lý ảnh, riêng phần suy luận mô hình AI đã mất 170,39 ms (`p95`) cho mỗi lượt.

### Giới hạn và cách xử lý

Khi khởi tạo bộ nhận diện `FaceAnalysis` với gói mô hình AI `buffalo_s`, thư viện mặc định nạp đầy đủ cả 5 module con:

- `detection`: tìm khung chứa khuôn mặt và 5 điểm mốc cơ bản (hai mắt, mũi, hai khóe miệng).
- `recognition`: căn chỉnh khuôn mặt theo 5 điểm mốc đó và trích xuất vector đặc trưng 512 chiều.
- `landmark_3d_68`: dự đoán 68 điểm mốc 3D trên khuôn mặt.
- `landmark_2d_106`: dự đoán 106 điểm mốc 2D trên khuôn mặt.
- `genderage`: dự đoán giới tính và độ tuổi.

Trong khi đó, nghiệp vụ điểm danh chỉ cần tìm khuôn mặt và trích xuất vector đặc trưng (`detection` và `recognition`). Ba module thừa còn lại vẫn chạy trên từng khuôn mặt mỗi khi có yêu cầu gửi lên, gây tốn CPU và RAM không cần thiết.

Nhóm giữ nguyên gói mô hình AI `buffalo_s`, kích thước đầu vào bộ phát hiện 640×640 và vector 512 chiều để tương thích hoàn toàn với hồ sơ đã đăng ký từ Pha 1, chỉ giới hạn lại 2 module cần thiết ở [app/ml/insightface_embedder.py](../app/ml/insightface_embedder.py#L36-L43):

```python
runtime = FaceAnalysis(
    name=model_name,
    root=model_root,
    allowed_modules=["detection", "recognition"],
    providers=list(providers),
)
```

### Kết quả đo sau cải tiến

Bảng dưới đối chiếu toàn luồng điểm danh `POST /api/v1/checkins` (lấy trung vị qua 3 cặp đo luân phiên):

| Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | `p99` trước (ms) | `p99` sau (ms) | Thay đổi `p99` | Throughput trước (req/s) | Throughput sau (req/s) | Thay đổi Throughput | CPU máy trước → sau | RAM Peak trước (KiB) | RAM Peak sau (KiB) | Thay đổi RAM Peak |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 170,11 | 57,42 | −66,25% | 207,31 | 60,05 | −71,03% | 6,30 | 17,91 | +184,24% | 75,7% → 81,8% | 576.336 | 308.096 | −46,54% |
| 2 | 277,38 | 88,92 | −67,94% | 301,59 | 109,91 | −63,56% | 8,15 | 24,56 | +201,43% | 95,5% → 98,0% | 792.292 | 530.188 | −33,08% |
| 4 | 599,09 | 224,98 | −62,45% | 683,31 | 381,65 | −44,15% | 8,59 | 25,40 | +195,82% | 99,4% → 98,7% | 907.440 | 529.416 | −41,66% |
| 8 | 1.018,11 | 743,10 | −27,01% | 1.073,27 | 1.518,21 | +41,46% | 9,51 | 23,96 | +151,84% | 99,5% → 92,3% | 1.230.108 | 677.624 | −44,91% |

Khoảng dao động `p95` qua 3 cặp đo tại mức 4 luồng không hề chồng lấn: bản gốc `[553,94–625,29 ms]` so với bản sau cải tiến `[223,77–225,45 ms]`. Tuy nhiên, ở mức 8 luồng có một điểm suy giảm cần ghi nhận thẳng: dù độ trễ trung vị `p50` giảm 72,62% (`830,11 → 227,31 ms`) và `p95` giảm 27,01%, phân vị đuôi `p99` tăng **41,46%** (`1.073,27 [1.041,88–1.124,21]` lên `1.518,21 [1.430,52–1.753,73] ms`) vì ở mức 8 luồng cả server lẫn tiến trình bắn tải cùng tranh chấp 4 vCPU, cộng thêm tập 60 mẫu khiến `p99` phản ánh đúng request chậm nhất trong lượt.

Khi đo tách riêng bước xử lý mô hình AI ở mức 1 luồng:

| Công đoạn | Trước cải tiến (ms) | Sau cải tiến (ms) | Thay đổi |
|---|---:|---:|---|
| Trích xuất vector khi mô hình AI đã sẵn sàng (`p95`) | 170,39 | 47,05 | Giảm 72,38% |
| Nạp mô hình AI lần đầu khi khởi động server | 1.008,28 | 1.025,53 | Tăng 1,71% (+17,25 ms) |

Ở lượt đo tách riêng nhánh tối ưu suy luận trước đó với bản gốc, thời gian trích xuất vector giảm 76,43% (228,28 xuống 53,81 ms) và điểm danh 4 luồng giảm 66,88% (740,86 xuống 245,41 ms), xác nhận hiệu quả đến trực tiếp từ việc bỏ 3 module thừa. Thời gian nạp mô hình AI lúc khởi động tăng nhẹ 17,25 ms (+1,71%), nhưng bước này chỉ chạy một lần duy nhất khi bật server nên không ảnh hưởng đến các lượt điểm danh thực tế.

## 3. Cải tiến 2: Tối ưu truy vấn và so khớp hồ sơ khuôn mặt (Khả năng mở rộng · V02)

### Hiện trạng và số đo bản gốc

Ở bản gốc, mỗi lượt điểm danh hệ thống tải toàn bộ hồ sơ khuôn mặt từ database lên tầng ứng dụng, giải mã hết dữ liệu vector nhị phân, chuẩn hóa lại từng vector rồi mới ghép thành ma trận để so khớp. Khi đo trên tập 1.000 hồ sơ, riêng bước đọc và so khớp trên bản gốc đã tốn 87,29 ms (`p95`) với tập hỗn hợp (nửa khác mô hình nhận diện) và 95,29 ms (`p95`) với tập cùng mô hình nhận diện — thậm chí còn nặng hơn cả bước suy luận AI sau khi tối ưu, kéo độ trễ toàn luồng điểm danh 4 luồng lên 881,07 ms (6,18 req/s).

### Giới hạn và cách xử lý

Phép nhân ma trận tìm người giống nhất thực chất chỉ tốn chưa tới 1 ms; gần như toàn bộ chi phí bị đốt vào việc lặp đi lặp lại khâu truy vấn ORM, giải mã dữ liệu nhị phân và chuẩn hóa lại toàn bộ vector trên mỗi yêu cầu điểm danh.

Để xử lý triệt để nút thắt này mà vẫn giữ kiến trúc gọn nhẹ (không cần thêm Redis hay cơ sở dữ liệu vector), nhóm triển khai đồng bộ ba lớp tối ưu phối hợp nhau:

1. **Lọc hồ sơ tương thích ngay tại database:** Đẩy điều kiện lọc theo mô hình nhận diện và số chiều xuống thẳng câu lệnh SQL tại [app/repositories/face_profile_repository.py](../app/repositories/face_profile_repository.py#L46-L58) thay vì tải toàn bộ bảng về ứng dụng.
2. **Cache ma trận vector trong RAM:** Lưu sẵn ma trận vector đã chuẩn hóa trong bộ nhớ ([app/domain/entities.py](../app/domain/entities.py#L38-L43), [app/domain/ports.py](../app/domain/ports.py#L55-L66), [app/services/check_in_service.py](../app/services/check_in_service.py#L45-L64)). Ở mỗi lượt điểm danh, hệ thống chỉ bắn một truy vấn siêu nhẹ lấy dấu vân tay của tập hồ sơ (số lượng bản ghi, mã định danh lớn nhất và tổng mã định danh); nếu trùng với bản đang giữ trong RAM thì tính thẳng điểm tương đồng, chỉ nạp lại khi có người đăng ký mới hoặc xóa hồ sơ/tài khoản.
3. **Composite Index phủ trên bảng hồ sơ:** Bổ sung chỉ mục tổng hợp theo mô hình nhận diện, số chiều và mã định danh trong [app/models/face_profile.py](../app/models/face_profile.py#L19-L22) và file migration [0003_add_face_profile_candidate_index.py](../alembic/versions/0003_add_face_profile_candidate_index.py), giúp truy vấn kiểm tra dấu vân tay đọc thẳng trên chỉ mục mà không chạm vào cột vector nhị phân.

Cơ chế tự hủy cache khi thêm/xóa hồ sơ hoặc xóa tài khoản cùng độ khớp tuyệt đối với bản không cache được kiểm chứng tự động tại [tests/api/test_gallery_cache.py](../tests/api/test_gallery_cache.py).

### Kết quả đo sau cải tiến

Kết quả đo trên Kaggle CPU với tập 1.000 hồ sơ (lưu ý phép đo tách riêng `Đọc & so khớp` chạy trực tiếp trong tiến trình Python nên dùng đơn vị `lượt/giây (in-process)`, khác với phép đo toàn luồng qua HTTP `req/s`):

| Kịch bản kiểm tra | Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | `p99` trước → sau (ms) | Throughput / tốc độ trước | Throughput / tốc độ sau | Thay đổi |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Đọc & so khớp 1.000 hồ sơ hỗn hợp (in-process, lượt/giây) | 1 | 87,29 | 1,00 | −98,85% | 90,78 → 1,56 | 30,19 | 1.093,12 | +3.520,93% |
| Đọc & so khớp 1.000 hồ sơ cùng mô hình AI (in-process, lượt/giây) | 1 | 95,29 | 1,26 | −98,68% | 96,89 → 1,84 | 24,11 | 915,26 | +3.696,83% |
| Điểm danh toàn luồng · 1.000 hồ sơ hỗn hợp (HTTP, req/s) | 1 | 225,05 | 57,48 | −74,46% | 248,61 → 58,69 | 5,83 | 18,03 | +209,32% |
| Điểm danh toàn luồng · 1.000 hồ sơ hỗn hợp (HTTP, req/s) | 4 | 843,46 | 224,10 | −73,43% | 966,61 → 295,33 | 6,68 | 24,30 | +263,64% |
| Điểm danh toàn luồng · 1.000 hồ sơ cùng mô hình AI (HTTP, req/s) | 1 | 244,83 | 59,59 | −75,66% | 261,81 → 79,55 | 5,45 | 17,71 | +225,03% |
| Điểm danh toàn luồng · 1.000 hồ sơ cùng mô hình AI (HTTP, req/s) | 4 | 881,07 | 239,29 | −72,84% | 1.096,49 → 382,49 | 6,18 | 24,48 | +296,29% |

Để chắc chắn các thay đổi không ảnh hưởng xấu đến luồng tra cứu dữ liệu, nhóm đo đối chứng thêm API tra cứu lịch sử `GET /api/v1/checkins` (1.000 request mỗi mức):

| Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | `p99` trước → sau (ms) | Throughput trước (req/s) | Throughput sau (req/s) |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 8,81 | 9,03 | +2,55% | 9,50 → 9,82 | 121,08 | 121,01 |
| 2 | 17,31 | 17,15 | −0,93% | 18,51 → 18,62 | 135,38 | 137,09 |
| 4 | 49,38 | 48,70 | −1,39% | 55,27 → 56,27 | 104,10 | 105,57 |
| 8 | 131,10 | 132,69 | +1,22% | 173,93 → 167,48 | 72,80 | 73,79 |

Sau cải tiến, bước đọc và so khớp 1.000 hồ sơ giảm gần 99% (từ 87–95 ms xuống còn 1,00–1,26 ms) trên cả tập hỗn hợp lẫn tập cùng mô hình AI; khoảng `p95` tại 4 luồng với 1.000 hồ sơ cùng mô hình không chồng lấn (`[880,81–954,83 ms]` xuống `[229,34–245,72 ms]`). Nhờ vậy, điểm danh 4 luồng với 1.000 hồ sơ đạt 239,29 ms (`24,48 req/s`), gần như ngang bằng với khi chỉ có 1 hồ sơ (`224,98 ms`, `25,40 req/s`), giải quyết dứt điểm nút thắt so khớp ở quy mô 1.000 hồ sơ trên cấu hình 1 worker. API tra cứu lịch sử giữ nguyên hiệu năng qua cả 4 mức tải.

## 4. Cải tiến 3: Chống ghi dở dữ liệu khi phát sinh lỗi (Toàn vẹn dữ liệu · V03)

### Hiện trạng và kết quả kiểm chứng bản gốc

Theo đặc tả nghiệp vụ, khi điểm danh thất bại do ảnh không có khuôn mặt hoặc không khớp với ai, hệ thống vẫn phải lưu lại một bản ghi lịch sử thất bại. Để làm việc này, cơ chế quản lý phiên làm việc ở bản gốc luôn xác nhận lưu giao dịch database mỗi khi gặp bất kỳ lỗi nghiệp vụ nào. Cách xử lý quá rộng này tạo ra một kẽ hở: nếu một lỗi nghiệp vụ khác không được phép lưu lịch sử (ví dụ ảnh có nhiều khuôn mặt hoặc lỗi trùng dữ liệu) phát sinh sau khi dữ liệu đã được ghi tạm xuống database, bản ghi dở dang đó vẫn bị lưu luôn thay vì hủy bỏ.

Khi kiểm chứng bằng bộ kiểm thử giả lập lỗi gồm 50 lượt độc lập (5 kịch bản, mỗi kịch bản 10 lượt) trên bản gốc, tất cả 10/10 lượt gặp lỗi nghiệp vụ sau khi ghi tạm đều để sót một bản ghi dở dang trong SQLite ([log kiểm chứng bản gốc](benchmark/phase2/kaggle-final-5e5091b/r1-base.log)).

### Giới hạn và cách xử lý

Nhóm thu hẹp quy tắc xác nhận lưu giao dịch trong [app/api/deps.py](../app/api/deps.py#L44-L78): hệ thống chỉ lưu giao dịch khi yêu cầu thành công, hoặc khi lỗi đúng là trường hợp không có khuôn mặt / không khớp hồ sơ đã tạo sẵn mã bản ghi lịch sử hợp lệ. Mọi lỗi nghiệp vụ khác và lỗi hệ thống đều phải hủy toàn bộ thay đổi chưa hoàn tất (rollback). Quy tắc mới được kiểm chứng tự động bằng bộ test tại [tests/api/test_phase2_audit.py](../tests/api/test_phase2_audit.py).

### Kết quả kiểm chứng sau cải tiến

| Kịch bản kiểm tra (10 lượt mỗi ca) | Bản gốc | Sau cải tiến |
|---|---|---|
| Ảnh không có khuôn mặt (HTTP 422) | 10/10 giữ đủ 1 bản ghi lịch sử | 10/10 giữ đủ 1 bản ghi lịch sử |
| Ảnh không khớp hồ sơ nào (HTTP 404) | 10/10 giữ đủ 1 bản ghi lịch sử | 10/10 giữ đủ 1 bản ghi lịch sử |
| Ảnh rỗng hoặc hỏng (HTTP 400) | 0/10 ghi dở | 0/10 ghi dở |
| Lỗi hệ thống sau khi ghi tạm (HTTP 500) | 0/10 ghi dở | 0/10 ghi dở |
| Lỗi nghiệp vụ giả lập sau khi ghi tạm bản ghi `unmatched` (kiểm thử phòng ngừa) | 10/10 để sót bản ghi dở | 0/10 ghi dở (rollback sạch) |

Lý do chỉ riêng kịch bản cuối cùng để sót dữ liệu dở trên bản gốc (lưu ý: trong luồng sản phẩm hiện tại, lỗi nhiều khuôn mặt được phát hiện trước khi ghi database nên tình huống này là bài kiểm thử phòng ngừa cho các nghiệp vụ ghi nhiều bảng về sau):
- Hai kịch bản đầu (không có mặt, không khớp ai) bắt buộc phải lưu 1 bản ghi lịch sử thất bại theo đặc tả.
- Kịch bản ảnh rỗng hoặc hỏng bị chặn ngay ở bước kiểm tra đầu vào, chưa hề ghi gì xuống database.
- Kịch bản lỗi hệ thống (HTTP 500) vốn đã được bản gốc tự động hủy giao dịch.
- Riêng kịch bản giả lập lỗi ảnh chứa nhiều khuôn mặt sau khi ghi tạm thuộc nhóm lỗi nghiệp vụ nhưng theo đặc tả lại không được lưu lịch sử; bản gốc đánh đồng mọi lỗi nghiệp vụ nên đem lưu luôn bản ghi tạm đó.

Toàn bộ 50/50 lượt trên bản sau cải tiến đều đạt chuẩn toàn vẹn dữ liệu và giữ đủ 20 bản ghi lịch sử thất bại bắt buộc ([log kiểm chứng bản sau cải tiến](benchmark/phase2/kaggle-final-5e5091b/r1-phase2.log)).

## 5. Giới hạn phép đo và phụ lục kỹ thuật

### Giới hạn phép đo

Các lượt đo trên Kaggle chạy trực tiếp bằng Uvicorn một worker với SQLite file trên máy ảo đơn lẻ, chưa chạy lại qua Docker Compose và PostgreSQL. Bộ 1.000 hồ sơ được sinh vector ngẫu nhiên theo seed `23020023` chỉ dùng để đo chi phí đọc và nhân ma trận, chưa đánh giá độ chính xác nhận diện trên ảnh người thật. Ngoài ra, tiến trình bắn tải chạy chung máy ảo với server qua `127.0.0.1`, nên ở mức 8 luồng cả hai phía cùng chia sẻ 4 vCPU.

Trong các bảng số liệu, phần trăm giảm độ trễ tính theo `100 × (Trước − Sau) / Trước`, phần trăm tăng Throughput tính theo `100 × (Sau − Trước) / Trước`, và phân vị `p95` tính theo phương pháp nearest-rank.

### Điều kiện đo và mã phiên bản

| Hạng mục | Giá trị |
|---|---|
| Máy Kaggle CPU | Intel Xeon 2.20 GHz, 4 vCPU, RAM 31,3 GiB, không bật GPU |
| Hệ điều hành & runtime | Linux 6.18.55, glibc 2.39, Python 3.12.3, SQLite 3.45.1 |
| Thư viện chính | `numpy` 2.2.6, `insightface` 2.0, `onnxruntime` 1.23.2 CPU, `uvicorn` 0.53.0 |
| Cấu hình server | Uvicorn 1 worker trên `127.0.0.1`; `OMP_NUM_THREADS=1`, `OPENBLAS_NUM_THREADS=1`, `MKL_NUM_THREADS=1` |
| Quy trình đo | Mỗi cấu hình đo chạy warm-up 5 request (không tính vào số liệu), nghỉ 2 giây trước khi đo, timeout 60 giây; lặp 3 cặp luân phiên (Trước–Sau, Sau–Trước, Trước–Sau) trên bản sao SQLite riêng |
| Theo dõi bộ nhớ | RAM Peak các lượt HTTP lấy theo `VmRSS` cao nhất mỗi 50 ms; các lượt đo tách riêng lấy theo `VmHWM` |
| Mã commit đối chứng | Bản gốc: `247db09d98f4cedcc9ad22fdbd112ba328324aa9` · Bản Pha 2: `5e5091b8f5e936e525663f6b4b7f594b53acd682` |
| Số liệu CSV gốc | [Bảng tổng hợp Trước vs Sau](benchmark/phase2/kaggle-final-5e5091b/ab-comparison.csv) · [Metadata phần cứng](benchmark/phase2/kaggle-final-5e5091b/sample-metadata.json) · [Kết quả kiểm thử lỗi bản gốc](benchmark/phase2/kaggle-final-5e5091b/r1-base.csv) · [Kết quả kiểm thử lỗi Pha 2](benchmark/phase2/kaggle-final-5e5091b/r1-phase2.csv) |

### Cách chạy lại

Để tái lập toàn bộ lượt đo trên Kaggle CPU, mở [Face Check-in Phase 2 Benchmark trên Kaggle](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-benchmark) (hoặc nạp [face-checkin-phase2-benchmark.ipynb](benchmark/phase2/face-checkin-phase2-benchmark.ipynb)) với Accelerator tắt và Internet bật, chạy lần lượt các cell để thực thi [scripts/phase2_bench.py](../scripts/phase2_bench.py).

Để kiểm tra nhanh trên máy cá nhân trước khi chạy benchmark:

```bash
uv sync --python 3.12 --frozen --extra dev
export JWT_SECRET="$(uv run python -c 'import secrets; print(secrets.token_hex(32))')"
uv run ruff check . && uv run ruff format --check . && uv run lint-imports
uv run pytest -q -m "not real_model"
PHASE2_R1=1 uv run python -m unittest tests.unit.test_phase2_bench.TransactionTests -v
```
