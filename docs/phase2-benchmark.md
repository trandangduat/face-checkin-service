# Đánh giá và kết quả cải tiến Pha 2

Notebook SQLite A/B (Đợt 1): [Face Check-in Phase 2 Benchmark trên Kaggle](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-benchmark) (bản lưu trong repo: [face-checkin-phase2-benchmark.ipynb](benchmark/phase2/face-checkin-phase2-benchmark.ipynb)).
Số liệu gốc Đợt 1: [kaggle-final-dce5f37](benchmark/phase2/kaggle-final-dce5f37/) (và đợt đo tách nhánh trước đó tại [kaggle-23020023-3b8f8df](benchmark/phase2/kaggle-23020023-3b8f8df/)).
Notebook PostgreSQL 16 (Đợt 2): [face-checkin-phase2-pg-benchmark.ipynb](benchmark/phase2/face-checkin-phase2-pg-benchmark.ipynb) chạy qua [scripts/phase2_pg_bench.py](../scripts/phase2_pg_bench.py).

Sau khi tiếp nhận mã nguồn từ Pha 1, nhóm tiến hành đo lại trên cùng cấu hình Kaggle CPU 4 vCPU để xác định nút thắt thực tế, triển khai **Đợt 1** gồm 3 cải tiến trọng tâm (`V01` Hiệu năng, `V02` Khả năng mở rộng, `V03` Toàn vẹn dữ liệu theo [đề xuất Pha 2](phase-2-improvements.md)) và chạy đối chứng trước/sau trên cùng dữ liệu mẫu. Tiếp đó, nhóm hoàn thiện **Đợt 2** gồm bảo vệ quá tải suy luận (`V01b`), xác thực thiết bị & giới hạn tần suất (`V04`), tách luồng đọc/ghi & giải phóng phiên DB khỏi suy luận AI (`V05`), cùng quan sát vận hành & diễn tập ngắt DB (`V06`), kèm bộ benchmark PostgreSQL 16 trên Kaggle.

| Hạng mục kiểm tra (Đợt 1 · Kaggle CPU SQLite) | Trước cải tiến | Sau cải tiến | Kết quả |
|---|---:|---:|---|
| Điểm danh (`POST /api/v1/checkins`, 4 luồng), độ trễ `p95` | 570,36 ms | 221,76 ms | Giảm 61,12% |
| Điểm danh (`POST /api/v1/checkins`, 4 luồng), Throughput | 9,11 req/s | 26,42 req/s | Tăng 190,12% |
| Điểm danh (`POST /api/v1/checkins`, 4 luồng), RAM Peak | 928.456 KiB | 536.164 KiB | Giảm 42,25% |
| Đọc & so khớp 1.000 hồ sơ hỗn hợp (nửa khác mô hình AI), `p95` | 79,82 ms | 1,01 ms | Giảm 98,73% |
| Đọc & so khớp 1.000 hồ sơ cùng mô hình AI, `p95` | 85,28 ms | 1,32 ms | Giảm 98,46% |
| Điểm danh toàn luồng 1.000 hồ sơ cùng mô hình AI (4 luồng), `p95` | 808,55 ms | 225,60 ms | Giảm 72,10% |
| Tra cứu lịch sử (`GET /api/v1/checkins`, 4 luồng), `p95` | 40,53 ms | 41,26 ms | Tăng 1,80% (giữ nguyên) |
| Kiểm tra toàn vẹn dữ liệu khi phát sinh lỗi (10 lượt giả lập lỗi nghiệp vụ sau ghi tạm) | 10/10 ca ghi dở | 0/10 ca ghi dở (50/50 lượt đạt) | Sạch dữ liệu dở |

## 1. Cải tiến 1: Giảm tải suy luận khuôn mặt (Hiệu năng · V01)

### Hiện trạng và số đo bản gốc

Trên bản gốc Pha 1, khi tăng số luồng gọi `POST /api/v1/checkins` từ 1 lên 8 trên máy Kaggle 4 vCPU, CPU nhanh chóng bão hòa và độ trễ tăng rất mạnh. Ở mức 1 luồng, độ trễ `p95` là 165,01 ms (Throughput 6,50 req/s, RAM Peak 580.384 KiB). Lên 4 luồng, `p95` tăng thành 570,36 ms (Throughput 9,11 req/s, RAM Peak 928.456 KiB). Tới 8 luồng, `p95` lên tới 1.046,59 ms (Throughput 10,03 req/s, RAM Peak 1.242.628 KiB). Khi đo tách riêng bước xử lý ảnh, riêng phần suy luận mô hình AI đã mất 164,75 ms (`p95`) cho mỗi lượt.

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

Để kiểm chứng độ tương đương vector đặc trưng giữa cấu hình 2 module và cấu hình 5 module mặc định, nhóm bổ sung bài test tại [tests/unit/test_v01_embedding_parity.py](../tests/unit/test_v01_embedding_parity.py) (gồm bài kiểm tra mock chạy trong CI và bài kiểm tra đánh dấu `real_model` đối chiếu cosine similarity ≥ `0,99999` khi chạy cùng bộ mô hình `buffalo_s`).

### Kết quả đo sau cải tiến

Bảng dưới đối chiếu toàn luồng điểm danh `POST /api/v1/checkins` (lấy trung vị qua 3 cặp đo luân phiên):

| Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | `p99` trước (ms) | `p99` sau (ms) | Thay đổi `p99` | Throughput trước (req/s) | Throughput sau (req/s) | Thay đổi Throughput | CPU máy trước → sau | RAM Peak trước (KiB) | RAM Peak sau (KiB) | Thay đổi RAM Peak |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 165,01 | 54,34 | −67,07% | 199,67 | 71,35 | −64,27% | 6,50 | 18,81 | +189,34% | 75,8% → 82,8% | 580.384 | 337.912 | −41,78% |
| 2 | 245,32 | 104,36 | −57,46% | 282,50 | 131,45 | −53,47% | 9,00 | 24,38 | +170,84% | 94,0% → 98,1% | 776.856 | 480.680 | −38,12% |
| 4 | 570,36 | 221,76 | −61,12% | 599,68 | 253,98 | −57,65% | 9,11 | 26,42 | +190,12% | 99,4% → 98,4% | 928.456 | 536.164 | −42,25% |
| 8 | 1.046,59 | 783,68 | −25,12% | 1.118,14 | 1.002,01 | −10,39% | 10,03 | 25,74 | +156,75% | 99,5% → 96,2% | 1.242.628 | 761.676 | −38,70% |

Khoảng dao động `p95` qua 3 cặp đo tại mức 4 luồng không hề chồng lấn: bản gốc `[548,45–571,95 ms]` so với bản sau cải tiến `[216,08–240,19 ms]`. Ở mức 8 luồng, trung vị `p99` giảm 10,39% (`1.118,14 → 1.002,01 ms`), tuy nhiên trong 1 trên 3 lượt đo vẫn ghi nhận đỉnh `p99` lên tới `1.554,76 ms` do 8 luồng server và tiến trình bắn tải cùng chia sẻ 4 vCPU trên một máy ảo với kích thước mẫu 60 request/lượt.

Khi đo tách riêng bước xử lý mô hình AI ở mức 1 luồng:

| Công đoạn | Trước cải tiến (ms) | Sau cải tiến (ms) | Thay đổi |
|---|---:|---:|---|
| Trích xuất vector khi mô hình AI đã sẵn sàng (`p95`) | 164,75 | 45,34 | Giảm 72,48% |
| Nạp mô hình AI lần đầu khi khởi động server | 954,64 | 998,02 | Tăng 4,55% (+43,39 ms) |

Ở lượt đo tách riêng nhánh tối ưu suy luận trước đó với bản gốc, thời gian trích xuất vector giảm 76,43% (228,28 xuống 53,81 ms) và điểm danh 4 luồng giảm 66,88% (740,86 xuống 245,41 ms), xác nhận hiệu quả đến trực tiếp từ việc bỏ 3 module thừa. Thời gian nạp mô hình AI lúc khởi động tăng nhẹ 43,39 ms (+4,55%), nhưng bước này chỉ chạy một lần duy nhất khi bật server nên không ảnh hưởng đến các lượt điểm danh thực tế.

## 2. Cải tiến 2: Tối ưu truy vấn và so khớp hồ sơ khuôn mặt (Khả năng mở rộng · V02)

### Hiện trạng và số đo bản gốc

Ở bản gốc, mỗi lượt điểm danh hệ thống tải toàn bộ hồ sơ khuôn mặt từ database lên tầng ứng dụng, giải mã hết dữ liệu vector nhị phân, chuẩn hóa lại từng vector rồi mới ghép thành ma trận để so khớp. Khi đo trên tập 1.000 hồ sơ, riêng bước đọc và so khớp trên bản gốc đã tốn 79,82 ms (`p95`) với tập hỗn hợp (nửa khác mô hình nhận diện) và 85,28 ms (`p95`) với tập cùng mô hình nhận diện — thậm chí còn nặng hơn cả bước suy luận AI sau khi tối ưu, kéo độ trễ toàn luồng điểm danh 4 luồng lên 808,55 ms (6,63 req/s).

### Giới hạn và cách xử lý

Phép nhân ma trận tìm người giống nhất thực chất chỉ tốn chưa tới 1 ms; gần như toàn bộ chi phí bị đốt vào việc lặp đi lặp lại khâu truy vấn ORM, giải mã dữ liệu nhị phân và chuẩn hóa lại toàn bộ vector trên mỗi yêu cầu điểm danh.

Để xử lý triệt để nút thắt này mà vẫn giữ kiến trúc gọn nhẹ (không cần thêm Redis hay cơ sở dữ liệu vector), nhóm triển khai đồng bộ ba lớp tối ưu phối hợp nhau:

1. **Lọc hồ sơ tương thích ngay tại database:** Đẩy điều kiện lọc theo mô hình nhận diện và số chiều xuống thẳng câu lệnh SQL tại [app/repositories/face_profile_repository.py](../app/repositories/face_profile_repository.py#L61-L73) thay vì tải toàn bộ bảng về ứng dụng.
2. **Cache ma trận vector trong RAM:** Lưu sẵn ma trận vector đã chuẩn hóa trong bộ nhớ ([app/domain/entities.py](../app/domain/entities.py#L38-L43), [app/domain/ports.py](../app/domain/ports.py#L55-L67), [app/services/check_in_service.py](../app/services/check_in_service.py#L45-L64)). Ở mỗi lượt điểm danh, hệ thống chỉ bắn một truy vấn siêu nhẹ lấy dấu vân tay của tập hồ sơ (số lượng bản ghi, mã định danh lớn nhất, tổng mã định danh và thời điểm tạo mới nhất); nếu trùng với bản đang giữ trong RAM thì tính thẳng điểm tương đồng, và tự động hủy cache ngay khi thêm/xóa hồ sơ hoặc xóa tài khoản ([user_repository.py](../app/repositories/user_repository.py#L43)).
3. **Composite Index phủ trên bảng hồ sơ:** Bổ sung chỉ mục tổng hợp theo mô hình nhận diện, số chiều, mã định danh và thời điểm tạo trong [app/models/face_profile.py](../app/models/face_profile.py#L19-L22) và file migration [0003_add_face_profile_candidate_index.py](../alembic/versions/0003_add_face_profile_candidate_index.py), giúp truy vấn kiểm tra dấu vân tay đọc thẳng trên chỉ mục mà không chạm vào cột vector nhị phân.

Cơ chế tự hủy cache (bao gồm cả trường hợp SQLite tái sử dụng khóa chính sau khi xóa), việc sử dụng covering index và độ khớp tuyệt đối với bản không cache được kiểm chứng tự động tại [tests/api/test_gallery_cache.py](../tests/api/test_gallery_cache.py).

### Kết quả đo sau cải tiến

Kết quả đo trên Kaggle CPU với tập 1.000 hồ sơ (lưu ý phép đo tách riêng `Đọc & so khớp` chạy trực tiếp trong tiến trình Python nên dùng đơn vị `lượt/giây (in-process)`, khác với phép đo toàn luồng qua HTTP `req/s`):

| Kịch bản kiểm tra | Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | `p99` trước → sau (ms) | Throughput / tốc độ trước | Throughput / tốc độ sau | Thay đổi |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Đọc & so khớp 1.000 hồ sơ hỗn hợp (in-process, lượt/giây) | 1 | 79,82 | 1,01 | −98,73% | 82,46 → 1,55 | 32,81 | 1.040,16 | +3.070,40% |
| Đọc & so khớp 1.000 hồ sơ cùng mô hình AI (in-process, lượt/giây) | 1 | 85,28 | 1,32 | −98,46% | 87,84 → 1,84 | 26,46 | 847,05 | +3.101,02% |
| Điểm danh toàn luồng · 1.000 hồ sơ hỗn hợp (HTTP, req/s) | 1 | 214,27 | 55,27 | −74,21% | 227,83 → 57,40 | 6,05 | 18,72 | +209,60% |
| Điểm danh toàn luồng · 1.000 hồ sơ hỗn hợp (HTTP, req/s) | 4 | 773,91 | 209,52 | −72,93% | 876,06 → 278,66 | 7,00 | 26,43 | +277,41% |
| Điểm danh toàn luồng · 1.000 hồ sơ cùng mô hình AI (HTTP, req/s) | 1 | 234,43 | 54,86 | −76,60% | 243,25 → 55,66 | 5,81 | 18,69 | +221,87% |
| Điểm danh toàn luồng · 1.000 hồ sơ cùng mô hình AI (HTTP, req/s) | 4 | 808,55 | 225,60 | −72,10% | 925,71 → 282,75 | 6,63 | 25,69 | +287,80% |

Để chắc chắn các thay đổi không ảnh hưởng xấu đến luồng tra cứu dữ liệu, nhóm đo đối chứng thêm API tra cứu lịch sử `GET /api/v1/checkins` (1.000 request mỗi mức):

| Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | `p99` trước → sau (ms) | Throughput trước (req/s) | Throughput sau (req/s) |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 6,46 | 6,69 | +3,54% | 6,92 → 8,21 | 162,06 | 158,10 |
| 2 | 13,21 | 13,32 | +0,83% | 15,44 → 14,79 | 176,22 | 174,43 |
| 4 | 40,53 | 41,26 | +1,80% | 46,15 → 46,41 | 121,50 | 121,20 |
| 8 | 112,19 | 112,11 | −0,07% | 153,43 → 150,51 | 83,07 | 83,33 |

Sau cải tiến, bước đọc và so khớp 1.000 hồ sơ giảm gần 99% (từ 79–85 ms xuống còn 1,01–1,32 ms) trên cả tập hỗn hợp lẫn tập cùng mô hình AI; khoảng `p95` tại 4 luồng với 1.000 hồ sơ cùng mô hình không chồng lấn (`[791,87–823,17 ms]` xuống `[210,78–226,31 ms]`). Nhờ vậy, điểm danh 4 luồng với 1.000 hồ sơ đạt 225,60 ms (`25,69 req/s`), gần như ngang bằng với khi chỉ có 1 hồ sơ (`221,76 ms`, `26,42 req/s`), giải quyết dứt điểm nút thắt so khớp ở quy mô 1.000 hồ sơ trên cấu hình 1 worker. API tra cứu lịch sử giữ nguyên hiệu năng qua cả 4 mức tải.

## 3. Cải tiến 3: Chống ghi dở dữ liệu khi phát sinh lỗi (Toàn vẹn dữ liệu · V03)

### Hiện trạng và kết quả kiểm chứng bản gốc

Theo đặc tả nghiệp vụ, khi điểm danh thất bại do ảnh không có khuôn mặt hoặc không khớp với ai, hệ thống vẫn phải lưu lại một bản ghi lịch sử thất bại. Để làm việc này, cơ chế quản lý phiên làm việc ở bản gốc luôn xác nhận lưu giao dịch database mỗi khi gặp bất kỳ lỗi nghiệp vụ nào. Cách xử lý quá rộng này tạo ra một kẽ hở: nếu một lỗi nghiệp vụ khác không được phép lưu lịch sử (ví dụ ảnh có nhiều khuôn mặt hoặc lỗi trùng dữ liệu) phát sinh sau khi dữ liệu đã được ghi tạm xuống database, bản ghi dở dang đó vẫn bị lưu luôn thay vì hủy bỏ.

Khi kiểm chứng bằng bộ kiểm thử giả lập lỗi gồm 50 lượt độc lập (5 kịch bản, mỗi kịch bản 10 lượt) trên bản gốc, tất cả 10/10 lượt gặp lỗi nghiệp vụ sau khi ghi tạm đều để sót một bản ghi dở dang trong SQLite ([log kiểm chứng bản gốc](benchmark/phase2/kaggle-final-dce5f37/r1-base.log)).

### Giới hạn và cách xử lý

Nhóm thu hẹp quy tắc xác nhận lưu giao dịch trong [app/api/deps.py](../app/api/deps.py): hệ thống chỉ lưu giao dịch khi yêu cầu thành công, hoặc khi lỗi đúng là trường hợp không có khuôn mặt / không khớp hồ sơ đã tạo sẵn mã bản ghi lịch sử hợp lệ. Mọi lỗi nghiệp vụ khác và lỗi hệ thống đều phải hủy toàn bộ thay đổi chưa hoàn tất (rollback). Quy tắc mới được kiểm chứng tự động bằng bộ test tại [tests/api/test_phase2_audit.py](../tests/api/test_phase2_audit.py) và tiếp tục được bảo toàn khi tách phiên DB ở `V05`.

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
- Riêng kịch bản giả lập lỗi nghiệp vụ sau khi ghi tạm thuộc nhóm lỗi nghiệp vụ nhưng theo đặc tả lại không được lưu lịch sử; bản gốc đánh đồng mọi lỗi nghiệp vụ nên đem lưu luôn bản ghi tạm đó.

Toàn bộ 50/50 lượt trên bản sau cải tiến đều đạt chuẩn toàn vẹn dữ liệu và giữ đủ 20 bản ghi lịch sử thất bại bắt buộc ([log kiểm chứng bản sau cải tiến](benchmark/phase2/kaggle-final-dce5f37/r1-phase2.log)).

## 4. Cải tiến mở rộng Đợt 2: Bảo vệ tải, Bảo mật, Tách tài nguyên & Vận hành (`V01b`, `V04`, `V05`, `V06`)

Sau khi giải quyết 3 nút thắt cốt lõi ở Đợt 1, nhóm bổ sung 4 cải tiến theo đúng danh mục đề xuất Pha 2 để hệ thống sẵn sàng cho tải hỗn hợp, triển khai kiosk thực tế và vận hành có giám sát. Toàn bộ cờ tính năng mới (`INFERENCE_BULKHEAD_ENABLED`, `REQUIRE_DEVICE_KEY`, `RATE_LIMIT_ENABLED`) đều mặc định `false` để tương thích ngược hoàn toàn với bài kiểm thử và hành vi Pha 1.

### 4.1. Giới hạn suy luận đồng thời — Inference Bulkhead (Hiệu năng · V01b)

- **Hiện trạng:** Ở mức 8 luồng trên máy 4 vCPU, mọi request điểm danh đều đổ thẳng vào ONNX Runtime gây tranh chấp CPU, đẩy `p99` lên cao và kéo chậm các API đọc lịch sử chạy cùng tiến trình.
- **Cách xử lý:** Bọc `FaceEmbedder` bằng `BoundedFaceEmbedder` tại [app/ml/bulkhead.py](../app/ml/bulkhead.py) dùng `threading.BoundedSemaphore` (`INFERENCE_MAX_CONCURRENT`, mặc định `2`) kèm thời gian chờ tối đa (`INFERENCE_WAIT_MS`, mặc định `1000` ms). Khi vượt ngưỡng, hệ thống từ chối sớm bằng lỗi `InferenceOverloaded` → HTTP `503` kèm header `Retry-After` và ghi dấu `bulkhead_rejected: true` vào log truy cập.
- **Cách kiểm chứng:** Unit test tại [tests/unit/test_bulkhead.py](../tests/unit/test_bulkhead.py) và API test tại [tests/api/test_phase2_round2.py](../tests/api/test_phase2_round2.py). Khi đo tải hỗn hợp trong [scripts/phase2_pg_bench.py](../scripts/phase2_pg_bench.py), chỉ số `p95`/`p99` của `POST /api/v1/checkins` được tính **riêng cho các request HTTP `201`** (tách biệt hoàn toàn khỏi `503` trả nhanh) cùng với goodput `201` và tỷ lệ từ chối `503`.

### 4.2. Xác thực thiết bị Kiosk & giới hạn tần suất (Bảo mật · V04)

- **Hiện trạng:** `POST /api/v1/checkins` trước đây mở công khai không có định danh thiết bị hay giới hạn tốc độ gọi, dễ bị lạm dụng tài nguyên CPU.
- **Cách xử lý:**
  - Bổ sung bảng `devices` qua migration [0004_add_devices_table.py](../alembic/versions/0004_add_devices_table.py) và bộ endpoint admin `/api/v1/devices` ([app/api/v1/devices.py](../app/api/v1/devices.py)): tạo thiết bị (trả khóa gốc `api_key` một lần duy nhất, chỉ lưu băm SHA-256 trong DB và đối chiếu bằng `hmac.compare_digest`), liệt kê thiết bị và thu hồi tức thời (`POST /api/v1/devices/{device_id}/revoke`).
  - Khi bật `REQUIRE_DEVICE_KEY=true`, `POST /api/v1/checkins` yêu cầu header `X-Device-Key` hợp lệ; thiếu khóa, sai khóa hoặc thiết bị đã thu hồi trả `401 DeviceUnauthorized`.
  - Khi bật `RATE_LIMIT_ENABLED=true`, bộ giới hạn `TokenBucketRateLimiter` trong RAM ([app/api/rate_limit.py](../app/api/rate_limit.py), LRU giới hạn `10.000` khóa để chống tràn bộ nhớ) kiểm tra theo `device:{id}` hoặc `ip:{host}` **trước khi giải mã ảnh và chạy AI**, trả `429 RateLimitExceeded` kèm `Retry-After`.
- **Cách kiểm chứng:** Unit & integration test tại [tests/unit/test_device_service.py](../tests/unit/test_device_service.py), [tests/unit/test_rate_limiter.py](../tests/unit/test_rate_limiter.py), [tests/integration/test_device_repository.py](../tests/integration/test_device_repository.py) và [tests/api/test_phase2_round2.py](../tests/api/test_phase2_round2.py).

### 4.3. Tách luồng đọc/ghi và giải phóng DB session khi chạy AI (Sẵn sàng & tài nguyên · V05)

- **Hiện trạng:** Ở bản gốc, `GET`/`DELETE /api/v1/checkins` dùng chung `CheckInServiceDependency` kéo theo `FaceEmbedder`, có thể vô tình kích hoạt nạp mô hình AI khi chỉ tra cứu lịch sử. Đồng thời, `POST /api/v1/checkins` giữ một kết nối DB xuyên suốt lúc chạy suy luận CPU, làm nghẽn connection pool khi pool nhỏ.
- **Cách xử lý:**
  - Tạo [app/services/check_in_read_service.py](../app/services/check_in_read_service.py) không phụ thuộc `FaceEmbedder` cho toàn bộ thao tác `GET`/`DELETE /api/v1/checkins`.
  - Tách luồng `POST /api/v1/checkins` ([app/api/v1/check_ins.py](../app/api/v1/check_ins.py)) thành 2 pha: suy luận ảnh (`embed_image`) chạy **khi không giữ DB session**, sau đó mới mở phiên ngắn (`open_check_in_session`) để so khớp, ghi lịch sử và đọc `full_name` trong cùng giao dịch (`match_and_record` + `get_user_full_name`), vẫn bảo toàn quy tắc commit/rollback của `V03`.
  - Mở tham số connection pool SQLAlchemy cho PostgreSQL (`DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT_SECONDS`) tại [app/api/deps.py](../app/api/deps.py).
- **Cách kiểm chứng:** [tests/api/test_phase2_round2.py](../tests/api/test_phase2_round2.py) kiểm chứng `GET`/`DELETE` không bao giờ gọi `get_embedder()`, và trong suốt thời điểm `embed()` thực thi không có DB session nào mở.

### 4.4. Quan sát vận hành, probe sức khỏe & diễn tập ngắt DB (Vận hành · V06)

- **Hiện trạng:** Trước đây chỉ có `GET /health` trả `{"status": "ok"}`, không phân biệt liveness/readiness, không có `X-Request-Id` và không tách thời gian từng công đoạn trong log.
- **Cách xử lý:**
  - [app/api/observability.py](../app/api/observability.py): `ObservabilityMiddleware` thuần ASGI, sinh hoặc giữ `X-Request-Id` đã làm sạch (tối đa 128 ký tự ASCII in được), gắn vào mọi response header và ghi đúng 1 dòng JSON cấu trúc tới logger `app.access` gồm `request_id`, `method`, `path`, `status`, `total_ms` và các chỉ số công đoạn (`embed_ms`, `match_ms`, `db_ms`, `cache_hit`, `device_id`, `bulkhead_rejected`). Tuyệt đối không ghi request body, `Authorization`, `X-Device-Key`, ảnh hay vector embedding.
  - [app/api/health.py](../app/api/health.py): giữ `GET /health` (`200 {"status": "ok"}`) tương thích ngược; thêm `GET /health/live` (luôn `200 {"status": "alive"}`, không chạm DB/ML để tránh restart loop) và `GET /health/ready` (chạy `SELECT 1` trong thread riêng với timeout `READY_CHECK_TIMEOUT_SECONDS`, trả `200 ready` hoặc `503 not_ready` kèm `checks.database` và `checks.embedder_loaded`, không bao giờ rò rỉ chuỗi kết nối hay stack trace).
  - [scripts/drill_db_outage.py](../scripts/drill_db_outage.py): kịch bản CLI tự động đo thời gian phát hiện sự cố (`detection_seconds`), thời gian hồi phục (`recovery_seconds`) khi dừng/khởi động lại container `postgres`, kiểm tra `/health/live` giữ `200` và số lần restart của container `app` không tăng; xuất `timeline.csv` và `summary.json`, hỗ trợ `--dry-run`.
- **Cách kiểm chứng:** [tests/api/test_observability.py](../tests/api/test_observability.py) kiểm thử toàn bộ middleware, chống rò rỉ bí mật/DSN, timeout probe, chuyển trạng thái của `drill_db_outage.py` và chế độ `--dry-run`.

## 5. Bộ đo PostgreSQL 16 trên Kaggle, `EXPLAIN (ANALYZE, BUFFERS)` và diễn tập ngắt DB

Để khép khoảng trống so sánh giữa baseline Pha 1 (PostgreSQL) và Đợt 1 Pha 2 (SQLite), đồng thời đo định lượng toàn bộ các cải tiến Đợt 2 trên cùng phần cứng Kaggle CPU 4 vCPU với PostgreSQL 16 thật, nhóm đã xây dựng trọn bộ công cụ tự động tại [scripts/phase2_pg_bench.py](../scripts/phase2_pg_bench.py) và notebook [face-checkin-phase2-pg-benchmark.ipynb](benchmark/phase2/face-checkin-phase2-pg-benchmark.ipynb).

### Bằng chứng kiểm thử tự động hiện đã xác minh

| Cổng kiểm tra / Bộ test | Lệnh chạy | Kết quả xác minh thực tế |
|---|---|---|
| Chất lượng & định dạng mã nguồn | `uv run ruff check .` & `uv run ruff format --check .` | Đạt (0 lỗi lint, toàn bộ file đúng định dạng) |
| Ranh giới kiến trúc Clean Architecture | `uv run lint-imports` | Đạt (`3/3` hợp đồng KEPT) |
| Bộ kiểm thử Unit, API & SQLite Integration | `uv run pytest -q -m "not real_model"` | Đạt toàn bộ nhóm offline (`tests/unit/`, `tests/api/`, `tests/integration/` SQLite; tách riêng nhóm cần PostgreSQL và `real_model`) |
| Kiểm thử offline bộ benchmark PG16 & diễn tập DB | `tests/unit/test_phase2_pg_bench.py` & `tests/api/test_observability.py` | Đạt toàn bộ test parser/EXPLAIN/HTTP-201-only/observability/health/drill; `drill_db_outage.py --dry-run` pass |

### Trạng thái các lượt đo thực nghiệm trên PostgreSQL 16 & Docker Compose

Các kịch bản dưới đây cần chạy trên Kaggle CPU (PostgreSQL 16 cục bộ) hoặc Docker Compose thực tế; bảng dưới giữ nguyên trạng thái trung thực, không điền số ước lượng:

| Kịch bản thực nghiệm | Công cụ thực thi | Trạng thái số liệu |
|---|---|---|
| A/B Core trên PostgreSQL 16 (`247db09` vs HEAD, 3 cặp luân phiên, `single`/`history`/`pure`/`mixed`) | `scripts/phase2_pg_bench.py ab-core` + notebook Kaggle PG16 | *Chưa chạy lượt đo chính thức (xem hướng dẫn chạy lại bên dưới)* |
| Kiểm chứng `EXPLAIN (ANALYZE, BUFFERS)` truy vấn dấu vân tay 1.000 hồ sơ (`0002` vs `0003`+) | `scripts/phase2_pg_bench.py explain` (`VACUUM ANALYZE`) | *Chưa chạy lượt đo chính thức (xem hướng dẫn chạy lại bên dưới)* |
| Tải hỗn hợp + Bulkhead `V01b` (8 `POST` + 4 `GET`, tách `POST 201-only p95/p99` vs `503`) | `scripts/phase2_pg_bench.py bulkhead` | *Chưa chạy lượt đo chính thức (xem hướng dẫn chạy lại bên dưới)* |
| Pool nhỏ `V05` (`DB_POOL_SIZE=2, DB_MAX_OVERFLOW=0`, 6 `POST` + 4 `GET`) | `scripts/phase2_pg_bench.py small-pool` | *Chưa chạy lượt đo chính thức (xem hướng dẫn chạy lại bên dưới)* |
| Bảo mật & Rate Limit `V04` (thiết bị hợp lệ / bị thu hồi / sai khóa / spam đồng thời) | `scripts/phase2_pg_bench.py security` | *Chưa chạy lượt đo chính thức (xem hướng dẫn chạy lại bên dưới)* |
| Diễn tập ngắt & khôi phục PostgreSQL trên Docker Compose (`V06`) | `scripts/drill_db_outage.py` | *Chưa chạy lượt đo chính thức trên Docker thật (đã pass `--dry-run` & unit test)* |

## 6. Lựa chọn kiến trúc gọn nhẹ và đánh đổi (Tradeoffs)

Trong toàn bộ Pha 2, nhóm chủ động giữ topo triển khai **1 ứng dụng FastAPI + 1 PostgreSQL + cache dấu vân tay trong RAM**, không đưa thêm Redis, Read Replica hay cơ sở dữ liệu vector (`pgvector`/`FAISS`):

- **Vì sao chưa cần thêm Redis / Read Replica / Vector DB:** Số đo thực tế cho thấy với 1.000 hồ sơ, lọc SQL + composite index + cache ma trận trong RAM đã kéo bước đọc & so khớp xuống `1,01–1,32 ms` (`p95`), trong khi nút thắt thực sự nằm ở suy luận CPU (`45,34 ms`). Bổ sung thêm dịch vụ hạ tầng lúc này sẽ làm tăng độ phức tạp vận hành, chi phí bộ nhớ và bề mặt lỗi mà không mang lại lợi ích tương xứng ở quy mô đồ án.
- **Giới hạn hiện tại cần nhìn thẳng:**
  - **Giới hạn đơn tiến trình (single-instance):** Cả cache ma trận vector (`V02`), semaphore bulkhead (`V01b`) và `TokenBucketRateLimiter` (`V04`) đều lưu trong bộ nhớ tiến trình. Khi chạy từ 2 worker/replica trở lên, mỗi instance giữ hạn mức rate-limit riêng và cache chỉ đồng bộ lại ở lần truy vấn dấu vân tay kế tiếp.
  - **Điểm lỗi đơn tại PostgreSQL (single-DB SPOF):** Việc tách `/health/live` và `/health/ready` giúp ngăn container `app` rơi vào vòng lặp restart khi DB gián đoạn và tự hồi phục khi DB lên lại, nhưng trong lúc PostgreSQL ngừng hoạt động thì hệ thống không thể ghi điểm danh hay đọc dữ liệu mới.
  - **Phạm vi để lại cho giai đoạn sau:** `V07` (Idempotency key chống gửi lặp từ kiosk), `V08` (phân trang ổn định & chuẩn hóa timezone/contract), và `V09` (đánh giá FAR/FRR và hiệu chỉnh ngưỡng `0.40` trên tập ảnh người thật).
- **Lộ trình khi lên production:** Chuyển bộ đếm rate-limit và thông báo hủy cache sang Redis khi scale ngang nhiều replica; cấu hình PostgreSQL primary + streaming standby có failover tự động; và tách worker suy luận riêng nếu lưu lượng kiosk vượt trần CPU của node API.

## 7. Giới hạn phép đo và phụ lục kỹ thuật

### Giới hạn phép đo Đợt 1

Các lượt đo Đợt 1 trên Kaggle chạy trực tiếp bằng Uvicorn một worker với SQLite file trên máy ảo đơn lẻ, chưa chạy qua Docker Compose và PostgreSQL (bộ đo PostgreSQL 16 Đợt 2 ở mục 5 được xây dựng để bổ sung trực tiếp khoảng trống này). Bộ 1.000 hồ sơ được sinh vector ngẫu nhiên theo seed `23020023` chỉ dùng để đo chi phí đọc và nhân ma trận, chưa đánh giá độ chính xác nhận diện trên ảnh người thật. Ngoài ra, tiến trình bắn tải chạy chung máy ảo với server qua `127.0.0.1`, nên ở mức 8 luồng cả hai phía cùng chia sẻ 4 vCPU.

Trong các bảng số liệu, phần trăm giảm độ trễ tính theo `100 × (Trước − Sau) / Trước`, phần trăm tăng Throughput tính theo `100 × (Sau − Trước) / Trước`, và phân vị `p95`, `p99` tính theo phương pháp nearest-rank.

### Điều kiện đo và mã phiên bản (Đợt 1)

| Hạng mục | Giá trị |
|---|---|
| Máy Kaggle CPU | Intel Xeon 2.20 GHz, 4 vCPU, RAM 31,3 GiB, không bật GPU |
| Hệ điều hành & runtime | Linux 6.18.55, glibc 2.39, Python 3.12.3, SQLite 3.45.1 |
| Thư viện chính | `numpy` 2.2.6, `insightface` 2.0, `onnxruntime` 1.23.2 CPU, `uvicorn` 0.53.0 |
| Cấu hình server | Uvicorn 1 worker trên `127.0.0.1`; `OMP_NUM_THREADS=1`, `OPENBLAS_NUM_THREADS=1`, `MKL_NUM_THREADS=1` |
| Quy trình đo | Mỗi cấu hình đo chạy warm-up 5 request (không tính vào số liệu), nghỉ 2 giây trước khi đo, timeout 60 giây; lặp 3 cặp luân phiên (Trước–Sau, Sau–Trước, Trước–Sau) trên bản sao SQLite riêng |
| Theo dõi bộ nhớ | RAM Peak các lượt HTTP lấy theo `VmRSS` cao nhất mỗi 50 ms; các lượt đo tách riêng lấy theo `VmHWM` |
| Mã commit đối chứng | Bản gốc: `247db09d98f4cedcc9ad22fdbd112ba328324aa9` · Bản Pha 2 Đợt 1: `dce5f37bf98c7bc317dac43ce11786c98de9cca1` |
| Số liệu CSV gốc | [Bảng tổng hợp Trước vs Sau](benchmark/phase2/kaggle-final-dce5f37/ab-comparison.csv) · [Metadata phần cứng](benchmark/phase2/kaggle-final-dce5f37/sample-metadata.json) · [Kết quả kiểm thử lỗi bản gốc](benchmark/phase2/kaggle-final-dce5f37/r1-base.csv) · [Kết quả kiểm thử lỗi Pha 2](benchmark/phase2/kaggle-final-dce5f37/r1-phase2.csv) |

### Cách chạy lại

- **Tái lập lượt đo SQLite A/B Đợt 1 trên Kaggle CPU:** mở [Face Check-in Phase 2 Benchmark trên Kaggle](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-benchmark) (hoặc nạp [face-checkin-phase2-benchmark.ipynb](benchmark/phase2/face-checkin-phase2-benchmark.ipynb)) với Accelerator tắt và Internet bật để chạy [scripts/phase2_bench.py](../scripts/phase2_bench.py).
- **Chạy bộ đo PostgreSQL 16 Đợt 2 trên Kaggle CPU:** nạp [face-checkin-phase2-pg-benchmark.ipynb](benchmark/phase2/face-checkin-phase2-pg-benchmark.ipynb) (4 vCPU, Accelerator tắt, Internet bật) để cài PostgreSQL 16 cục bộ và chạy trọn bộ `prepare`, `ab-core`, `explain`, `bulkhead`, `small-pool`, `security`, `summarize` của [scripts/phase2_pg_bench.py](../scripts/phase2_pg_bench.py).
- **Chạy diễn tập ngắt PostgreSQL trên Docker Compose cục bộ:** sau khi dựng stack bằng `docker compose up -d --wait`, chạy:

```bash
uv run python scripts/drill_db_outage.py --base-url http://127.0.0.1:8000 --outage-seconds 5 --output artifacts/db_outage_drill
# Hoặc kiểm tra nhanh không cần Docker:
uv run python scripts/drill_db_outage.py --dry-run --output artifacts/db_outage_dry_run
```

- **Kiểm tra nhanh toàn bộ cổng chất lượng trên máy cá nhân:**

```bash
uv sync --python 3.12 --frozen --extra dev
export JWT_SECRET="$(uv run python -c 'import secrets; print(secrets.token_hex(32))')"
uv run ruff check . && uv run ruff format --check . && uv run lint-imports
uv run pytest -q -m "not real_model"
PHASE2_R1=1 uv run python -m unittest tests.unit.test_phase2_bench.TransactionTests -v
```
