# Face Check-in Service - Hệ thống điểm danh bằng khuôn mặt

## 1. Đặc tả bài toán và mục tiêu

**Bài toán:** một đơn vị cần điểm danh ghi nhận sự có mặt của người đã đăng ký thông qua ảnh từ thiết bị điểm danh. Khi một người điểm danh, thiết bị gửi ảnh về hệ thống, hệ thống cần xác định danh tính, lưu thời điểm và kết quả tra cứu.

**Đầu vào:** thông tin tài khoản người dùng và ảnh chứa khuôn mặt.

**Đầu ra:** hồ sơ đã đăng ký, kết quả điểm danh gồm danh tính nếu khớp, thời điểm điểm danh, điểm tương đồng, ngưỡng và trạng thái, lịch sử được giới hạn theo quyền truy cập.

| Tác nhân | Chức năng và giới hạn quyền |
|---|---|
| Quản trị viên (`admin`) | Tạo/xóa tài khoản, xem toàn bộ user, hồ sơ mặt, lịch sử, xóa hồ sơ và bản ghi điểm danh |
| Người dùng (`user`) | Đăng nhập, đăng ký/xóa hồ sơ mặt của mình, xem thông tin và lịch sử cá nhân |
| Thiết bị điểm danh | Gửi ảnh đến API công khai, không gửi trước ID người cần nhận diện |

**Mục tiêu Phase 1:** xây dựng luồng nghiệp vụ hoàn chỉnh với kiến trúc phân tầng, đăng nhập/phân quyền, API có đặc tả, triển khai bằng Docker và baseline tải trên Kaggle CPU, phù hợp với các tiêu chí và yêu cầu đặt ra.

**Cơ sở cho Phase 2:** nhóm tiếp nhận chọn vấn đề ở mục 5, đề xuất cải tiến có lý do và kiểm chứng bằng benchmark.

## 2. Đặc tả nghiệp vụ và dữ liệu

**Luồng tạo tài khoản và đăng nhập:** Quản trị viên tạo tài khoản cho người dùng, hệ thống kiểm tra email và hash mật khẩu trước khi lưu. Người dùng đăng nhập để nhận JWT, sau đó gửi token kèm các yêu cầu cần xác thực. Hệ thống kiểm tra token và quyền truy cập trước khi xử lý.

**Luồng đăng ký khuôn mặt:** Người dùng đã đăng nhập gửi ảnh chứa khuôn mặt. Hệ thống kiểm tra ảnh, sinh và chuẩn hóa embedding vector rồi lưu thành hồ sơ thuộc tài khoản để đối chiếu khi điểm danh. Ảnh không hợp lệ, không có mặt hoặc có nhiều mặt sẽ bị từ chối.

**Luồng điểm danh và tra cứu:** Thiết bị gửi ảnh một khuôn mặt, hệ thống sinh embedding và tìm hồ sơ có điểm tương đồng cao nhất. Nếu đạt ngưỡng hệ thống lưu người khớp và kết quả điểm danh, nếu không khớp hoặc không có mặt, hệ thống vẫn lưu lịch sử thất bại. Người dùng xem lịch sử của mình, quản trị viên xem toàn bộ lịch sử.

| Tình huống | HTTP / trạng thái | Quy tắc lưu |
|---|---|---|
| Nhận diện đạt ngưỡng | `201` / `success` | Lưu user/profile khớp, thời điểm, điểm và ngưỡng |
| Không có hồ sơ phù hợp hoặc dưới ngưỡng | `404` / `unmatched` | Vẫn lưu lịch sử, lỗi trả `record_id` và `best_score` nếu có |
| Ảnh giải mã được nhưng không có mặt | `422` / `no_face` | Vẫn lưu lịch sử, lỗi trả `record_id` |
| Ảnh rỗng/hỏng, sai MIME hoặc quá dung lượng | `400` | Không tạo lịch sử |
| Nhiều mặt hoặc lỗi sinh embedding | `422` | Không tạo lịch sử |

Hệ thống gồm ba thực thể và không lưu ảnh gốc, chi tiết thiết kế trong [ERD](docs/erd.md).

| Thực thể | Dữ liệu chính và quan hệ |
|---|---|
| `User` | ID, email duy nhất, password hash, họ tên, vai trò, ngày tạo, một user có nhiều hồ sơ/lượt điểm danh |
| `FaceProfile` | ID, user sở hữu, embedding nhị phân `float32`, số chiều, tên model, ngày tạo |
| `CheckInRecord` | ID, thời gian UTC, trạng thái, điểm, ngưỡng tại lúc xử lý, user/profile khớp có thể null |

## 3. Kiến trúc và tổ chức mã nguồn

### Kiến trúc tổng quát

Hệ thống sử dụng kiến trúc phân tầng, tách phần tiếp nhận yêu cầu, xử lý nghiệp vụ, truy cập dữ liệu và nhận diện khuôn mặt.

```mermaid
%%{init: {"flowchart": {"htmlLabels": false}}}%%
flowchart TB
    Client["Thiết bị<br/>User / Admin"] --> Auth["Middleware<br/>Xác thực JWT"]
    Auth --> API["API<br/>HTTP / Upload<br/>Schema"]
    API --> Service["Service<br/>Nghiệp vụ<br/>Phân quyền"]
    Service -.-> Domain["Domain<br/>Entity và<br/>hợp đồng"]
    Service --> Repo["Repository<br/>SQLAlchemy"]
    Service --> ML["InsightFace<br/>CPU"]
    Repo --> DB[(PostgreSQL)]
    Repo -.-> Domain
    ML -.-> Domain
```

| Thành phần | Trách nhiệm |
|---|---|
| API | Nhận yêu cầu, kiểm tra đầu vào và chuyển lỗi nghiệp vụ thành phản hồi HTTP |
| Service | Điều phối nghiệp vụ, kiểm tra quyền sở hữu và so khớp khuôn mặt |
| Domain | Định nghĩa dữ liệu, lỗi nghiệp vụ và hợp đồng truy cập dữ liệu, nhận diện |
| Repository | Truy cập database bằng SQLAlchemy, chuyển đổi dữ liệu ORM và domain |
| ML adapter | Phát hiện mặt và sinh embedding bằng InsightFace |

[Kiến trúc chi tiết](docs/architecture.md) trình bày các luồng xử lý và quyết định thiết kế.

### Tổ chức mã nguồn

```text
app/
├── main.py         # Khởi tạo FastAPI, middleware, router, handler lỗi
├── api/            # Route v1, JWT middleware, dependency, đọc upload
├── schemas/        # DTO: kiểm tra request và định dạng response
├── services/       # Use case user, face profile, check-in, phân quyền
├── domain/         # Entity, lỗi, hợp đồng Repository/FaceEmbedder
├── repositories/   # SQLAlchemy adapter và mapper ORM ↔ domain
├── models/         # ORM: User, FaceProfile, CheckInRecord
├── ml/             # InsightFace adapter sinh embedding
└── core/           # Cấu hình môi trường, password hash và JWT
alembic/            # Migration schema
scripts/            # Seed, benchmark, xuất OpenAPI
tests/              # Unit, API và integration test
docs/               # API JSON, ERD, kiến trúc, baseline, vận hành
.github/workflows/  # CI: quality gate, test và Docker/Compose
```


## 4. Đặc tả API

**Tệp đặc tả:** [docs/openapi.json](docs/openapi.json) theo chuẩn OpenAPI 3.1, gồm schema request/response và OAuth2. Bảng dưới mô tả các API chính, quy tắc, mã lỗi và kịch bản kiểm thử xem tại [API spec](docs/api-spec.md).

| Method / path | Mục đích và dữ liệu vào | Quyền |
|---|---|---|
| `GET /health`, `/health/live`, `/health/ready` | Kiểm tra tương thích, liveness (không chạm DB/ML) và readiness (`SELECT 1`) | Công khai |
| `POST /api/v1/auth/login` | OAuth2 form: `username` là email, `password`, trả access token | Công khai |
| `GET /api/v1/auth/me` | Thông tin user đang đăng nhập | Đăng nhập |
| `POST /api/v1/users` | JSON: `email`, `password`, `full_name`, `role` tùy chọn | Admin |
| `GET /api/v1/users/{user_id}` | Thông tin tài khoản theo ID | Chính user hoặc admin |
| `POST /api/v1/devices`, `GET /api/v1/devices` | Tạo khóa thiết bị kiosk (trả `api_key` một lần) và liệt kê thiết bị | Admin |
| `POST /api/v1/devices/{device_id}/revoke` | Thu hồi quyền truy cập của thiết bị kiosk ngay lập tức | Admin |
| `POST /api/v1/face-profiles` | Multipart field `image`, đăng ký cho user hiện hành | Đăng nhập |
| `GET /api/v1/face-profiles` | Danh sách hồ sơ, query `user_id` tùy chọn | User chỉ thấy của mình, admin được lọc toàn bộ |
| `DELETE /api/v1/face-profiles/{profile_id}` | Xóa hồ sơ mặt | Chủ hồ sơ hoặc admin |
| `POST /api/v1/checkins` | Multipart field `image`, tùy chọn `X-Device-Key` (`429`/`503` khi bật rate limit/bulkhead) | Công khai (hoặc thiết bị hợp lệ khi bật `REQUIRE_DEVICE_KEY`) |
| `GET /api/v1/checkins` | Lọc `user_id`, `start`, `end`, `limit` | User chỉ thấy của mình, admin được lọc toàn bộ |
| `GET /api/v1/checkins/{record_id}` | Chi tiết sự kiện | User gắn với record hoặc admin |

## 5. Vấn đề Phase 1 và hướng cải tiến Phase 2

Baseline Phase 1 với Kaggle CPU 4 core, Uvicorn một worker, ngoài Compose. Notebook: [Face Check-in Benchmark trên Kaggle](https://www.kaggle.com/code/tphu25/face-checkin-benchmark). Kết quả đo `POST /api/v1/checkins` với PostgreSQL, chi tiết ở [tài liệu benchmark](docs/phase-1-benchmark.md):

| Request đồng thời | Throughput (request/giây) | p95 (ms) | CPU toàn máy |
|---:|---:|---:|---:|
| 1 | 6,42 | 167,79 | 76,1% |
| 8 | 10,14 | 874,75 | 99,7% |

Khi tải tăng, CPU gần bão hòa và p95 tăng khoảng 5,2 lần. Cả 8.480 request đo trên SQLite/PostgreSQL không có lỗi HTTP. API tra cứu lịch sử đạt throughput cao nhất ở mức 2 request đồng thời: 142,43 req/s với SQLite và 124,41 req/s với PostgreSQL.

Các hướng cải tiến đề xuất cho Phase 2 (chi tiết tại [phân tích cải tiến](docs/phase-2-improvements.md)):

| Nội dung cần cải thiện | Hạn chế hiện tại | Hướng Phase 2 / cách đánh giá |
|---|---|---|
| **1. Hiệu năng xử lý điểm danh khi tăng tải** | Inference chạy bằng CPU trong cùng dịch vụ. Khi tăng từ 1 lên 8 request đồng thời, CPU đạt gần 100%, p95 tăng từ 167,79 lên 874,75 ms, trong khi throughput chỉ tăng từ 6,42 lên 10,14 request/giây. | Đo thời gian từng công đoạn, tối ưu số thread ONNX và worker, giới hạn inference đồng thời, đánh giá bằng throughput, p95/p99, CPU/RAM và tỷ lệ lỗi trên cùng cấu hình. |
| **2. Khả năng mở rộng khi số hồ sơ khuôn mặt tăng** | Mỗi request tải toàn bộ hồ sơ và tạo lại ma trận so khớp. Chi phí tăng theo số hồ sơ, trong khi baseline hiện chỉ đo với một hồ sơ. | Đo với 100/1.000/10.000 hồ sơ, lọc hồ sơ phù hợp ngay tại DB và thử cache ma trận embedding. Đo latency/RAM, kiểm tra cập nhật cache và độ đúng tìm kiếm, chỉ cân nhắc vector index khi matching là nút thắt đã được đo. |
| **3. Bảo mật cho API điểm danh** | API check-in công khai, chưa xác thực thiết bị, chưa có rate limit hoặc kiểm tra người thật, có rủi ro bị gửi ảnh giả và lạm dụng tài nguyên. | Bổ sung xác thực/thu hồi quyền thiết bị, giới hạn tần suất và đánh giá liveness, kiểm tra khả năng chặn truy cập trái phép, ảnh giả, tỷ lệ chặn nhầm và tác động đến độ trễ. |

## 6. Framework và tech stack

| Thành phần | Công nghệ | Vai trò/lý do sử dụng |
|---|---|---|
| Ngôn ngữ/runtime | Python 3.12, uv và `uv.lock` | Dùng chung hệ sinh thái web/ML, khóa dependency để tái lập môi trường |
| Web/API | FastAPI, Uvicorn, Pydantic | Routing, kiểm tra dữ liệu, dependency injection, sinh OpenAPI và Swagger UI |
| Dữ liệu | PostgreSQL 16 trong Compose, SQLAlchemy 2, psycopg | DB quan hệ có constraint/index, ORM hiện thực Repository, SQLite cho local/test nhanh |
| Migration | Alembic | Quản lý phiên bản schema, chạy migration trước ứng dụng |
| Nhận diện | InsightFace `buffalo_s`, ONNX Runtime CPU | Phát hiện mặt, sinh embedding bằng model có sẵn, không huấn luyện model riêng |
| Xử lý ảnh/vector | OpenCV, NumPy | Giải mã ảnh, chuẩn hóa vector và tính cosine bằng phép nhân ma trận |
| Bảo mật | PyJWT, OAuth2 Bearer, Argon2id | JWT cho request đã đăng nhập, băm mật khẩu, phân quyền admin/user và ownership |
| Đóng gói/chất lượng | Docker/Compose, pytest, Ruff, import-linter, GitHub Actions | Dựng môi trường, kiểm thử, kiểm tra style, ranh giới tầng và quy trình CI |

## 7. Chạy dự án và tài liệu bàn giao

Mã nguồn bàn giao nằm trên nhánh **`main`** của [GitHub](https://github.com/trandangduat/face-checkin-service/tree/main).

```bash
git clone --branch main https://github.com/trandangduat/face-checkin-service.git
cd face-checkin-service
git rev-parse HEAD
```

Build/chạy stack cần Git, Docker/Compose v2 và Internet để tải image/dependency/model khi chưa có cache. Sao chép `.env.example` thành `.env`, sinh `JWT_SECRET`, đặt `POSTGRES_PASSWORD` theo [hướng dẫn cấu hình](docs/running.md#clone-và-cấu-hình), rồi chạy từ thư mục gốc:

```bash
docker compose config --quiet
docker compose build
docker compose up -d --wait
docker compose logs migrate
```

- [Dockerfile](Dockerfile) đóng gói ứng dụng, [compose.yaml](compose.yaml) điều phối ba service `postgres`, `migrate` và `app`.
- [Migration Alembic](alembic/versions/) quản lý cấu trúc DB. Compose chờ PostgreSQL sẵn sàng, tự chạy `alembic upgrade head` rồi mới khởi động app. Lệnh `docker compose logs migrate` dùng để xem kết quả migration.
- [scripts/seed.py](scripts/seed.py) tạo tài khoản admin/user và dữ liệu mẫu, cần chạy riêng sau khi dựng stack theo [hướng dẫn seed](docs/running.md#seed-dữ-liệu-mẫu). Sau đó mở [Swagger UI](http://localhost:8000/docs) để đăng nhập và thử API.

Kiểm tra trong môi trường Python 3.12:

```bash
uv sync --python 3.12 --frozen --extra dev
JWT_SECRET=local-test-only uv run pytest -q
uv run ruff check .
uv run ruff format --check .
uv run lint-imports
```

Chi tiết bàn giao gồm mã nguồn, [migration](alembic/versions/), [seed](scripts/seed.py), [Dockerfile](Dockerfile), [Docker Compose](compose.yaml), [OpenAPI JSON](docs/openapi.json), [API spec](docs/api-spec.md), [ERD](docs/erd.md), [kiến trúc](docs/architecture.md), [baseline](docs/phase-1-benchmark.md) và [hướng dẫn vận hành](docs/running.md).

## 8. Kết quả cải tiến Phase 2

Dựa trên đánh giá hệ thống và các đề xuất từ Phase 1, nhóm triển khai 6 cải tiến (`V01`–`V06`) với các cờ tính năng mới mặc định tắt để giữ tương thích ngược hoàn toàn với Phase 1:

1. **Giảm tải và kiểm soát quá tải suy luận khuôn mặt (`V01`):** Giới hạn InsightFace `buffalo_s` chỉ nạp 2 module cần thiết (`detection` và `recognition`), giữ nguyên vector 512 chiều trùng khớp từng bit (`cosine_similarity = 1,0`, `max_abs_diff = 0,0` trên [notebook đối chiếu V01](https://www.kaggle.com/code/duttrnng/face-check-in-v01-parity-check)); bổ sung `BoundedFaceEmbedder` (bulkhead tùy chọn, trả `503` + `Retry-After`) để bảo vệ luồng đọc dưới tải hỗn hợp.
2. **Tối ưu truy vấn và so khớp hồ sơ khuôn mặt (`V02`):** Đẩy bước lọc theo mô hình/số chiều xuống SQL, bổ sung composite index (`0003`) và cache ma trận vector đã chuẩn hóa trong RAM có kiểm tra dấu vân tay và tự hủy khi thêm/xóa hồ sơ hoặc tài khoản.
3. **Chống ghi dở dữ liệu khi phát sinh lỗi (`V03`):** Siết quy tắc commit để chỉ lưu giao dịch khi thành công hoặc khi `NoFaceDetected`/`UnmatchedFace` đã tạo sẵn `record_id` hợp lệ; mọi lỗi khác đều rollback sạch.
4. **Xác thực thiết bị và giới hạn tần suất (`V04`):** Bổ sung bảng `devices` (`0004`), API quản trị `/api/v1/devices` (khóa `X-Device-Key` băm SHA-256, thu hồi tức thời) và `TokenBucketRateLimiter` (`429` + `Retry-After`) chặn quá tải trước bước giải mã ảnh/AI.
5. **Tách luồng đọc/ghi và giải phóng kết nối DB (`V05`):** Tạo `CheckInReadService` cho `GET`/`DELETE` không phụ thuộc `FaceEmbedder`; tách suy luận CPU ở `POST /api/v1/checkins` ra ngoài phiên DB và cấu hình hóa SQLAlchemy pool.
6. **Quan sát vận hành và probe sức khỏe (`V06`):** Thêm `ObservabilityMiddleware` (`X-Request-Id` và log JSON theo công đoạn tại `app.access`, không ghi bí mật/ảnh/embedding), tách `/health/live` & `/health/ready`, kèm kịch bản diễn tập ngắt DB ([scripts/drill_db_outage.py](scripts/drill_db_outage.py)).

Bảng dưới tổng hợp kết quả đo đối chứng chính thức trên Kaggle CPU 4 vCPU, **PostgreSQL 16.16**, Uvicorn 1 worker (`247db09` vs `943390a`, trung vị qua 3 cặp luân phiên, `0` lỗi HTTP; riêng bài kiểm thử rollback `V03` giữ kết quả từ `r1-phase2.log` ở `kaggle-sqlite-d7c0fec`, còn đo tách bước so khớp lấy từ SQLite `247db09` vs `943390a`):

| Hạng mục kiểm tra | Trước cải tiến (`247db09`) | Sau cải tiến (`943390a`) | Kết quả |
|---|---:|---:|---|
| Điểm danh (`POST /api/v1/checkins`, PG16, 4 luồng), `p95` / Throughput | 650,05 ms / 8,36 req/s | 218,11 ms / 24,15 req/s | Giảm 66,45% / Tăng 188,83% |
| Điểm danh 1.000 hồ sơ cùng mô hình (PG16, 4 luồng), `p95` / Throughput | 1.042,88 ms / 4,96 req/s | 227,95 ms / 23,01 req/s | Giảm 78,14% / Tăng 364,10% |
| Đọc & so khớp 1.000 hồ sơ hỗn hợp / cùng mô hình (in-process), `p95` | 91,51 / 100,14 ms | 1,27 / 1,61 ms | Giảm 98,61% / 98,39% |
| Tra cứu lịch sử (`GET /api/v1/checkins`, PG16, 4 luồng), `p95` / RAM Peak | 51,60 ms / 1.129.012 KiB | 52,04 ms / 208.140 KiB | +0,85% / RAM giảm 81,56% |
| Cold `GET /api/v1/checkins` đầu tiên (`V05`, PG16), độ trễ / nạp model | 1.158,35 ms (1 lần nạp) | 20,95 ms (0 lần nạp) | Giảm 98,19% (không nạp AI) |
| Tải hỗn hợp 8 POST + 4 GET với Bulkhead (`V01`, PG16), `GET` `p95` / RPS | 326,69 ms / 18,63 req/s | 129,67 ms / 46,77 req/s | `GET` giảm 60,31% / tăng 151,00% |
| Xác thực thiết bị & Rate Limit (`V04`, PG16, 6 tác nhân đồng thời) | Mở công khai | 6/6 kịch bản đạt | `401` 100%, spam `429` 96,67%, reader `200` 100% |
| Kiểm tra rollback khi có lỗi (`V03`, 10 lượt giả lập lỗi sau ghi tạm) | 10/10 lỗi ghi dở | 0/10 lỗi ghi dở (50/50 lượt đạt) | Sạch dữ liệu dở |

Chi tiết toàn bộ bảng số liệu (`p99`, khoảng `min–max`, `EXPLAIN (ANALYZE, BUFFERS)`, kiểm chứng Uvicorn cục bộ và cách chạy lại) nằm tại [báo cáo Phase 2](docs/phase2-benchmark.md), [notebook Kaggle PG16](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-pg-benchmark), [notebook Kaggle SQLite](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-benchmark), [số liệu PG16](docs/benchmark/phase2/kaggle-pg16-943390a/) và [số liệu SQLite](docs/benchmark/phase2/kaggle-sqlite-943390a/).

## Đối chiếu yêu cầu đề bài

Bảng dưới chỉ ra nơi đáp ứng từng yêu cầu trong [đề bài](docs/sa-requirements-2026.md). Danh mục
toàn bộ tài liệu nằm ở [phụ lục](#phụ-lục-danh-mục-tài-liệu).

| Yêu cầu | Nơi thể hiện |
|---|---|
| README mô tả kiến trúc và đặc tả | Mục 1–4 của README |
| Phân tầng API → nghiệp vụ → truy cập dữ liệu; Repository/ORM | Mục 3, [kiến trúc](docs/architecture.md), [ERD](docs/erd.md); import-linter và integration test |
| REST JSON, POST/GET/DELETE, tài liệu OpenAPI/Swagger | Mục 4, [API spec](docs/api-spec.md), [OpenAPI JSON](docs/openapi.json) |
| Đăng nhập; GET/POST cần xác thực qua middleware | Mục 4, [quyết định Auth](docs/architecture.md#auth); test middleware/RBAC |
| Đóng gói Docker | Mục 7, [Dockerfile](Dockerfile), [compose.yaml](compose.yaml), [hướng dẫn vận hành](docs/running.md) |
| Kiểm thử tải trên Kaggle CPU | Mục 5, [baseline](docs/phase-1-benchmark.md), [notebook Kaggle](https://www.kaggle.com/code/tphu25/face-checkin-benchmark) |
| Phase 2: cải tiến có lý do, đánh giá trước/sau trên cùng phần cứng | Mục 5, mục 8, [báo cáo Phase 2](docs/phase2-benchmark.md), [notebook PG16](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-pg-benchmark), [notebook SQLite](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-benchmark), [số liệu PG16](docs/benchmark/phase2/kaggle-pg16-943390a/) |

## Phụ lục: Danh mục tài liệu

| Tài liệu | Nội dung | Đọc khi |
|---|---|---|
| [README](README.md) | Bài toán, nghiệp vụ, kiến trúc tổng quát, API chính, baseline, tech stack và cách chạy nhanh | Bắt đầu tìm hiểu dự án |
| [Đề bài](docs/sa-requirements-2026.md) | Yêu cầu Phase 1 và gợi ý Phase 2 của môn học | Đối chiếu tiêu chí đánh giá |
| [Kiến trúc](docs/architecture.md) | Phân tầng, các luồng xử lý chính và quyết định thiết kế (database, auth, embedding, hạ tầng, benchmark) | Review thiết kế hoặc trước khi sửa code |
| [ERD](docs/erd.md) | Cấu trúc bảng dữ liệu, ràng buộc, index, cách lưu embedding và quy ước persistence | Làm việc với database hoặc migration |
| [API spec](docs/api-spec.md) | Quy ước chung, schema response, quyền, mã lỗi và kịch bản kiểm thử trên Swagger | Tích hợp API, thiết bị điểm danh hoặc kiểm thử thủ công |
| [OpenAPI JSON](docs/openapi.json) | Contract máy đọc được, sinh từ ứng dụng | Sinh client hoặc kiểm tra schema |
| [Hướng dẫn vận hành](docs/running.md) | Runbook dựng stack từ máy sạch, seed, kiểm tra, cập nhật, xử lý sự cố, dọn dữ liệu và chạy test | Dựng, vận hành hoặc bàn giao hệ thống |
| [Baseline Phase 1](docs/phase-1-benchmark.md) | Điều kiện đo, số liệu Kaggle CPU, giới hạn và cách chạy lại hoặc so sánh trước/sau | Đánh giá hiệu năng hoặc chuẩn bị đo Phase 2 |
| [Số liệu gốc](docs/benchmark/) | CSV và metadata của các lượt đo benchmark | Kiểm tra lại số liệu trong báo cáo |
| [Phân tích cải tiến Phase 2](docs/phase-2-improvements.md) | Vấn đề V01–V09, hướng thử nghiệm, tiêu chí và quy trình đánh giá | Đối chiếu đề xuất cải tiến Phase 2 |
| [Báo cáo Phase 2](docs/phase2-benchmark.md) | 6 cải tiến `V01`–`V06`, số liệu đối chứng PostgreSQL 16 & SQLite, `EXPLAIN (ANALYZE, BUFFERS)` và cách chạy lại | Đối chiếu kết quả trước/sau cải tiến |
| [Số liệu & notebook Phase 2](docs/benchmark/phase2/kaggle-pg16-4414d43/) | Số liệu gốc PostgreSQL 16 ([kaggle-pg16-4414d43](docs/benchmark/phase2/kaggle-pg16-4414d43/)), SQLite ([kaggle-sqlite-d7c0fec](docs/benchmark/phase2/kaggle-sqlite-d7c0fec/)), [notebook PG16](docs/benchmark/phase2/face-checkin-phase2-pg-benchmark.ipynb), [notebook SQLite](docs/benchmark/phase2/face-checkin-phase2-benchmark.ipynb) và [kịch bản diễn tập ngắt DB](scripts/drill_db_outage.py) | Kiểm tra số liệu gốc hoặc chạy lại benchmark/diễn tập |


