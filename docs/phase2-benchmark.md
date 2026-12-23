# Đánh giá và kết quả cải tiến Pha 2

- **Benchmark PostgreSQL 16 (Kaggle CPU · 247db09 vs 943390a):** [Face Check-in Phase 2 PG16 Benchmark trên Kaggle](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-pg-benchmark) · [notebook trong repo](benchmark/phase2/face-checkin-phase2-pg-benchmark.ipynb) · [số liệu gốc kaggle-pg16-943390a](benchmark/phase2/kaggle-pg16-943390a/) · script [scripts/phase2_pg_bench.py](../scripts/phase2_pg_bench.py).
- **Benchmark SQLite (Kaggle CPU · 247db09 vs 943390a):** [Face Check-in Phase 2 Benchmark trên Kaggle](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-benchmark) · [notebook trong repo](benchmark/phase2/face-checkin-phase2-benchmark.ipynb) · [số liệu gốc kaggle-sqlite-943390a](benchmark/phase2/kaggle-sqlite-943390a/) · script [scripts/phase2_bench.py](../scripts/phase2_bench.py).

## 1. Giảm tải và kiểm soát quá tải inference khuôn mặt (Hiệu năng)

### Hiện trạng và số đo bản gốc

Trên bản gốc Pha 1, khi tăng số luồng gọi `POST /api/v1/checkins` từ 1 lên 8 trên máy Kaggle 4 vCPU, CPU nhanh chóng bão hòa và độ trễ tăng mạnh. Trên PostgreSQL 16, p95 tăng từ 238,12 ms (1 luồng, 4,67 req/s) lên 713,55 ms (4 luồng, 6,95 req/s) và 1.198,17 ms (8 luồng, 8,02 req/s). Trên SQLite, p95 tăng từ 162,56 ms (1 luồng) lên 536,22 ms (4 luồng) và 945,82 ms (8 luồng). Khi đo tách riêng bước xử lý ảnh ở mức 1 luồng, riêng phần suy luận mô hình AI mất 159,44 ms (p95). Ngoài ra, dưới tải hỗn hợp có nhiều request điểm danh đồng thời, suy luận CPU chiếm hết nhân xử lý làm chậm các request đọc lịch sử chạy cùng tiến trình.

### Giới hạn và cách xử lý

1. **Giới hạn module suy luận InsightFace:** Khi khởi tạo `FaceAnalysis` với gói buffalo_s, thư viện mặc định nạp đủ 5 module (detection, recognition, landmark_3d_68, landmark_2d_106, genderage), trong khi nghiệp vụ điểm danh chỉ cần detection và recognition. Nhóm giữ nguyên mô hình buffalo_s, kích thước đầu vào 640×640 và vector 512 chiều để tương thích hồ sơ cũ, chỉ giới hạn lại 2 module cần thiết ở [app/ml/insightface_embedder.py](../app/ml/insightface_embedder.py#L36-L43):

```python
runtime = FaceAnalysis(
    name=model_name,
    root=model_root,
    allowed_modules=["detection", "recognition"],
    providers=list(providers),
)
```

Độ tương đương vector đặc trưng giữa cấu hình 2 module (detection, recognition) và 5 module mặc định trên mô hình thật buffalo_s (512 chiều) đã được kiểm chứng trên Kaggle CPU ([notebook đối chiếu](https://www.kaggle.com/code/duttrnng/face-check-in-v01-parity-check), [v01-parity-result.json](benchmark/phase2/kaggle-sqlite-d7c0fec/v01-parity-result.json)): đạt **2/2 test** tại [tests/unit/test_v01_embedding_parity.py](../tests/unit/test_v01_embedding_parity.py) với `RUN_REAL_MODEL_TESTS=1`, cho cosine_similarity = 1,0, l2_diff = 0,0, max_abs_diff = 0,0 (trùng khớp từng bit).

2. **Giới hạn suy luận đồng thời (Inference Bulkhead):** Nhóm bổ sung lớp bọc `BoundedFaceEmbedder` tại [app/ml/bulkhead.py](../app/ml/bulkhead.py) dùng `threading.BoundedSemaphore` (tối đa 2 lượt chạy đồng thời qua `INFERENCE_MAX_CONCURRENT`, chờ tối đa 1000 ms qua `INFERENCE_WAIT_MS`) khi bật `INFERENCE_BULKHEAD_ENABLED=true`. Khi vượt ngưỡng, hệ thống trả lỗi 503 kèm header `Retry-After` và đánh dấu từ chối do quá tải trong log truy cập. Hành vi giới hạn đồng thời, trả 503 kèm `Retry-After` và giải phóng slot khi phát sinh lỗi đã đạt **6/6 test** tại [tests/unit/test_bulkhead.py](../tests/unit/test_bulkhead.py) và test tích hợp API tại [tests/api/test_phase2_round2.py](../tests/api/test_phase2_round2.py).

### Kết quả đo sau cải tiến

**Đối chứng `POST /api/v1/checkins` (1 hồ sơ) trên PostgreSQL 16 (trung vị qua 3 cặp luân phiên, 0 lỗi HTTP, [ab-pg-comparison.csv](benchmark/phase2/kaggle-pg16-943390a/ab-pg-comparison.csv)):**

| Số luồng | p95 trước (ms) | p95 sau (ms) | Thay đổi p95 | p99 trước → sau (ms) | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 180,26 | 71,98 | −60,07% | 200,60 → 79,69 | 6,06 → 15,79 (+160,48%) | 611.400 → 309.296 (−49,41%) |
| 2 | 288,81 | 104,71 | −63,74% | 312,27 → 143,66 | 7,97 → 22,17 (+178,10%) | 831.272 → 392.568 (−52,78%) |
| 4 | 650,05 | 218,11 | −66,45% | 787,71 → 225,94 | 8,36 → 24,15 (+188,83%) | 974.444 → 533.860 (−45,21%) |
| 8 | 1.087,70 | 446,95 | −58,91% | 1.298,84 → 526,07 | 8,91 → 24,63 (+176,44%) | 1.189.892 → 735.028 (−38,23%) |

**Đối chứng `POST /api/v1/checkins` (1 hồ sơ) trên SQLite (trung vị qua 3 cặp luân phiên, [ab-comparison.csv](benchmark/phase2/kaggle-sqlite-943390a/ab-comparison.csv)):**

| Số luồng | p95 trước (ms) | p95 sau (ms) | Thay đổi p95 | p99 trước → sau (ms) | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 272,20 | 80,80 | −70,32% | 317,29 → 89,90 | 4,09 → 13,19 (+222,78%) | 601.860 → 305.508 (−49,24%) |
| 2 | 334,99 | 126,28 | −62,30% | 357,15 → 156,40 | 6,57 → 19,43 (+195,73%) | 800.548 → 430.688 (−46,20%) |
| 4 | 685,31 | 247,89 | −63,83% | 796,26 → 286,77 | 7,41 → 22,85 (+208,14%) | 1.055.124 → 525.056 (−50,24%) |
| 8 | 1.139,89 | 553,66 | −51,43% | 1.260,58 → 931,19 | 8,48 → 22,91 (+170,17%) | 1.160.368 → 724.168 (−37,59%) |

**Kiểm chứng Inference Bulkhead dưới tải hỗn hợp trên PostgreSQL 16 (8 luồng POST + 4 luồng GET trong 20 giây, giới hạn 2 lượt, chờ tối đa 1.000 ms, [bulkhead-summary.json](benchmark/phase2/kaggle-pg16-943390a/bulkhead-summary.json)):**

| Chế độ | GET p95 (ms) | GET p99 (ms) | GET Throughput (req/s) | POST p95 (ms) | POST p99 (ms) | POST Goodput (req/s) | Tỷ lệ 503 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Tắt bulkhead | 326,69 | 379,62 | 18,63 | 539,49 | 606,72 | 19,73 | 0,00% |
| Bật bulkhead | **129,67** (−60,31%) | **162,28** (−57,25%) | **46,77** (+151,00%) | 677,78 | 718,53 | 13,86 | 0,00% |

Số liệu POST chỉ tính trên các phản hồi HTTP 201 thành công. Khi bật bulkhead, tổng số request GET hoàn tất tăng từ 375 lên 948 req (p95 giảm 60,31%, throughput tăng +151,00%), đổi lại POST xếp hàng chờ 2 slot suy luận nên p95 tăng từ 539,49 lên 677,78 ms và số lượt ghi giảm từ 397 xuống 281 req (tất cả đều xong trong cửa sổ chờ 1.000 ms, 0% bị trả 503).

## 2. Tối ưu truy vấn và so khớp hồ sơ khuôn mặt (Khả năng mở rộng)

### Hiện trạng và số đo bản gốc

Ở bản gốc, mỗi lượt điểm danh tải toàn bộ hồ sơ khuôn mặt từ database lên tầng ứng dụng, giải mã hết dữ liệu vector nhị phân, chuẩn hóa lại từng vector rồi mới ghép ma trận so khớp. Trên tập 1.000 hồ sơ, riêng bước đọc và so khớp đã tốn 77,85 ms (p95, tập hỗn hợp) và 84,39 ms (p95, tập cùng mô hình), đẩy điểm danh 4 luồng lên 1.098,42 ms trên PostgreSQL 16 (4,84 req/s) và 796,38 ms trên SQLite (6,59 req/s).

### Giới hạn và cách xử lý

Nhóm triển khai đồng bộ 3 lớp tối ưu:

1. **Lọc hồ sơ tương thích ngay tại database:** Đẩy điều kiện lọc theo `model_name` và `embedding_dim` xuống SQL tại [app/repositories/face_profile_repository.py](../app/repositories/face_profile_repository.py#L61-L73).
2. **Cache ma trận vector trong RAM:** Lưu sẵn ma trận vector đã chuẩn hóa trong bộ nhớ ([app/domain/entities.py](../app/domain/entities.py#L38-L43), [app/services/check_in_service.py](../app/services/check_in_service.py#L45-L64)). Mỗi lượt điểm danh kiểm tra dấu vân tay tập hồ sơ (số lượng, `max(id)`, `sum(id)`, `max(created_at)`) rồi tính thẳng điểm tương đồng nếu trùng, và tự hủy cache khi thêm/xóa hồ sơ hoặc xóa tài khoản ([user_repository.py](../app/repositories/user_repository.py#L43)).
3. **Composite Index trên bảng hồ sơ:** Bổ sung chỉ mục tổng hợp `(model_name, embedding_dim, id, created_at)` tại [app/models/face_profile.py](../app/models/face_profile.py#L19-L22) và migration [0003_add_face_profile_candidate_index.py](../alembic/versions/0003_add_face_profile_candidate_index.py).


### Kết quả đo sau cải tiến

Hai tập dữ liệu 1.000 hồ sơ: mixed gồm 500 hồ sơ cùng mô hình buffalo_s và 500 hồ sơ khác mô hình; pure gồm toàn bộ 1.000 hồ sơ cùng mô hình.

**Điểm danh toàn luồng trên PostgreSQL 16 (`POST /api/v1/checkins`, [ab-pg-comparison.csv](benchmark/phase2/kaggle-pg16-943390a/ab-pg-comparison.csv)):**

| Kịch bản | Số luồng | p95 trước (ms) | p95 sau (ms) | Thay đổi p95 | p99 trước → sau (ms) | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) |
|---|---:|---:|---:|---:|---:|---:|---:|
| mixed | 1 | 293,96 | 73,40 | −75,03% | 384,42 → 93,42 | 4,37 → 15,23 (+248,82%) | 592.916 → 306.984 (−48,22%) |
| mixed | 4 | 898,07 | 228,09 | −74,60% | 1.031,50 → 243,03 | 5,77 → 24,01 (+316,49%) | 983.916 → 557.580 (−43,33%) |
| pure | 1 | 320,89 | 69,03 | −78,49% | 373,10 → 75,42 | 4,09 → 15,90 (+288,71%) | 591.428 → 306.876 (−48,11%) |
| pure | 4 | 1.042,88 | 227,95 | −78,14% | 1.126,51 → 254,45 | 4,96 → 23,01 (+364,10%) | 969.260 → 561.440 (−42,08%) |

**Điểm danh toàn luồng trên SQLite (`POST /api/v1/checkins`, [ab-comparison.csv](benchmark/phase2/kaggle-sqlite-943390a/ab-comparison.csv)):**

| Kịch bản | Số luồng | p95 trước (ms) | p95 sau (ms) | Thay đổi p95 | p99 trước → sau (ms) | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) |
|---|---:|---:|---:|---:|---:|---:|---:|
| mixed | 1 | 311,83 | 87,70 | −71,87% | 370,70 → 109,11 | 3,97 → 13,05 (+228,74%) | 592.700 → 297.760 (−49,76%) |
| mixed | 4 | 950,43 | 219,86 | −76,87% | 1.184,39 → 281,35 | 5,67 → 22,48 (+296,33%) | 950.532 → 520.104 (−45,28%) |
| pure | 1 | 292,56 | 81,29 | −72,22% | 338,89 → 85,47 | 3,97 → 13,11 (+230,30%) | 587.800 → 299.860 (−48,99%) |
| pure | 4 | 1.108,39 | 230,50 | −79,20% | 1.203,17 → 270,81 | 5,23 → 22,43 (+328,71%) | 1.002.520 → 586.888 (−41,46%) |

**Đo tách bước đọc & so khớp trên SQLite (in-process, không nạp mô hình AI, tốc độ tính theo lượt/s, [ab-comparison.csv](benchmark/phase2/kaggle-sqlite-943390a/ab-comparison.csv)):**

| Kịch bản | Số luồng | p95 trước (ms) | p95 sau (ms) | Thay đổi p95 | p99 trước → sau (ms) | Tốc độ trước → sau (lượt/s) | RAM Peak trước → sau (KiB) |
|---|---:|---:|---:|---:|---:|---:|---:|
| mixed | 1 | 91,51 | 1,27 | −98,61% | 96,70 → 1,73 | 28,55 → 895,60 (+3.036,87%) | 194.276 → 192.352 (−0,99%) |
| pure | 1 | 100,14 | 1,61 | −98,39% | 104,22 → 2,27 | 23,19 → 729,63 (+3.045,74%) | 196.272 → 191.064 (−2,65%) |

**Kiểm thử tính đúng đắn của cache (chạy lại trên SQLite tạm qua [tests/api/test_gallery_cache.py](../tests/api/test_gallery_cache.py), đạt 4/4 kịch bản dưới đây):**

| Kịch bản | Cách kiểm tra | Kết quả thực tế |
|---|---|---|
| Dùng lại cache và tự hủy khi dữ liệu đổi | Gọi lấy ma trận hai lần liên tiếp rồi lần lượt thêm hồ sơ mới, xóa hồ sơ, xóa người dùng | Đạt — hai lần đầu dùng chung đúng một object trong RAM; thêm mới thì khớp ngay, xóa hồ sơ ném lỗi UnmatchedFace, xóa người dùng trả rỗng |
| So khớp chính xác và ưu tiên id nhỏ hơn khi bằng điểm | Tạo hai hồ sơ giống hệt nhau, một hồ sơ khác và một hồ sơ sai mô hình | Đạt — bỏ qua hồ sơ khác mô hình, chọn đúng hồ sơ có id nhỏ hơn, điểm tương đồng sai lệch dưới 1e-6 so với tính trực tiếp |
| Phát hiện dữ liệu vector bị hỏng | Chèn một dòng có khai báo 4 chiều nhưng dữ liệu thực tế chỉ chứa 8 byte (2 số thực) | Đạt — ném đúng lỗi ValueError có thông báo Corrupt embedding |
| Xử lý việc SQLite cấp lại id sau khi xóa | Xóa hồ sơ id 1 của người dùng A rồi thêm mặt khác cho người dùng B (nhận lại id 1) | Đạt — mặt mới khớp đúng người dùng B tại id 1, mặt cũ của người dùng A bị từ chối |

## 3. Chống ghi dở dữ liệu khi phát sinh lỗi (Toàn vẹn dữ liệu)

### Hiện trạng và kết quả kiểm chứng bản gốc

Theo đặc tả nghiệp vụ, khi điểm danh thất bại do ảnh không có khuôn mặt hoặc không khớp với ai, hệ thống vẫn phải lưu một bản ghi lịch sử thất bại. Cơ chế quản lý phiên ở bản gốc luôn commit giao dịch database mỗi khi gặp bất kỳ lỗi nghiệp vụ (`DomainError`) nào. Điều này tạo kẽ hở: nếu một lỗi nghiệp vụ khác không được phép lưu lịch sử phát sinh sau bước ghi tạm, bản ghi dở dang đó vẫn bị commit thay vì rollback. Khi kiểm chứng bằng 50 lượt độc lập (5 kịch bản, mỗi kịch bản 10 lượt) trên bản gốc, 10/10 lượt giả lập lỗi nghiệp vụ sau ghi tạm đều để sót bản ghi dở ([log bản gốc](benchmark/phase2/kaggle-sqlite-d7c0fec/r1-base.log)).

### Giới hạn và cách xử lý

Nhóm thu hẹp quy tắc commit trong [app/api/deps.py](../app/api/deps.py): chỉ commit khi yêu cầu thành công hoặc khi lỗi đúng là `NoFaceDetected` / `UnmatchedFace` đã tạo sẵn `record_id` hợp lệ; mọi `DomainError` khác và lỗi hệ thống đều rollback sạch. Quy tắc này đã đạt **11/11 test** tại [tests/api/test_phase2_audit.py](../tests/api/test_phase2_audit.py) và kiểm thử hồi quy trong [tests/api/test_phase2_round2.py](../tests/api/test_phase2_round2.py).

### Kết quả kiểm chứng sau cải tiến

Mỗi kịch bản được chạy 10 lượt độc lập (tổng 50 lượt):

| Kịch bản kiểm tra | Mã HTTP | Bản gốc | Sau cải tiến |
|---|---:|---|---|
| Ảnh không có khuôn mặt | 422 | 10/10 giữ 1 bản ghi | 10/10 giữ 1 bản ghi |
| Ảnh không khớp hồ sơ nào | 404 | 10/10 giữ 1 bản ghi | 10/10 giữ 1 bản ghi |
| Ảnh rỗng hoặc hỏng | 400 | 0/10 ghi dở | 0/10 ghi dở |
| Lỗi hệ thống sau khi ghi tạm | 500 | 0/10 ghi dở | 0/10 ghi dở |
| Lỗi nghiệp vụ giả lập sau khi ghi tạm unmatched | 422 | 10/10 ghi dở | 0/10 ghi dở |

Toàn bộ 50/50 lượt trên bản sau cải tiến rollback sạch khi gặp lỗi không được phép lưu và giữ đủ 20 bản ghi lịch sử thất bại bắt buộc ([log sau cải tiến](benchmark/phase2/kaggle-sqlite-d7c0fec/r1-phase2.log)).

## 4. Xác thực thiết bị và giới hạn tần suất điểm danh (Bảo mật)

### Hiện trạng

Ở bản gốc, `POST /api/v1/checkins` mở công khai không có cơ chế xác thực thiết bị điểm danh hay giới hạn tần suất gọi, dễ bị kẻ xấu lợi dụng để tấn công máy chủ, giả mạo đánh cắp thông tin.

### Cách xử lý

- Nhóm thêm bảng `devices` qua migration [0004_add_devices_table.py](../alembic/versions/0004_add_devices_table.py) cùng nhóm API quản trị tại [app/api/v1/devices.py](../app/api/v1/devices.py) để Admin cấp, liệt kê và thu hồi khóa thiết bị. Khi tạo mới, hệ thống trả khóa gốc một lần duy nhất, còn trong database chỉ lưu bản băm SHA-256. Khi bật `REQUIRE_DEVICE_KEY=true`, mọi lượt gọi `POST /api/v1/checkins` phải kèm header `X-Device-Key` hợp lệ; nếu thiếu hoặc rỗng, request bị trả lỗi 401 ngay trước khi mở phiên database.

- Song song đó, nhóm bổ sung bộ rate-limit theo thuật toán token bucket trong RAM tại [app/api/rate_limit.py](../app/api/rate_limit.py) (giới hạn LRU 10.000 khóa, bật bằng `RATE_LIMIT_ENABLED=true`). Hạn mức được kiểm tra theo từng thiết bị hoặc địa chỉ IP ngay trước bước giải mã ảnh và suy luận AI; khi vượt ngưỡng, hệ thống trả lỗi 429 kèm header `Retry-After`.

File kiểm thử API cho mục này: [tests/api/test_device_security_api.py](../tests/api/test_device_security_api.py).


### Kết quả đo trên PostgreSQL 16

Bài đo chạy 6 tác nhân đồng thời với cấu hình bật xác thực thiết bị và hạn mức 10 request mỗi 60 giây ([security-summary.json](benchmark/phase2/kaggle-pg16-943390a/security-summary.json)), tất cả 6 kịch bản đều đạt:

| Tác nhân | Tổng req | Mã HTTP thực tế | Tỷ lệ 401 | Tỷ lệ 429 | p95 (ms) | Kết quả |
|---|---:|---|---:|---:|---:|---|
| Thiết bị hợp lệ | 10 | 201: 10 | 0,00% | 0,00% | 708,53 | Đạt |
| Thiết bị đã thu hồi khóa | 20 | 401: 20 | 100,00% | 0,00% | 13,44 | Đạt |
| Thiếu khóa thiết bị | 10 | 401: 10 | 100,00% | 0,00% | 6,83 | Đạt |
| Khóa sai | 10 | 401: 10 | 100,00% | 0,00% | 12,12 | Đạt |
| Thiết bị gửi dồn dập | 300 | 201: 10, 429: 290 | 0,00% | 96,67% | 226,78 | Đạt |
| Người đọc lịch sử hợp lệ | 100 | 200: 100 | 0,00% | 0,00% | 370,56 | Đạt |


## 5. Tách luồng đọc/ghi và giải phóng kết nối database (Sẵn sàng & tài nguyên)

### Hiện trạng

Ở bản gốc, các route đọc/xóa lịch sử (`GET`/`DELETE /api/v1/checkins`) dùng chung dependency `CheckInService` vốn kéo theo `FaceEmbedder`, làm tiến trình nạp mô hình AI và ngốn thêm hàng trăm MiB RAM ngay cả khi chỉ tra cứu lịch sử. Ngoài ra, `POST /api/v1/checkins` giữ một DB session mở xuyên suốt thời gian chạy suy luận CPU.

### Cách xử lý

- Tạo [app/services/check_in_read_service.py](../app/services/check_in_read_service.py) không phụ thuộc `FaceEmbedder` cho toàn bộ thao tác `GET`/`DELETE /api/v1/checkins`.
- Tách `POST /api/v1/checkins` ([app/api/v1/check_ins.py](../app/api/v1/check_ins.py)) thành hai pha: bước trích xuất vector (`embed_image`) chạy khi **không giữ DB session**, sau đó mới mở phiên ngắn (`open_db_session`) để so khớp, ghi lịch sử và đọc `full_name` trong cùng giao dịch (`match_and_record` + `get_user_full_name`), vẫn bảo toàn quy tắc rollback ở mục 3.

File kiểm thử API cho mục này: [tests/api/test_checkin_session_api.py](../tests/api/test_checkin_session_api.py).

### Kết quả đo sau cải tiến

**Tra cứu lịch sử `GET /api/v1/checkins` trên PostgreSQL 16 (1.000 request mỗi mức):**

| Số luồng | p95 trước → sau (ms) | Thay đổi p95 | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) | Thay đổi RAM Peak |
|---:|---:|---:|---:|---:|---:|
| 1 | 14,20 → 13,74 | −3,23% | 81,97 → 83,90 | 549.008 → 202.360 | −63,14% |
| 2 | 21,60 → 22,42 | +3,83% | 108,38 → 104,93 | 783.128 → 201.940 | −74,21% |
| 4 | 51,60 → 52,04 | +0,85% | 99,09 → 98,85 | 1.129.012 → 208.140 | −81,56% |
| 8 | 127,82 → 127,18 | −0,50% | 91,95 → 91,22 | 1.289.988 → 206.384 | −84,00% |

**Tra cứu lịch sử `GET /api/v1/checkins` trên SQLite (1.000 request mỗi mức):**

| Số luồng | p95 trước → sau (ms) | Thay đổi p95 | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) | Thay đổi RAM Peak |
|---:|---:|---:|---:|---:|---:|
| 1 | 10,23 → 9,37 | −8,43% | 108,63 → 117,79 | 542.452 → 187.228 | −65,48% |
| 2 | 19,76 → 18,79 | −4,92% | 120,98 → 125,16 | 783.200 → 186.056 | −76,24% |
| 4 | 57,96 → 54,76 | −5,52% | 89,20 → 94,27 | 1.150.632 → 192.548 | −83,27% |
| 8 | 154,72 → 152,50 | −1,43% | 64,94 → 64,98 | 1.284.120 → 194.652 | −84,84% |

**Đo cold start `GET /api/v1/checkins` trên PostgreSQL 16:**

| Chỉ số | Trước (Pha 1) | Sau (Pha 2)  | Thay đổi |
|---|---:|---:|---|
| Độ trễ GET đầu tiên (ms) | 1.158,35 | **20,95** | −98,19% |
| Số lần gọi `get_embedder()` | 1 | **0** | Không thêm embedder |
| VmRSS trước → sau GET đầu (KiB) | 181.824 → 554.996 | 182.640 → **201.816** | Tiết kiệm ~345 MiB |

VmRSS (Virtual Memory Resident Set Size) là lượng RAM vật lý thật mà tiến trình server đang chiếm giữ (đọc trực tiếp từ file /proc/<pid>/status trên Linux).

## 6. Quan sát vận hành và kiểm tra sức khỏe dịch vụ (Vận hành)

### Hiện trạng

- Ở bản gốc, ứng dụng chỉ có GET /health mặc định trả về {"status": "ok"}, chưa tách kiểm tra tiến trình sống và kiểm tra kết nối database.
- Ở bản gốc chưa có logging ở tầng ứng dụng (chỉ có log chữ thường mặc định của Uvicorn), chưa có mã truy vết cho từng request và chưa ghi log JSON thời gian tách theo từng công đoạn xử lý.

### Cách xử lý

Nhóm thêm middleware quan sát tại [app/api/observability.py](../app/api/observability.py) để đọc hoặc tự sinh mã truy vết `X-Request-Id` gắn vào mọi phản hồi HTTP. Với mỗi request, hệ thống ghi một dòng log JSON tới logger `app.access` gồm mã truy vết, phương thức, đường dẫn, mã trạng thái, tổng thời gian xử lý và thời gian tách theo từng công đoạn (suy luận AI, so khớp, truy vấn database, trạng thái cache, thiết bị và quá tải). Log không chứa request body, header xác thực, khóa thiết bị, ảnh hay vector đặc trưng.

Ở tầng kiểm tra sức khỏe ([app/api/health.py](../app/api/health.py)), nhóm giữ nguyên `GET /health` để tương thích ngược và tách thêm hai endpoint riêng. `GET /health/live` luôn trả về mã 200, còn `GET /health/ready` chạy câu lệnh kiểm tra kết nối database có giới hạn thời gian kèm trạng thái đã nạp mô hình Embedder hay chưa.

### Kết quả kiểm chứng

**1. Ghi log JSON và truy vết request - [tests/api/test_observability.py](../tests/api/test_observability.py) (6/6 đạt):**

| Kịch bản kiểm thử | Kết quả |
|---|---|
| Gọi hàm ghi metric lúc không có request nào | Đạt, không bị lỗi |
| Client gửi X-Request-Id quá dài, có ký tự lạ hoặc bỏ trống | Đạt, tự lọc sạch, cắt gọn hoặc tạo mã mới |
| Client gọi một API thường không gửi ID | Đạt, trả về có ID, log gọn 5 thông tin cơ bản |
| Client gửi ảnh, token, key thiết bị kèm ID riêng | Đạt, giữ đúng ID, log đủ thời gian từng bước và không in bí mật/ảnh |
| Một request lỗi 500, ngay sau đó có request khác 200 | Đạt, log tách đúng 2 dòng, không lẫn thông tin sang request sau |
| Chạy bằng cấu hình log mặc định của Uvicorn | Đạt, vẫn in đúng 1 dòng JSON, không mất log hay in 2 lần |

**2. Kiểm tra sức khỏe /health, /health/live, /health/ready - [tests/api/test_health_probes.py](../tests/api/test_health_probes.py) (3/3 đạt):**

| Kịch bản kiểm thử | Kết quả |
|---|---|
| Database đang hoạt động bình thường | Đạt, cả 3 đường dẫn đều trả về mã 200 |
| Database bị sập | Đạt, /health/live vẫn trả về mã 200, /health/ready trả về mã 503 |
| Database bị treo chậm quá giờ cho phép | Đạt, /health/ready tự ngắt sớm và trả về mã 503 |

**3. Script diễn tập ngắt database - [tests/api/test_drill_db_outage.py](../tests/api/test_drill_db_outage.py) (4/4 đạt):**

| Kịch bản kiểm thử | Kết quả |
|---|---|
| Tắt database rồi bật lại bình thường | Đạt, báo đúng lúc mất (503) và hồi phục (200), app không restart, xuất CSV/JSON |
| Giả lập lúc tắt database mà app bị chết hoặc tự restart | Đạt, script báo FAIL |
| Giả lập tắt database nhưng /health/ready không chịu báo 503 | Đạt, hết giờ báo FAIL, vẫn tự bật lại database |
| Chạy thử chế độ giả lập --dry-run (không cần Docker) | Đạt, chạy xong không lỗi |


## 7. Điều kiện đo và cách chạy lại

### Điều kiện đo và mã phiên bản

| Hạng mục | Benchmark PostgreSQL 16 | Benchmark SQLite |
|---|---|---|
| Máy Kaggle CPU | Intel Xeon 2.20 GHz, 4 vCPU, RAM 31,3 GiB, không bật GPU | Intel Xeon 2.20 GHz, 4 vCPU, RAM 31,3 GiB, không bật GPU |
| Hệ điều hành & DB | Linux 6.18.67+, glibc 2.39, Python 3.12.3, PostgreSQL 16.16 | Linux 6.18.67+, glibc 2.39, Python 3.12.3, SQLite 3.45.1 |
| Thư viện chính | numpy 2.2.6, insightface 2.0, onnxruntime 1.23.2, uvicorn 0.53.0, psycopg 3.3.5, sqlalchemy 2.0.54 | numpy 2.2.6, insightface 2.0, onnxruntime 1.23.2, uvicorn 0.53.0 |
| Cấu hình server | Uvicorn 1 worker trên 127.0.0.1; `OMP/OPENBLAS/MKL_NUM_THREADS=1`; 3 cặp luân phiên trên bản sao DB riêng | Như trên; warm-up 5 request, nghỉ 2 giây trước khi đo |
| Mã commit đối chứng | 247db09d vs 943390a0 | 247db09d vs 943390a0 |
| Số liệu gốc trong repo | [kaggle-pg16-943390a/](benchmark/phase2/kaggle-pg16-943390a/) | [kaggle-sqlite-943390a/](benchmark/phase2/kaggle-sqlite-943390a/) |

Trong các bảng số liệu, phần trăm giảm độ trễ tính theo 100 × (Trước − Sau) / Trước, phần trăm tăng Throughput tính theo 100 × (Sau − Trước) / Trước, và phân vị p95, p99 tính theo phương pháp nearest-rank.

### Cách chạy lại và kiểm tra cổng chất lượng

- **Tái lập benchmark PostgreSQL 16 trên Kaggle CPU:** mở [Face Check-in Phase 2 PG16 Benchmark](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-pg-benchmark) (hoặc nạp [face-checkin-phase2-pg-benchmark.ipynb](benchmark/phase2/face-checkin-phase2-pg-benchmark.ipynb)) với 4 vCPU, Accelerator tắt, Internet bật.
- **Tái lập benchmark SQLite trên Kaggle CPU:** mở [Face Check-in Phase 2 Benchmark](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-benchmark) (hoặc nạp [face-checkin-phase2-benchmark.ipynb](benchmark/phase2/face-checkin-phase2-benchmark.ipynb)) với Accelerator tắt, Internet bật.
- **Chạy diễn tập ngắt PostgreSQL với Docker Compose:**

```bash
uv run python scripts/drill_db_outage.py --base-url http://127.0.0.1:8000 --outage-seconds 5 --output artifacts/db_outage_drill
# Kiểm tra nhanh chế độ mô phỏng không cần Docker:
uv run python scripts/drill_db_outage.py --dry-run --output artifacts/db_outage_dry_run
```

- **Kiểm tra toàn bộ cổng chất lượng mã nguồn trên máy cá nhân (ruff, lint-imports, pytest):**

```bash
uv sync --python 3.12 --frozen --extra dev
export JWT_SECRET="$(uv run python -c 'import secrets; print(secrets.token_hex(32))')"
uv run ruff check . && uv run ruff format --check . && uv run lint-imports
uv run pytest -q -m "not real_model"
PHASE2_R1=1 uv run python -m unittest tests.unit.test_phase2_bench.TransactionTests -v
```
