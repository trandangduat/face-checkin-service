# Đánh giá và kết quả cải tiến Pha 2

- **Benchmark PostgreSQL 16 (Kaggle CPU · `247db09` vs `4414d43`):** [Face Check-in Phase 2 PG16 Benchmark trên Kaggle](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-pg-benchmark) · [notebook trong repo](benchmark/phase2/face-checkin-phase2-pg-benchmark.ipynb) · [số liệu gốc `kaggle-pg16-4414d43`](benchmark/phase2/kaggle-pg16-4414d43/) · script [scripts/phase2_pg_bench.py](../scripts/phase2_pg_bench.py).
- **Benchmark SQLite (Kaggle CPU · `247db09` vs `d7c0fec`):** [Face Check-in Phase 2 Benchmark trên Kaggle](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-benchmark) · [notebook trong repo](benchmark/phase2/face-checkin-phase2-benchmark.ipynb) · [số liệu gốc `kaggle-sqlite-d7c0fec`](benchmark/phase2/kaggle-sqlite-d7c0fec/) · script [scripts/phase2_bench.py](../scripts/phase2_bench.py).

Sau khi tiếp nhận mã nguồn từ Pha 1, nhóm đo lại trên cấu hình Kaggle CPU 4 vCPU để xác định các nút thắt thực tế, triển khai 6 cải tiến (`V01`–`V06` theo [đề xuất Pha 2](phase-2-improvements.md)) và đo đối chứng trước/sau trên cùng phần cứng và dữ liệu mẫu. Toàn bộ cờ tính năng mới (`INFERENCE_BULKHEAD_ENABLED`, `REQUIRE_DEVICE_KEY`, `RATE_LIMIT_ENABLED`) đều mặc định `false` để tương thích ngược với hành vi Pha 1.

## 1. Cải tiến 1: Giảm tải và kiểm soát quá tải suy luận khuôn mặt (Hiệu năng · V01)

### Hiện trạng và số đo bản gốc

Trên bản gốc Pha 1, khi tăng số luồng gọi `POST /api/v1/checkins` từ 1 lên 8 trên máy Kaggle 4 vCPU, CPU nhanh chóng bão hòa và độ trễ tăng mạnh. Trên PostgreSQL 16, `p95` tăng từ 238,12 ms (1 luồng, 4,67 req/s) lên 713,55 ms (4 luồng, 6,95 req/s) và 1.198,17 ms (8 luồng, 8,02 req/s). Trên SQLite, `p95` tăng từ 162,56 ms (1 luồng) lên 536,22 ms (4 luồng) và 945,82 ms (8 luồng). Khi đo tách riêng bước xử lý ảnh ở mức 1 luồng, riêng phần suy luận mô hình AI mất 159,44 ms (`p95`). Ngoài ra, dưới tải hỗn hợp có nhiều request điểm danh đồng thời, suy luận CPU chiếm hết nhân xử lý làm chậm các request đọc lịch sử chạy cùng tiến trình.

### Giới hạn và cách xử lý

1. **Giới hạn module suy luận InsightFace:** Khi khởi tạo `FaceAnalysis` với gói `buffalo_s`, thư viện mặc định nạp đủ 5 module (`detection`, `recognition`, `landmark_3d_68`, `landmark_2d_106`, `genderage`), trong khi nghiệp vụ điểm danh chỉ cần `detection` và `recognition`. Nhóm giữ nguyên mô hình `buffalo_s`, kích thước đầu vào 640×640 và vector 512 chiều để tương thích hồ sơ cũ, chỉ giới hạn lại 2 module cần thiết ở [app/ml/insightface_embedder.py](../app/ml/insightface_embedder.py#L36-L43):

```python
runtime = FaceAnalysis(
    name=model_name,
    root=model_root,
    allowed_modules=["detection", "recognition"],
    providers=list(providers),
)
```

Độ tương đương vector đặc trưng giữa cấu hình 2 module (`detection`, `recognition`) và 5 module mặc định trên mô hình thật `buffalo_s` (512 chiều) đã được kiểm chứng trên Kaggle CPU ([notebook đối chiếu V01](https://www.kaggle.com/code/duttrnng/face-check-in-v01-parity-check), [v01-parity-result.json](benchmark/phase2/kaggle-sqlite-d7c0fec/v01-parity-result.json)): đạt **2/2 test** tại [tests/unit/test_v01_embedding_parity.py](../tests/unit/test_v01_embedding_parity.py) với `RUN_REAL_MODEL_TESTS=1`, cho `cosine_similarity = 1,0`, `l2_diff = 0,0`, `max_abs_diff = 0,0` (trùng khớp từng bit).

2. **Giới hạn suy luận đồng thời (Inference Bulkhead):** Nhóm bổ sung lớp bọc `BoundedFaceEmbedder` tại [app/ml/bulkhead.py](../app/ml/bulkhead.py) dùng `threading.BoundedSemaphore` (`INFERENCE_MAX_CONCURRENT`, mặc định `2`) kèm thời gian chờ tối đa (`INFERENCE_WAIT_MS`, mặc định `1000` ms) khi bật `INFERENCE_BULKHEAD_ENABLED=true`. Khi vượt ngưỡng, hệ thống trả `503 InferenceOverloaded` kèm header `Retry-After` và ghi `bulkhead_rejected: true` vào log truy cập. Hành vi giới hạn đồng thời, trả `503` + `Retry-After` và giải phóng slot khi phát sinh lỗi đã đạt **6/6 test** tại [tests/unit/test_bulkhead.py](../tests/unit/test_bulkhead.py) và **5/5 test tích hợp API** tại [tests/api/test_phase2_round2.py](../tests/api/test_phase2_round2.py).

### Kết quả đo sau cải tiến

**Đối chứng `POST /api/v1/checkins` (`single`) trên PostgreSQL 16 (trung vị qua 3 cặp luân phiên, `0` lỗi HTTP):**

| Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | `p99` trước → sau (ms) | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 238,12 | 71,10 | −70,14% | 306,99 → 87,67 | 4,67 → 15,47 (+231,04%) | 606.328 → 309.992 (−48,87%) |
| 2 | 351,36 | 105,70 | −69,92% | 389,92 → 130,96 | 6,65 → 20,81 (+212,87%) | 896.048 → 438.328 (−51,08%) |
| 4 | 713,55 | 239,40 | −66,45% | 898,51 → 307,24 | 6,95 → 21,91 (+214,99%) | 932.780 → 546.100 (−41,45%) |
| 8 | 1.198,17 | 467,49 | −60,98% | 1.293,11 → 540,28 | 8,02 → 22,47 (+180,19%) | 1.172.028 → 708.672 (−39,53%) |

Khoảng `min–max` của `p95` tại mức 4 luồng trên PostgreSQL 16 không chồng lấn: bản gốc `[699,39–725,30 ms]` so với bản Pha 2 `[238,99–263,54 ms]`.

**Đối chứng `POST /api/v1/checkins` (`single`) trên SQLite (trung vị qua 3 cặp luân phiên, [ab-comparison.csv](benchmark/phase2/kaggle-sqlite-d7c0fec/ab-comparison.csv)):**

| Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | `p99` trước → sau (ms) | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 162,56 | 64,06 | −60,59% | 185,22 → 79,77 | 6,70 → 16,77 (+150,38%) | 578.332 → 298.480 (−48,39%) |
| 2 | 255,29 | 92,24 | −63,87% | 281,91 → 110,10 | 8,82 → 24,46 (+177,52%) | 825.096 → 394.756 (−52,16%) |
| 4 | 536,22 | 193,55 | −63,90% | 619,89 → 254,32 | 9,70 → 27,18 (+180,31%) | 994.164 → 601.532 (−39,49%) |
| 8 | 945,82 | 483,68 | −48,86% | 1.130,58 → 935,78 | 10,41 → 27,98 (+168,79%) | 1.197.476 → 709.896 (−40,72%) |

Khoảng `min–max` của `p95` tại mức 4 luồng trên SQLite không chồng lấn: bản gốc `[531,46–556,23 ms]` so với bản Pha 2 `[190,25–213,28 ms]`. Khi đo tách riêng bước xử lý mô hình AI ở mức 1 luồng: thời gian trích xuất vector giảm 70,64% (`159,44 → 46,81 ms`), còn thời gian nạp mô hình lần đầu khi khởi động tăng nhẹ 6,90% (`920,19 → 983,66 ms`) và chỉ chạy một lần lúc bật server.

**Kiểm chứng Inference Bulkhead dưới tải hỗn hợp trên PostgreSQL 16 (8 luồng `POST` + 4 luồng `GET` trong 20 giây, `max_concurrent=2, wait_ms=1000`, [bulkhead-summary.json](benchmark/phase2/kaggle-pg16-4414d43/bulkhead-summary.json)):**

| Chế độ | `GET` `p95` (ms) | `GET` `p99` (ms) | `GET` Throughput (req/s) | `POST` 201-only `p95` (ms) | `POST` 201-only `p99` (ms) | `POST` 201 Goodput (req/s) | Tỷ lệ `HTTP 503` |
|---|---:|---:|---:|---:|---:|---:|---:|
| `bulkhead_off` | 294,99 | 350,00 | 21,50 (434 req) | 607,15 | 692,70 | 17,64 (356 req) | 0,00% |
| `bulkhead_on` | **118,29** (−59,90%) | **163,92** (−53,16%) | **50,87** (+136,57%, 1.034 req) | 736,24 | 830,02 | 12,84 (261 req) | 0,00% |

Số liệu `POST` trên chỉ tính trên các phản hồi HTTP `201` thành công. Khi bật bulkhead, giới hạn 2 lượt suy luận đồng thời giúp `GET /api/v1/checkins` giảm `p95` 59,90% và tăng throughput +136,57%, đổi lại `POST` xếp hàng chờ slot nên `p95` tăng từ `607,15` lên `736,24 ms` và goodput ghi giảm từ `17,64` xuống `12,84 req/s`; toàn bộ 261 lượt `POST` đều hoàn tất trong cửa sổ chờ `1.000 ms` nên `0%` bị trả `503`.

## 2. Cải tiến 2: Tối ưu truy vấn và so khớp hồ sơ khuôn mặt (Khả năng mở rộng · V02)

### Hiện trạng và số đo bản gốc

Ở bản gốc, mỗi lượt điểm danh tải toàn bộ hồ sơ khuôn mặt từ database lên tầng ứng dụng, giải mã hết dữ liệu vector nhị phân, chuẩn hóa lại từng vector rồi mới ghép ma trận so khớp. Trên tập 1.000 hồ sơ, riêng bước đọc và so khớp đã tốn 77,85 ms (`p95`, tập hỗn hợp) và 84,39 ms (`p95`, tập cùng mô hình), đẩy điểm danh 4 luồng lên 1.098,42 ms trên PostgreSQL 16 (4,84 req/s) và 796,38 ms trên SQLite (6,59 req/s).

### Giới hạn và cách xử lý

Nhóm triển khai đồng bộ 3 lớp tối ưu:

1. **Lọc hồ sơ tương thích ngay tại database:** Đẩy điều kiện lọc theo `model_name` và `embedding_dim` xuống SQL tại [app/repositories/face_profile_repository.py](../app/repositories/face_profile_repository.py#L61-L73).
2. **Cache ma trận vector trong RAM:** Lưu sẵn ma trận vector đã chuẩn hóa trong bộ nhớ ([app/domain/entities.py](../app/domain/entities.py#L38-L43), [app/services/check_in_service.py](../app/services/check_in_service.py#L45-L64)). Mỗi lượt điểm danh kiểm tra dấu vân tay tập hồ sơ (số lượng, `max(id)`, `sum(id)`, `max(created_at)`) rồi tính thẳng điểm tương đồng nếu trùng, và tự hủy cache khi thêm/xóa hồ sơ hoặc xóa tài khoản ([user_repository.py](../app/repositories/user_repository.py#L43)).
3. **Composite Index trên bảng hồ sơ:** Bổ sung chỉ mục tổng hợp `(model_name, embedding_dim, id, created_at)` tại [app/models/face_profile.py](../app/models/face_profile.py#L19-L22) và migration [0003_add_face_profile_candidate_index.py](../alembic/versions/0003_add_face_profile_candidate_index.py).

Cơ chế tự hủy cache (kể cả khi SQLite tái sử dụng khóa chính sau khi xóa), việc dùng covering index và độ khớp tuyệt đối với bản không cache đã đạt **5/5 test** tại [tests/api/test_gallery_cache.py](../tests/api/test_gallery_cache.py).

### Kết quả đo sau cải tiến

**Điểm danh toàn luồng với 1.000 hồ sơ trên PostgreSQL 16 (`POST /api/v1/checkins`, [ab-pg-comparison.csv](benchmark/phase2/kaggle-pg16-4414d43/ab-pg-comparison.csv)):**

| Kịch bản (1.000 hồ sơ · PG16) | Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | `p99` trước → sau (ms) | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Tập hỗn hợp (`mixed`) | 1 | 280,01 | 68,03 | −75,70% | 293,14 → 74,37 | 4,36 → 15,58 (+256,99%) | 602.668 → 305.772 (−49,26%) |
| Tập hỗn hợp (`mixed`) | 4 | 946,76 | 256,91 | −72,86% | 985,96 → 310,46 | 5,17 → 21,33 (+312,63%) | 1.009.888 → 533.316 (−47,19%) |
| Tập cùng mô hình (`pure`) | 1 | 319,57 | 69,34 | −78,30% | 344,60 → 72,33 | 4,21 → 15,51 (+268,75%) | 596.528 → 305.396 (−48,80%) |
| Tập cùng mô hình (`pure`) | 4 | 1.098,42 | 240,22 | −78,13% | 1.189,61 → 257,75 | 4,84 → 22,01 (+354,70%) | 980.096 → 537.244 (−45,18%) |

Khoảng `p95` tại `pure c=4` trên PostgreSQL 16 không chồng lấn (`[1.042,54–1.155,08 ms]` xuống `[232,58–246,50 ms]`), đạt mức tương đương với khi chỉ có 1 hồ sơ (`239,40 ms`).

**Đo tách bước đọc & so khớp và đối chứng 1.000 hồ sơ trên SQLite ([ab-comparison.csv](benchmark/phase2/kaggle-sqlite-d7c0fec/ab-comparison.csv)):**

| Kịch bản kiểm tra (SQLite) | Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | Throughput / tốc độ trước → sau |
|---|---:|---:|---:|---:|---:|
| Đọc & so khớp 1.000 hồ sơ hỗn hợp (in-process, lượt/giây) | 1 | 77,85 | 1,04 | −98,67% | 34,03 → 1.082,54 (+3.080,84%) |
| Đọc & so khớp 1.000 hồ sơ cùng mô hình (in-process, lượt/giây) | 1 | 84,39 | 1,26 | −98,51% | 27,34 → 873,37 (+3.094,44%) |
| Điểm danh toàn luồng · 1.000 hồ sơ hỗn hợp (HTTP, req/s) | 4 | 750,35 | 195,09 | −74,00% | 7,28 → 27,30 (+275,08%) |
| Điểm danh toàn luồng · 1.000 hồ sơ cùng mô hình (HTTP, req/s) | 4 | 796,38 | 219,05 | −72,49% | 6,59 → 26,71 (+305,07%) |

**Kiểm chứng `EXPLAIN (ANALYZE, BUFFERS)` truy vấn dấu vân tay trên PostgreSQL 16 (1.000 hồ sơ sau `VACUUM ANALYZE`, [explain-summary.json](benchmark/phase2/kaggle-pg16-4414d43/explain-summary.json)):**

| Fixture | Phiên bản | Kiểu quét | Shared Hit / Read | Execution Time (ms) | Số dòng khớp |
|---|---|---|---:|---:|---:|
| `pure` | `base_0002` | `Seq Scan` | 11 / 0 | 0,356 | 1.000 |
| `pure` | `phase2_head` | `Seq Scan` | 11 / 0 | 0,248 | 1.000 |
| `mixed` | `base_0002` | `Seq Scan` | 11 / 0 | 0,198 | 500 |
| `mixed` | `phase2_head` | `Seq Scan` | 11 / 0 | 0,215 | 500 |

Trên PostgreSQL 16, cột `embedding` nhị phân được lưu ngoài dòng bằng cơ chế TOAST nên bảng chính 1.000 dòng chỉ chiếm 11 trang bộ nhớ (`88 KiB`). Với độ chọn lọc 50–100%, bộ tối ưu hóa truy vấn PG16 chọn `Seq Scan` (`0,215–0,248 ms`) vì rẻ hơn duyệt B-tree, trong khi chỉ mục `ix_face_profiles_model_dim_id` vẫn sẵn sàng khi số lượng hồ sơ tăng lớn hơn hoặc truy vấn có độ chọn lọc cao hơn.

## 3. Cải tiến 3: Chống ghi dở dữ liệu khi phát sinh lỗi (Toàn vẹn dữ liệu · V03)

### Hiện trạng và kết quả kiểm chứng bản gốc

Theo đặc tả nghiệp vụ, khi điểm danh thất bại do ảnh không có khuôn mặt hoặc không khớp với ai, hệ thống vẫn phải lưu một bản ghi lịch sử thất bại. Cơ chế quản lý phiên ở bản gốc luôn commit giao dịch database mỗi khi gặp bất kỳ lỗi nghiệp vụ (`DomainError`) nào. Điều này tạo kẽ hở: nếu một lỗi nghiệp vụ khác không được phép lưu lịch sử phát sinh sau bước ghi tạm, bản ghi dở dang đó vẫn bị commit thay vì rollback. Khi kiểm chứng bằng 50 lượt độc lập (5 kịch bản, mỗi kịch bản 10 lượt) trên bản gốc, 10/10 lượt giả lập lỗi nghiệp vụ sau ghi tạm đều để sót bản ghi dở ([log bản gốc](benchmark/phase2/kaggle-sqlite-d7c0fec/r1-base.log)).

### Giới hạn và cách xử lý

Nhóm thu hẹp quy tắc commit trong [app/api/deps.py](../app/api/deps.py): chỉ commit khi yêu cầu thành công hoặc khi lỗi đúng là `NoFaceDetected` / `UnmatchedFace` đã tạo sẵn `record_id` hợp lệ; mọi `DomainError` khác và lỗi hệ thống đều rollback sạch. Quy tắc này đã đạt **11/11 test** tại [tests/api/test_phase2_audit.py](../tests/api/test_phase2_audit.py) và kiểm thử hồi quy trong [tests/api/test_phase2_round2.py](../tests/api/test_phase2_round2.py).

### Kết quả kiểm chứng sau cải tiến

| Kịch bản kiểm tra (10 lượt mỗi ca) | Bản gốc | Sau cải tiến |
|---|---|---|
| Ảnh không có khuôn mặt (HTTP 422) | 10/10 giữ đủ 1 bản ghi lịch sử | 10/10 giữ đủ 1 bản ghi lịch sử |
| Ảnh không khớp hồ sơ nào (HTTP 404) | 10/10 giữ đủ 1 bản ghi lịch sử | 10/10 giữ đủ 1 bản ghi lịch sử |
| Ảnh rỗng hoặc hỏng (HTTP 400) | 0/10 ghi dở | 0/10 ghi dở |
| Lỗi hệ thống sau khi ghi tạm (HTTP 500) | 0/10 ghi dở | 0/10 ghi dở |
| Lỗi nghiệp vụ giả lập sau khi ghi tạm bản ghi `unmatched` | 10/10 để sót bản ghi dở | 0/10 ghi dở (rollback sạch) |

Toàn bộ 50/50 lượt trên bản sau cải tiến đều đạt chuẩn toàn vẹn dữ liệu và giữ đủ 20 bản ghi lịch sử thất bại bắt buộc ([log sau cải tiến](benchmark/phase2/kaggle-sqlite-d7c0fec/r1-phase2.log)).

## 4. Cải tiến 4: Xác thực thiết bị và giới hạn tần suất điểm danh (Bảo mật · V04)

### Hiện trạng

Ở bản gốc, `POST /api/v1/checkins` mở công khai không có cơ chế xác thực thiết bị điểm danh hay giới hạn tần suất gọi, dễ bị gửi request lặp dồn dập làm cạn CPU suy luận.

### Cách xử lý

- **Quản lý khóa thiết bị điểm danh:** Thêm bảng `devices` qua migration [0004_add_devices_table.py](../alembic/versions/0004_add_devices_table.py) và bộ API quản trị `/api/v1/devices` ([app/api/v1/devices.py](../app/api/v1/devices.py)): Admin tạo thiết bị (trả khóa gốc `api_key` một lần duy nhất, chỉ lưu băm SHA-256 trong DB và đối chiếu bằng `hmac.compare_digest`), liệt kê thiết bị và thu hồi tức thời (`POST /api/v1/devices/{device_id}/revoke`). Khi bật `REQUIRE_DEVICE_KEY=true`, `POST /api/v1/checkins` yêu cầu header `X-Device-Key` hợp lệ; thiếu/rỗng khóa bị từ chối `401 DeviceUnauthorized` ngay trước khi mở phiên DB.
- **Giới hạn tần suất (Rate Limit):** Bổ sung `TokenBucketRateLimiter` trong RAM ([app/api/rate_limit.py](../app/api/rate_limit.py), LRU giới hạn `10.000` khóa) khi bật `RATE_LIMIT_ENABLED=true`. Kiểm tra hạn mức theo `device:{id}` hoặc `ip:{host}` chạy **trước bước giải mã ảnh và suy luận AI**, trả `429 RateLimitExceeded` kèm header `Retry-After`.

Toàn bộ vòng đời thiết bị, giới hạn tần suất và migration `0004` đã đạt: **6/6 test** tại [tests/unit/test_device_service.py](../tests/unit/test_device_service.py), **7/7 test** tại [tests/unit/test_rate_limiter.py](../tests/unit/test_rate_limiter.py), **3/3 test** tại [tests/integration/test_device_repository.py](../tests/integration/test_device_repository.py) và bài kiểm thử tích hợp API tại [tests/api/test_phase2_round2.py](../tests/api/test_phase2_round2.py).

### Kết quả đo trên PostgreSQL 16 (`REQUIRE_DEVICE_KEY=true, RATE_LIMIT=10/60s`)

Số liệu đo 6 tác nhân chạy đồng thời từ [security-summary.json](benchmark/phase2/kaggle-pg16-4414d43/security-summary.json) (`all_passed: true`, 6/6 kịch bản đạt):

| Tác nhân đồng thời | Tổng request | Mã HTTP thực tế | Tỷ lệ `401` | Tỷ lệ `429` | `p95` (ms) | Kết quả |
|---|---:|---|---:|---:|---:|---|
| `valid_device` (thiết bị hợp lệ) | 10 | `201: 10` | 0,00% | 0,00% | 734,33 | Đạt (`0%` chặn nhầm) |
| `revoked_device` (đã thu hồi) | 20 | `401: 20` | 100,00% | 0,00% | 11,50 | Đạt (chặn tức thời) |
| `missing_key` (thiếu `X-Device-Key`) | 10 | `401: 10` | 100,00% | 0,00% | 6,81 | Đạt (từ chối trước DB) |
| `bad_key` (khóa sai) | 10 | `401: 10` | 100,00% | 0,00% | 15,05 | Đạt |
| `spam_device` (gửi dồn dập) | 300 | `201: 10, 429: 290` | 0,00% | 96,67% | 191,29 | Đạt (`>95%` bị chặn) |
| `legit_reader` (`GET /checkins`) | 100 | `200: 100` | 0,00% | 0,00% | 274,24 | Đạt (`100%` thông suốt) |

## 5. Cải tiến 5: Tách luồng đọc/ghi và giải phóng kết nối database (Sẵn sàng & tài nguyên · V05)

### Hiện trạng

Ở bản gốc, các route đọc/xóa lịch sử (`GET`/`DELETE /api/v1/checkins`) dùng chung dependency `CheckInService` vốn kéo theo `FaceEmbedder`, làm tiến trình nạp mô hình AI và ngốn thêm hàng trăm MiB RAM ngay cả khi chỉ tra cứu lịch sử. Ngoài ra, `POST /api/v1/checkins` giữ một DB session mở xuyên suốt thời gian chạy suy luận CPU.

### Cách xử lý

- Tạo [app/services/check_in_read_service.py](../app/services/check_in_read_service.py) không phụ thuộc `FaceEmbedder` cho toàn bộ thao tác `GET`/`DELETE /api/v1/checkins`.
- Tách `POST /api/v1/checkins` ([app/api/v1/check_ins.py](../app/api/v1/check_ins.py)) thành hai pha: bước trích xuất vector (`embed_image`) chạy khi **không giữ DB session**, sau đó mới mở phiên ngắn (`open_check_in_session`) để so khớp, ghi lịch sử và đọc `full_name` trong cùng giao dịch (`match_and_record` + `get_user_full_name`), vẫn bảo toàn quy tắc rollback của `V03`.
- Cấu hình hóa tham số connection pool SQLAlchemy cho PostgreSQL (`DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT_SECONDS`) tại [app/api/deps.py](../app/api/deps.py).

### Kết quả đo trên PostgreSQL 16

**Tra cứu lịch sử `GET /api/v1/checkins` (`history`, 1.000 request mỗi mức, [ab-pg-comparison.csv](benchmark/phase2/kaggle-pg16-4414d43/ab-pg-comparison.csv)):**

| Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) | Thay đổi RAM Peak |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 11,42 | 11,46 | +0,35% | 101,83 → 102,24 | 549.976 → 206.928 | −62,38% |
| 2 | 18,48 | 18,80 | +1,78% | 126,71 → 127,22 | 782.764 → 202.332 | −74,15% |
| 4 | 44,11 | 41,44 | −6,05% | 114,72 → 120,43 | 1.125.492 → 208.348 | −81,49% |
| 8 | 117,49 | 114,60 | −2,46% | 105,68 → 107,01 | 1.298.300 → 212.428 | −83,64% |

(Trên SQLite, `GET /api/v1/checkins` cũng giữ nguyên độ trễ — `c=4`: `38,99 → 39,12 ms` — và giảm RAM Peak từ `64,51%` đến `85,64%`, xuống `188.236 KiB` ở `c=4` và `189.672 KiB` ở `c=8`.)

**Đo Cold `GET` và tải hỗn hợp với Pool nhỏ (`DB_POOL_SIZE=2, DB_MAX_OVERFLOW=0`, 6 `POST` + 4 `GET`, [small-pool-summary.json](benchmark/phase2/kaggle-pg16-4414d43/small-pool-summary.json)):**

| Hạng mục (`V05`, PostgreSQL 16) | Bản gốc (`247db09`) | Bản Pha 2 (`4414d43`) | Thay đổi |
|---|---:|---:|---|
| `GET /api/v1/checkins` lạnh đầu tiên (`cold_get_ms`) | 935,80 ms | **16,45 ms** | **Giảm 98,24%** |
| Số lần gọi `get_embedder()` khi chỉ gọi `GET` | 1 lần | **0 lần** (`embedder_loaded=false`) | Không nạp mô hình AI |
| RAM trước → sau `GET` đầu tiên (`VmRSS`) | 183.100 → 541.048 KiB | 187.072 → **206.288 KiB** | Tiết kiệm ~327 MiB RAM |
| Tải hỗn hợp pool=2: `POST` 201 `p95` / Goodput | 1.152,78 ms / 6,48 req/s | **423,34 ms / 18,87 req/s** | Giảm 63,28% / **Gấp 2,91×** |
| Tải hỗn hợp pool=2: `GET` `p95` / Lỗi pool timeout | 198,76 ms / 0 lỗi | 208,83 ms / 0 lỗi | Ổn định, 0 timeout |
| Tải hỗn hợp pool=2: RAM Peak (`VmRSS`) | 794.916 KiB | **618.536 KiB** | Giảm 22,19% |

## 6. Cải tiến 6: Quan sát vận hành và kiểm tra sức khỏe dịch vụ (Vận hành · V06)

### Hiện trạng

Ở bản gốc, ứng dụng chỉ có `GET /health` trả `{"status": "ok"}`, chưa tách liveness/readiness để kiểm tra kết nối DB, chưa có mã truy vết request và chưa ghi thời gian tách theo từng công đoạn xử lý.

### Cách xử lý

- **Middleware quan sát thuần ASGI ([app/api/observability.py](../app/api/observability.py)):** `ObservabilityMiddleware` đọc hoặc tự sinh `X-Request-Id` đã làm sạch (tối đa 128 ký tự ASCII in được), gắn vào mọi HTTP response header và ghi đúng 1 dòng JSON cấu trúc tới logger `app.access` (tự cấu hình `StreamHandler` mức `INFO` khi chạy Uvicorn mặc định) gồm `request_id`, `method`, `path`, `status`, `total_ms` và các chỉ số công đoạn (`embed_ms`, `match_ms`, `db_ms`, `cache_hit`, `device_id`, `bulkhead_rejected`). Log không ghi request body, `Authorization`, `X-Device-Key`, ảnh hay vector embedding.
- **Tách probe sức khỏe ([app/api/health.py](../app/api/health.py)):** Giữ `GET /health` (`200 {"status": "ok"}`) tương thích ngược; bổ sung `GET /health/live` (luôn trả `200 {"status": "alive"}`, không chạm DB/model) và `GET /health/ready` (chạy `SELECT 1` với timeout `READY_CHECK_TIMEOUT_SECONDS`, trả `200 ready` hoặc `503 not_ready` kèm `checks.database` và `checks.embedder_loaded`, không rò rỉ chuỗi kết nối hay stack trace).
- **Kịch bản diễn tập ngắt DB ([scripts/drill_db_outage.py](../scripts/drill_db_outage.py)):** Công cụ CLI tự động đo thời gian phát hiện sự cố (`detection_seconds`) và hồi phục (`recovery_seconds`) khi dừng/khởi động lại container `postgres`, kiểm tra `/health/live` giữ `200` và số lần restart container `app` không đổi; xuất `timeline.csv` và `summary.json`, hỗ trợ `--dry-run`.

### Kết quả kiểm chứng

- Bộ test [tests/api/test_observability.py](../tests/api/test_observability.py) đạt **14/14 test** (sinh/giữ/làm sạch `X-Request-Id`, định dạng JSON log & ẩn bí mật, phát log dưới cấu hình Uvicorn mặc định, không rò rỉ DSN khi `OperationalError`, timeout `/health/ready`, các chuyển trạng thái của `scripts/drill_db_outage.py` và `--dry-run`).
- Chạy kiểm thử trực tiếp với Uvicorn cục bộ (`python -m uvicorn app.main:app --port 18082`, migration `0004`, bật `REQUIRE_DEVICE_KEY=true`, `RATE_LIMIT_ENABLED=true`, `INFERENCE_BULKHEAD_ENABLED=true`): `19/19` request xuất đủ 19 dòng JSON cấu trúc hợp lệ (có `request_id`, `db_ms`, `device_id`, `status`, `total_ms`), `0` bí mật bị rò rỉ; `/health`, `/health/live`, `/health/ready` và `X-Request-Id` hoạt động đúng; `scripts/drill_db_outage.py --dry-run` đạt (`passed: true`, `25` mẫu, `detection_seconds: 0,25`, `recovery_seconds: 0,25`).

## 7. Điều kiện đo và cách chạy lại

### Điều kiện đo và mã phiên bản

| Hạng mục | Benchmark PostgreSQL 16 | Benchmark SQLite |
|---|---|---|
| Máy Kaggle CPU | Intel Xeon 2.20 GHz, 4 vCPU, RAM 31,3 GiB, không bật GPU | Intel Xeon 2.20 GHz, 4 vCPU, RAM 31,3 GiB, không bật GPU |
| Hệ điều hành & DB | Linux 6.18.67+, glibc 2.39, Python 3.12.3, PostgreSQL 16.16 | Linux 6.18.67+, glibc 2.39, Python 3.12.3, SQLite 3.45.1 |
| Thư viện chính | `numpy` 2.2.6, `insightface` 2.0, `onnxruntime` 1.23.2, `uvicorn` 0.53.0, `psycopg` 3.3.5, `sqlalchemy` 2.0.54 | `numpy` 2.2.6, `insightface` 2.0, `onnxruntime` 1.23.2, `uvicorn` 0.53.0 |
| Cấu hình server | Uvicorn 1 worker trên `127.0.0.1`; `OMP/OPENBLAS/MKL_NUM_THREADS=1`; 3 cặp luân phiên trên bản sao DB riêng | Như trên; warm-up 5 request, nghỉ 2 giây trước khi đo |
| Mã commit đối chứng | `247db09d` vs `4414d431` | `247db09d` vs `d7c0fec1` |
| Số liệu gốc trong repo | [kaggle-pg16-4414d43/](benchmark/phase2/kaggle-pg16-4414d43/) | [kaggle-sqlite-d7c0fec/](benchmark/phase2/kaggle-sqlite-d7c0fec/) |

Trong các bảng số liệu, phần trăm giảm độ trễ tính theo `100 × (Trước − Sau) / Trước`, phần trăm tăng Throughput tính theo `100 × (Sau − Trước) / Trước`, và phân vị `p95`, `p99` tính theo phương pháp nearest-rank.

### Cách chạy lại và kiểm tra cổng chất lượng

- **Tái lập benchmark PostgreSQL 16 trên Kaggle CPU:** mở [Face Check-in Phase 2 PG16 Benchmark](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-pg-benchmark) (hoặc nạp [face-checkin-phase2-pg-benchmark.ipynb](benchmark/phase2/face-checkin-phase2-pg-benchmark.ipynb)) với 4 vCPU, Accelerator tắt, Internet bật.
- **Tái lập benchmark SQLite trên Kaggle CPU:** mở [Face Check-in Phase 2 Benchmark](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-benchmark) (hoặc nạp [face-checkin-phase2-benchmark.ipynb](benchmark/phase2/face-checkin-phase2-benchmark.ipynb)) với Accelerator tắt, Internet bật.
- **Chạy diễn tập ngắt PostgreSQL với Docker Compose:**

```bash
uv run python scripts/drill_db_outage.py --base-url http://127.0.0.1:8000 --outage-seconds 5 --output artifacts/db_outage_drill
# Kiểm tra nhanh chế độ mô phỏng không cần Docker:
uv run python scripts/drill_db_outage.py --dry-run --output artifacts/db_outage_dry_run
```

- **Kiểm tra toàn bộ cổng chất lượng mã nguồn trên máy cá nhân (`ruff`, `lint-imports`, `pytest`):**

```bash
uv sync --python 3.12 --frozen --extra dev
export JWT_SECRET="$(uv run python -c 'import secrets; print(secrets.token_hex(32))')"
uv run ruff check . && uv run ruff format --check . && uv run lint-imports
uv run pytest -q -m "not real_model"
PHASE2_R1=1 uv run python -m unittest tests.unit.test_phase2_bench.TransactionTests -v
```
