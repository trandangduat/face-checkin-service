# Đánh giá và kết quả cải tiến Pha 2

- **Benchmark PostgreSQL 16 (Kaggle CPU · 247db09 vs 4414d43):** [Face Check-in Phase 2 PG16 Benchmark trên Kaggle](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-pg-benchmark) · [notebook trong repo](benchmark/phase2/face-checkin-phase2-pg-benchmark.ipynb) · [số liệu gốc kaggle-pg16-4414d43](benchmark/phase2/kaggle-pg16-4414d43/) · script [scripts/phase2_pg_bench.py](../scripts/phase2_pg_bench.py).
- **Benchmark SQLite (Kaggle CPU · 247db09 vs d7c0fec):** [Face Check-in Phase 2 Benchmark trên Kaggle](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-benchmark) · [notebook trong repo](benchmark/phase2/face-checkin-phase2-benchmark.ipynb) · [số liệu gốc kaggle-sqlite-d7c0fec](benchmark/phase2/kaggle-sqlite-d7c0fec/) · script [scripts/phase2_bench.py](../scripts/phase2_bench.py).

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

2. **Giới hạn suy luận đồng thời (Inference Bulkhead):** Nhóm bổ sung lớp bọc `BoundedFaceEmbedder` tại [app/ml/bulkhead.py](../app/ml/bulkhead.py) dùng `threading.BoundedSemaphore` (tối đa 2 lượt chạy đồng thời qua `INFERENCE_MAX_CONCURRENT`, chờ tối đa 1000 ms qua `INFERENCE_WAIT_MS`) khi bật `INFERENCE_BULKHEAD_ENABLED=true`. Khi vượt ngưỡng, hệ thống trả lỗi 503 kèm header `Retry-After` và đánh dấu từ chối do quá tải trong log truy cập. Hành vi giới hạn đồng thời, trả 503 kèm `Retry-After` và giải phóng slot khi phát sinh lỗi đã đạt **6/6 test** tại [tests/unit/test_bulkhead.py](../tests/unit/test_bulkhead.py) và **5/5 test tích hợp API** tại [tests/api/test_phase2_round2.py](../tests/api/test_phase2_round2.py).

### Kết quả đo sau cải tiến

**Đối chứng `POST /api/v1/checkins` (1 hồ sơ) trên PostgreSQL 16 (trung vị qua 3 cặp luân phiên, 0 lỗi HTTP, [ab-pg-comparison.csv](benchmark/phase2/kaggle-pg16-4414d43/ab-pg-comparison.csv)):**

| Số luồng | p95 trước (ms) | p95 sau (ms) | Thay đổi p95 | p99 trước → sau (ms) | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 238,12 | 71,10 | −70,14% | 306,99 → 87,67 | 4,67 → 15,47 (+231,04%) | 606.328 → 309.992 (−48,87%) |
| 2 | 351,36 | 105,70 | −69,92% | 389,92 → 130,96 | 6,65 → 20,81 (+212,87%) | 896.048 → 438.328 (−51,08%) |
| 4 | 713,55 | 239,40 | −66,45% | 898,51 → 307,24 | 6,95 → 21,91 (+214,99%) | 932.780 → 546.100 (−41,45%) |
| 8 | 1.198,17 | 467,49 | −60,98% | 1.293,11 → 540,28 | 8,02 → 22,47 (+180,19%) | 1.172.028 → 708.672 (−39,53%) |

**Đối chứng `POST /api/v1/checkins` (1 hồ sơ) trên SQLite (trung vị qua 3 cặp luân phiên, [ab-comparison.csv](benchmark/phase2/kaggle-sqlite-d7c0fec/ab-comparison.csv)):**

| Số luồng | p95 trước (ms) | p95 sau (ms) | Thay đổi p95 | p99 trước → sau (ms) | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 162,56 | 64,06 | −60,59% | 185,22 → 79,77 | 6,70 → 16,77 (+150,38%) | 578.332 → 298.480 (−48,39%) |
| 2 | 255,29 | 92,24 | −63,87% | 281,91 → 110,10 | 8,82 → 24,46 (+177,52%) | 825.096 → 394.756 (−52,16%) |
| 4 | 536,22 | 193,55 | −63,90% | 619,89 → 254,32 | 9,70 → 27,18 (+180,31%) | 994.164 → 601.532 (−39,49%) |
| 8 | 945,82 | 483,68 | −48,86% | 1.130,58 → 935,78 | 10,41 → 27,98 (+168,79%) | 1.197.476 → 709.896 (−40,72%) |

**Kiểm chứng Inference Bulkhead dưới tải hỗn hợp trên PostgreSQL 16 (8 luồng POST + 4 luồng GET trong 20 giây, giới hạn 2 lượt, chờ tối đa 1.000 ms, [bulkhead-summary.json](benchmark/phase2/kaggle-pg16-4414d43/bulkhead-summary.json)):**

| Chế độ | GET p95 (ms) | GET p99 (ms) | GET Throughput (req/s) | POST p95 (ms) | POST p99 (ms) | POST Goodput (req/s) | Tỷ lệ 503 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Tắt bulkhead | 294,99 | 350,00 | 21,50 | 607,15 | 692,70 | 17,64 | 0,00% |
| Bật bulkhead | **118,29** (−59,90%) | **163,92** (−53,16%) | **50,87** (+136,57%) | 736,24 | 830,02 | 12,84 | 0,00% |

Số liệu POST chỉ tính trên các phản hồi HTTP 201 thành công. Khi bật bulkhead, tổng số request GET hoàn tất tăng từ 434 lên 1.034 req (p95 giảm 59,90%, throughput tăng +136,57%), đổi lại POST xếp hàng chờ 2 slot suy luận nên p95 tăng từ 607,15 lên 736,24 ms và số lượt ghi giảm từ 356 xuống 261 req (tất cả đều xong trong cửa sổ chờ 1.000 ms, 0% bị trả 503).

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

**Điểm danh toàn luồng trên PostgreSQL 16 (`POST /api/v1/checkins`, [ab-pg-comparison.csv](benchmark/phase2/kaggle-pg16-4414d43/ab-pg-comparison.csv)):**

| Kịch bản | Số luồng | p95 trước (ms) | p95 sau (ms) | Thay đổi p95 | p99 trước → sau (ms) | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) |
|---|---:|---:|---:|---:|---:|---:|---:|
| mixed | 1 | 280,01 | 68,03 | −75,70% | 293,14 → 74,37 | 4,36 → 15,58 (+256,99%) | 602.668 → 305.772 (−49,26%) |
| mixed | 4 | 946,76 | 256,91 | −72,86% | 985,96 → 310,46 | 5,17 → 21,33 (+312,63%) | 1.009.888 → 533.316 (−47,19%) |
| pure | 1 | 319,57 | 69,34 | −78,30% | 344,60 → 72,33 | 4,21 → 15,51 (+268,75%) | 596.528 → 305.396 (−48,80%) |
| pure | 4 | 1.098,42 | 240,22 | −78,13% | 1.189,61 → 257,75 | 4,84 → 22,01 (+354,70%) | 980.096 → 537.244 (−45,18%) |

Khoảng p95 tại kịch bản pure 4 luồng trên PostgreSQL 16 không chồng lấn (1.042,54–1.155,08 ms xuống 232,58–246,50 ms), đạt mức tương đương với khi chỉ có 1 hồ sơ (239,40 ms).

**Điểm danh toàn luồng trên SQLite (`POST /api/v1/checkins`, [ab-comparison.csv](benchmark/phase2/kaggle-sqlite-d7c0fec/ab-comparison.csv)):**

| Kịch bản | Số luồng | p95 trước (ms) | p95 sau (ms) | Thay đổi p95 | p99 trước → sau (ms) | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) |
|---|---:|---:|---:|---:|---:|---:|---:|
| mixed | 1 | 214,65 | 63,47 | −70,43% | 228,59 → 65,16 | 6,11 → 16,73 (+173,99%) | 576.720 → 294.640 (−48,91%) |
| mixed | 4 | 750,35 | 195,09 | −74,00% | 850,76 → 237,99 | 7,28 → 27,30 (+275,08%) | 919.632 → 570.156 (−38,00%) |
| pure | 1 | 214,17 | 65,89 | −69,24% | 236,88 → 71,69 | 5,91 → 16,67 (+181,78%) | 609.156 → 294.768 (−51,61%) |
| pure | 4 | 796,38 | 219,05 | −72,49% | 836,34 → 294,89 | 6,59 → 26,71 (+305,07%) | 1.001.640 → 562.372 (−43,85%) |

**Đo tách bước đọc & so khớp trên SQLite (in-process, không nạp mô hình AI, tốc độ tính theo lượt/s, [ab-comparison.csv](benchmark/phase2/kaggle-sqlite-d7c0fec/ab-comparison.csv)):**

| Kịch bản | Số luồng | p95 trước (ms) | p95 sau (ms) | Thay đổi p95 | p99 trước → sau (ms) | Tốc độ trước → sau (lượt/s) | RAM Peak trước → sau (KiB) |
|---|---:|---:|---:|---:|---:|---:|---:|
| mixed | 1 | 77,85 | 1,04 | −98,67% | 79,75 → 1,47 | 34,03 → 1.082,54 (+3.080,84%) | 194.364 → 192.136 (−1,15%) |
| pure | 1 | 84,39 | 1,26 | −98,51% | 92,12 → 1,77 | 27,34 → 873,37 (+3.094,44%) | 196.132 → 190.720 (−2,76%) |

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

- Nhóm thêm bảng `devices` qua migration [0004_add_devices_table.py](../alembic/versions/0004_add_devices_table.py) cùng nhóm API quản trị tại [app/api/v1/devices.py](../app/api/v1/devices.py) để Admin cấp, liệt kê và thu hồi khóa thiết bị. Khi tạo mới, hệ thống trả khóa gốc một lần duy nhất, còn trong database chỉ lưu bản băm SHA-256 và đối chiếu bằng `hmac.compare_digest`. Khi bật `REQUIRE_DEVICE_KEY=true`, mọi lượt gọi `POST /api/v1/checkins` phải kèm header `X-Device-Key` hợp lệ; nếu thiếu hoặc rỗng, request bị trả lỗi 401 ngay trước khi mở phiên database.

- Song song đó, nhóm bổ sung bộ rate-limit theo thuật toán token bucket trong RAM tại [app/api/rate_limit.py](../app/api/rate_limit.py) (giới hạn LRU 10.000 khóa, bật bằng `RATE_LIMIT_ENABLED=true`). Hạn mức được kiểm tra theo từng thiết bị hoặc địa chỉ IP ngay trước bước giải mã ảnh và suy luận AI; khi vượt ngưỡng, hệ thống trả lỗi 429 kèm header `Retry-After`.

Phần vòng đời thiết bị, giới hạn tần suất và migration 0004 đã vượt qua toàn bộ kiểm thử: 6/6 test ở [tests/unit/test_device_service.py](../tests/unit/test_device_service.py), 7/7 test ở [tests/unit/test_rate_limiter.py](../tests/unit/test_rate_limiter.py), 3/3 test ở [tests/integration/test_device_repository.py](../tests/integration/test_device_repository.py) cùng các bài kiểm thử tích hợp API trong [tests/api/test_phase2_round2.py](../tests/api/test_phase2_round2.py).

### Kết quả đo trên PostgreSQL 16

Bài đo chạy 6 tác nhân đồng thời với cấu hình bật xác thực thiết bị và hạn mức 10 request mỗi 60 giây ([security-summary.json](benchmark/phase2/kaggle-pg16-4414d43/security-summary.json)), tất cả 6 kịch bản đều đạt:

| Tác nhân | Tổng req | Mã HTTP thực tế | Tỷ lệ 401 | Tỷ lệ 429 | p95 (ms) | Kết quả |
|---|---:|---|---:|---:|---:|---|
| Thiết bị hợp lệ | 10 | 201: 10 | 0,00% | 0,00% | 734,33 | Đạt |
| Thiết bị đã thu hồi khóa | 20 | 401: 20 | 100,00% | 0,00% | 11,50 | Đạt |
| Thiếu khóa thiết bị | 10 | 401: 10 | 100,00% | 0,00% | 6,81 | Đạt |
| Khóa sai | 10 | 401: 10 | 100,00% | 0,00% | 15,05 | Đạt |
| Thiết bị gửi dồn dập | 300 | 201: 10, 429: 290 | 0,00% | 96,67% | 191,29 | Đạt |
| Người đọc lịch sử hợp lệ | 100 | 200: 100 | 0,00% | 0,00% | 274,24 | Đạt |

Trong bài đo, request từ thiết bị hợp lệ không bị chặn nhầm, khóa thiếu hoặc sai và khóa đã thu hồi đều bị từ chối tức thời (p95 dưới 16 ms), thiết bị gửi dồn dập bị chặn 96,67%, và luồng đọc lịch sử vẫn thông suốt hoàn toàn.

## 5. Tách luồng đọc/ghi và giải phóng kết nối database (Sẵn sàng & tài nguyên)

### Hiện trạng

Ở bản gốc, các route đọc/xóa lịch sử (`GET`/`DELETE /api/v1/checkins`) dùng chung dependency `CheckInService` vốn kéo theo `FaceEmbedder`, làm tiến trình nạp mô hình AI và ngốn thêm hàng trăm MiB RAM ngay cả khi chỉ tra cứu lịch sử. Ngoài ra, `POST /api/v1/checkins` giữ một DB session mở xuyên suốt thời gian chạy suy luận CPU.

### Cách xử lý

- Tạo [app/services/check_in_read_service.py](../app/services/check_in_read_service.py) không phụ thuộc `FaceEmbedder` cho toàn bộ thao tác `GET`/`DELETE /api/v1/checkins`.
- Tách `POST /api/v1/checkins` ([app/api/v1/check_ins.py](../app/api/v1/check_ins.py)) thành hai pha: bước trích xuất vector (`embed_image`) chạy khi **không giữ DB session**, sau đó mới mở phiên ngắn (`open_check_in_session`) để so khớp, ghi lịch sử và đọc `full_name` trong cùng giao dịch (`match_and_record` + `get_user_full_name`), vẫn bảo toàn quy tắc rollback ở mục 3.

### Kết quả đo sau cải tiến

**Tra cứu lịch sử `GET /api/v1/checkins` trên PostgreSQL 16 (1.000 request mỗi mức, [ab-pg-comparison.csv](benchmark/phase2/kaggle-pg16-4414d43/ab-pg-comparison.csv)):**

| Số luồng | p95 trước (ms) | p95 sau (ms) | Thay đổi p95 | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) | Thay đổi RAM Peak |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 11,42 | 11,46 | +0,35% | 101,83 → 102,24 | 549.976 → 206.928 | −62,38% |
| 2 | 18,48 | 18,80 | +1,78% | 126,71 → 127,22 | 782.764 → 202.332 | −74,15% |
| 4 | 44,11 | 41,44 | −6,05% | 114,72 → 120,43 | 1.125.492 → 208.348 | −81,49% |
| 8 | 117,49 | 114,60 | −2,46% | 105,68 → 107,01 | 1.298.300 → 212.428 | −83,64% |

**Tra cứu lịch sử `GET /api/v1/checkins` trên SQLite (1.000 request mỗi mức, [ab-comparison.csv](benchmark/phase2/kaggle-sqlite-d7c0fec/ab-comparison.csv)):**

| Số luồng | p95 trước (ms) | p95 sau (ms) | Thay đổi p95 | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) | Thay đổi RAM Peak |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 6,51 | 6,55 | +0,58% | 163,40 → 168,47 | 526.924 → 187.028 | −64,51% |
| 2 | 13,15 | 12,66 | −3,72% | 179,07 → 186,20 | 778.820 → 191.988 | −75,35% |
| 4 | 38,99 | 39,12 | +0,34% | 129,24 → 127,67 | 1.141.468 → 188.236 | −83,51% |
| 8 | 109,76 | 108,89 | −0,79% | 86,73 → 87,77 | 1.320.496 → 189.672 | −85,64% |

**Đo khởi động lạnh `GET /api/v1/checkins` trên PostgreSQL 16 ([small-pool-summary.json](benchmark/phase2/kaggle-pg16-4414d43/small-pool-summary.json)):**

| Chỉ số | Bản gốc (247db09) | Bản Pha 2 (4414d43) | Thay đổi |
|---|---:|---:|---|
| Độ trễ GET đầu tiên (ms) | 935,80 | **16,45** | −98,24% |
| Số lần gọi `get_embedder()` | 1 | **0** | Không nạp AI |
| VmRSS trước → sau GET đầu (KiB) | 183.100 → 541.048 | 187.072 → **206.288** | Tiết kiệm ~327 MiB |

Ở bản Pha 2, `/health/ready` ghi nhận embedder_loaded = false sau lượt GET đầu tiên.

## 6. Quan sát vận hành và kiểm tra sức khỏe dịch vụ (Vận hành)

### Hiện trạng

Ở bản gốc, ứng dụng chỉ có `GET /health` trả `{"status": "ok"}`, chưa tách liveness/readiness để kiểm tra kết nối DB, chưa có mã truy vết request và chưa ghi thời gian tách theo từng công đoạn xử lý.

### Cách xử lý

Nhóm thêm middleware quan sát tại [app/api/observability.py](../app/api/observability.py) để đọc hoặc tự sinh mã truy vết `X-Request-Id` gắn vào mọi phản hồi HTTP. Với mỗi request, hệ thống ghi một dòng log JSON tới logger `app.access` gồm mã truy vết, phương thức, đường dẫn, mã trạng thái, tổng thời gian xử lý và thời gian tách theo từng công đoạn (suy luận AI, so khớp, truy vấn database, trạng thái cache, thiết bị và quá tải). Log tuyệt đối không chứa request body, header xác thực, khóa thiết bị, ảnh hay vector đặc trưng.

Ở tầng kiểm tra sức khỏe ([app/api/health.py](../app/api/health.py)), nhóm giữ nguyên `GET /health` để tương thích ngược và tách thêm hai endpoint riêng. `GET /health/live` luôn trả 200 mà không chạm tới database hay mô hình AI, còn `GET /health/ready` chạy câu lệnh kiểm tra kết nối database có giới hạn thời gian và trả 200 hoặc 503 kèm trạng thái đã nạp mô hình hay chưa, không để lộ chuỗi kết nối hay stack trace.

Cuối cùng, nhóm bổ sung script diễn tập ngắt database tại [scripts/drill_db_outage.py](../scripts/drill_db_outage.py). Khi dừng rồi khởi động lại PostgreSQL, script đo thời gian phát hiện sự cố và hồi phục, đồng thời kiểm tra `/health/live` vẫn giữ 200 và container ứng dụng không bị khởi động lại. Script xuất kết quả ra CSV/JSON và hỗ trợ chế độ chạy mô phỏng (`--dry-run`).

### Kết quả kiểm chứng

Bộ kiểm thử [tests/api/test_observability.py](../tests/api/test_observability.py) đạt 14/14 test, bao phủ việc sinh và làm sạch mã truy vết, định dạng log JSON và ẩn bí mật, xuất log dưới Uvicorn mặc định, không rò rỉ chuỗi kết nối khi lỗi database, timeout của `/health/ready` cũng như các chuyển trạng thái trong script diễn tập.

Khi chạy trực tiếp với Uvicorn cục bộ trên migration 0004 (bật đủ xác thực thiết bị, giới hạn tần suất và bulkhead), cả 19/19 request đều ghi đủ log JSON hợp lệ và không lộ thông tin nhạy cảm; ba endpoint health cùng header `X-Request-Id` hoạt động đúng. Chế độ mô phỏng của [scripts/drill_db_outage.py](../scripts/drill_db_outage.py) cũng vượt qua kiểm tra với 25 mẫu, thời gian phát hiện và hồi phục đều ở mức 0,25 giây.

## 7. Điều kiện đo và cách chạy lại

### Điều kiện đo và mã phiên bản

| Hạng mục | Benchmark PostgreSQL 16 | Benchmark SQLite |
|---|---|---|
| Máy Kaggle CPU | Intel Xeon 2.20 GHz, 4 vCPU, RAM 31,3 GiB, không bật GPU | Intel Xeon 2.20 GHz, 4 vCPU, RAM 31,3 GiB, không bật GPU |
| Hệ điều hành & DB | Linux 6.18.67+, glibc 2.39, Python 3.12.3, PostgreSQL 16.16 | Linux 6.18.67+, glibc 2.39, Python 3.12.3, SQLite 3.45.1 |
| Thư viện chính | numpy 2.2.6, insightface 2.0, onnxruntime 1.23.2, uvicorn 0.53.0, psycopg 3.3.5, sqlalchemy 2.0.54 | numpy 2.2.6, insightface 2.0, onnxruntime 1.23.2, uvicorn 0.53.0 |
| Cấu hình server | Uvicorn 1 worker trên 127.0.0.1; `OMP/OPENBLAS/MKL_NUM_THREADS=1`; 3 cặp luân phiên trên bản sao DB riêng | Như trên; warm-up 5 request, nghỉ 2 giây trước khi đo |
| Mã commit đối chứng | 247db09d vs 4414d431 | 247db09d vs d7c0fec1 |
| Số liệu gốc trong repo | [kaggle-pg16-4414d43/](benchmark/phase2/kaggle-pg16-4414d43/) | [kaggle-sqlite-d7c0fec/](benchmark/phase2/kaggle-sqlite-d7c0fec/) |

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
