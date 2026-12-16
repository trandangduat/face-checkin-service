# Kiến trúc Face Check-in Service

Tài liệu mô tả kiến trúc, các luồng xử lý chính và các quyết định đã chấp nhận của backend điểm
danh bằng khuôn mặt. Hệ thống là một dịch vụ FastAPI, sử dụng PostgreSQL và InsightFace trên CPU.

Phạm vi Phase 1: mỗi request điểm danh là một sự kiện độc lập; chưa có quản lý ca làm, tính công,
check-out hay chống điểm danh trùng. Compose chỉ chạy `app`, `migrate` và `postgres`, không có hạ
tầng dự phòng.

## Kiến trúc tổng quát

```mermaid
flowchart TB
    Client[Thiết bị / User / Admin] --> Obs[ObservabilityMiddleware: X-Request-Id & JSON log]
    Obs --> Auth[Middleware xác thực JWT]
    Auth --> API[API: HTTP, upload, rate limit, schema]
    API --> Service[Service: nghiệp vụ và phân quyền]
    Service -.-> Domain[Domain: entity và hợp đồng]
    Service --> Repo[SQLAlchemy Repository]
    Service --> ML[InsightFace CPU + Bulkhead tùy chọn]
    Repo --> DB[(PostgreSQL)]
    Repo -.-> Domain
    ML -.-> Domain
```

Mũi tên liền thể hiện luồng gọi khi chạy, nét đứt thể hiện phụ thuộc vào hợp đồng Domain.
`ObservabilityMiddleware` bọc ngoài cùng để gán `X-Request-Id` và ghi log JSON theo công đoạn cho mọi phản hồi (kể cả lỗi `401`/`429`/`503`). Middleware xác thực tải user bằng session đọc riêng và đóng trước khi endpoint xử lý nghiệp vụ. Các thao tác đọc/xóa lịch sử đi qua `CheckInReadService` độc lập, không phụ thuộc ML adapter.

| Thành phần | Trách nhiệm |
|---|---|
| API | Nhận yêu cầu, kiểm tra đầu vào và chuyển lỗi nghiệp vụ thành phản hồi HTTP |
| Service | Điều phối nghiệp vụ, kiểm tra quyền sở hữu và so khớp khuôn mặt |
| Domain | Định nghĩa dữ liệu, lỗi nghiệp vụ và hợp đồng truy cập dữ liệu, nhận diện |
| Repository | Truy cập database bằng SQLAlchemy, chuyển đổi dữ liệu ORM và domain |
| ML adapter | Phát hiện mặt và sinh embedding bằng InsightFace |

Service và Domain không phụ thuộc framework web hay thư viện database. Dependency tại API lắp
adapter vào Service và quản lý tài nguyên; import-linter kiểm tra ranh giới tầng trong CI.

## Các luồng xử lý chính

Các endpoint nghiệp vụ dưới đây có tiền tố /api/v1. User thường thao tác trên dữ liệu của mình;
admin có quyền quản trị theo [đặc tả API](api-spec.md).

### Đăng nhập

```mermaid
flowchart LR
    A[Email và mật khẩu] --> B[Tải user theo email]
    B --> C{Mật khẩu hợp lệ?}
    C -->|Có| D[200: phát JWT]
    C -->|Không| E[401: lỗi đăng nhập chung]
```

API nhận email/mật khẩu, Service chuẩn hóa email, tải user và kiểm tra password hash. Credential
hợp lệ trả access token; email không tồn tại và mật khẩu sai cùng trả 401 với thông điệp chung.
Ở request tiếp theo, middleware xác minh JWT và tải lại user; dependency sử dụng principal đó,
không decode token hoặc truy vấn user lần nữa.

### Đăng ký khuôn mặt

```mermaid
flowchart LR
    A[JWT và ảnh] --> B[Xác thực user, kiểm tra upload]
    B --> C[InsightFace sinh embedding]
    C --> D[Lưu profile cho user hiện hành]
    D --> E[Commit, trả 201]
```

Sau xác thực, API kiểm tra upload JPEG/PNG theo giới hạn cấu hình. Service kiểm tra user còn tồn
tại, gọi InsightFace và lưu vector đã chuẩn hóa cùng model/dimension. Profile luôn thuộc user
đang đăng nhập; response 201 không chứa vector. Không có mặt, nhiều mặt hoặc lỗi ảnh/embedding
đều từ chối đăng ký và không tạo profile.

### Điểm danh

```mermaid
flowchart TD
    A[Ảnh từ thiết bị] --> B[Kiểm tra upload và phát hiện mặt]
    B -->|Ảnh hỏng, nhiều mặt hoặc lỗi ML| C[400 / 422, không tạo record]
    B -->|Không có mặt| D[Lưu no_face, commit, trả 422]
    B -->|Đúng một mặt| E[Sinh embedding và so khớp profile]
    E --> F{Có profile đạt ngưỡng?}
    F -->|Có| G[Lưu success, commit, trả 201]
    F -->|Không| H[Lưu unmatched, commit, trả 404]
```

Endpoint này hỗ trợ mở công khai (mặc định) hoặc yêu cầu `X-Device-Key` khi bật `REQUIRE_DEVICE_KEY=true`, và hỗ trợ giới hạn tần suất `RATE_LIMIT_ENABLED=true` trước khi giải mã ảnh/chạy AI. Ở Pha 2, bước trích xuất embedding (`embed_image`) chạy khi **không giữ DB session** (và đi qua `BoundedFaceEmbedder` nếu bật bulkhead); chỉ sau khi có vector đặc trưng (hoặc kết quả `no_face`), handler mới mở phiên DB ngắn (`open_check_in_session`) để so khớp, ghi lịch sử và tra `full_name` trong cùng giao dịch. Ngưỡng so khớp được lưu cùng record để giải thích lịch sử khi cấu hình thay đổi.

Success trả danh tính khớp; unmatched/no_face trả record_id để tra cứu lần điểm danh thất bại.
Không có mặt là kết quả nghiệp vụ được lưu; ảnh hỏng, nhiều mặt, lỗi embedding, sai device key, vượt rate limit hoặc bulkhead quá tải không tạo record.

Session nghiệp vụ chỉ commit khi thành công hoặc khi `NoFaceDetected`/`UnmatchedFace` đã tạo sẵn `record_id` audit hợp lệ; mọi lỗi nghiệp vụ khác và lỗi hệ thống đều rollback. Nếu client chủ động gửi Bearer token không hợp lệ, middleware trả 401 trước khi đi vào luồng điểm danh, dù endpoint công khai.

### Tra cứu và quản lý dữ liệu

```mermaid
flowchart LR
    A[JWT và bộ lọc] --> B[Middleware xác thực user]
    B --> C[Service giới hạn dữ liệu theo quyền]
    C --> D[Repository truy vấn lịch sử]
    D --> E[200: danh sách kết quả]
```

Middleware xác thực user; Service ép phạm vi truy vấn của user thường về chính họ, kể cả khi
truyền bộ lọc user khác. Admin được xem và lọc toàn hệ thống. History hỗ trợ bộ lọc thời gian,
limit và thứ tự mới nhất trước; GET chi tiết kiểm tra quyền sở hữu và trả 403 nếu không đủ quyền.

Khi xóa, admin quản lý user/check-in; admin hoặc chủ sở hữu được xóa profile. Repository thực hiện
thay đổi trong transaction của request. Xóa user kéo theo profile nhưng vẫn giữ lịch sử điểm
danh, các liên kết tới user/profile đã xóa được đặt rỗng.

## Quyết định thiết kế

### Database

**Lựa chọn:** PostgreSQL cho triển khai thực tế, SQLite cho local và test nhanh. Alembic quản lý
schema (tới revision `0004` gồm `users`, `face_profiles`, `check_in_records`, `devices`). Session
nghiệp vụ theo request; riêng `POST /api/v1/checkins` tách bước suy luận AI ra ngoài phiên DB và chỉ
mở session ngắn khi xác thực thiết bị hoặc so khớp/ghi lịch sử (`V05`), với pool SQLAlchemy cấu hình
được (`DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_POOL_TIMEOUT_SECONDS`). Repository chỉ flush, dependency
commit hoặc rollback: chỉ commit khi request thành công hoặc khi `NoFaceDetected`/`UnmatchedFace` đã
tạo sẵn `record_id` audit hợp lệ; mọi `DomainError` khác và lỗi hệ thống đều rollback (`V03`).

**Lý do và đánh đổi:** Repository tách database khỏi nghiệp vụ nhưng phải kiểm tra mapping và
ràng buộc trên cả hai backend. Việc giải phóng DB session khỏi bước suy luận CPU giúp tránh cạn
connection pool dưới tải hỗn hợp, và thu hẹp điều kiện commit ngăn sót dữ liệu dở khi lỗi nghiệp vụ
phát sinh sau bước ghi tạm, với đánh đổi là audit thất bại phụ thuộc vào việc service đã tạo
record trước khi raise. Thời gian chuẩn hóa UTC; lịch sử được giữ khi xóa user/profile, các liên
kết tương ứng thành rỗng. Hồ sơ khuôn mặt bị xóa theo user.

**Khi cần xem lại:** nghiệp vụ ghi nhiều bảng cần tính nguyên tử thì đánh giá Unit of Work và
ranh giới transaction tại use case; đổi database phải kiểm tra lại migration và ràng buộc.

### Auth

**Lựa chọn:** middleware xác minh JWT và tải user hiện hành một lần mỗi request; role trong DB
quyết định quyền. Service kiểm tra ownership, OAuth2PasswordBearer khai báo bảo mật cho Swagger.
Mật khẩu mới dùng Argon2id; PBKDF2 chỉ để xác minh dữ liệu cũ. Ở Pha 2 (`V04`), bổ sung xác thực
thiết bị kiosk tùy chọn qua header `X-Device-Key` (`REQUIRE_DEVICE_KEY`, khóa chỉ trả một lần khi
tạo, lưu SHA-256 hash trong bảng `devices`, so khớp constant-time và thu hồi tức thời qua admin API)
kết hợp `TokenBucketRateLimiter` trong RAM (`RATE_LIMIT_ENABLED`, giới hạn LRU `10.000` khóa).

**Lý do và đánh đổi:** xác thực tập trung tránh xử lý lặp; mọi cờ `V04` mặc định tắt để tương thích
ngược Pha 1. Session xác thực tách khỏi session nghiệp vụ; mỗi request có token cần truy vấn user nên
việc đổi role hoặc xóa user có hiệu lực ngay ở lần gọi tiếp theo. Thiếu token vẫn gọi được API công
khai; Bearer token sai bị trả 401 trên mọi route. Đánh đổi của rate limiter trong RAM là phạm vi theo
từng tiến trình (single-instance).

**Khi cần xem lại:** cần refresh token, logout/revoke JWT tức thời, SSO, hoặc khi triển khai nhiều
replica cần đồng bộ hạn mức rate-limit qua Redis. Bỏ hỗ trợ PBKDF2 sau khi chuyển hết hash cũ.

### Embedding

**Lựa chọn:** InsightFace buffalo_s chạy CPU (Phase 2 giới hạn nạp đúng 2 module `detection` và
`recognition`), model được tạo khi cần và tái sử dụng trong process. Khi bật
`INFERENCE_BULKHEAD_ENABLED=true` (`V01b`), `BoundedFaceEmbedder` bọc `FaceEmbedder` bằng
`BoundedSemaphore` (`INFERENCE_MAX_CONCURRENT`, `INFERENCE_WAIT_MS`) để từ chối sớm bằng `503` +
`Retry-After` khi CPU bão hòa. Embedding float32, L2-normalized, lưu dạng bytes kèm model và
dimension. Repository lọc theo model/dimension trong SQL qua composite index
`ix_face_profiles_model_dim_id` và cache ma trận đã chuẩn hóa trong RAM (hủy cache chủ động khi
thêm/xóa và kiểm tra dấu vân tay DB mỗi lượt). Service chọn cosine score cao nhất đạt ngưỡng mặc
định 0.40; lưu ngưỡng cùng record.

**Lý do và đánh đổi:** phù hợp máy dev/Kaggle, lưu trữ gọn, giữ matching độc lập với DB, giảm mạnh
chi phí suy luận cũng như đọc lặp 1.000+ hồ sơ và giữ phản hồi ổn định hơn khi quá tải. Tuy nhiên,
cache RAM và bulkhead nằm theo từng tiến trình nên khi mở rộng nhiều worker cần đồng bộ cache;
ngưỡng hiện tại chưa được đánh giá trên tập ảnh thực tế (`V09`).

**Khi cần xem lại:** tốc độ hoặc độ chính xác không đạt yêu cầu. Đổi model cần tạo lại embedding
hoặc tách hồ sơ theo model; không trộn vector khác model dù cùng dimension.

### Infrastructure

**Lựa chọn:** Compose gồm app, migrate và postgres; app chờ migration thành công. Database và
model cache có volume riêng. Chưa dùng Redis, Read Replica, pgvector, FAISS hoặc async database.

Dockerfile dùng Python 3.12 slim qua hai giai đoạn. `builder` cài dependency từ `uv.lock` bằng
`uv sync --frozen` và cài ứng dụng vào `.venv`; tách bước copy dependency/code để tận dụng cache.
`runtime` nhận môi trường đã cài, code và Alembic, thêm thư viện hệ thống cho xử lý ảnh, rồi chạy
Uvicorn một worker bằng user `app` UID 10001. Ảnh mẫu và dữ liệu phụ được loại khỏi image cuối;
seed/test chạy từ môi trường Python/uv trên host.

Compose truyền cấu hình từ `.env` qua các biến được khai báo, tạo connection URL dùng hostname
`postgres` trong mạng container. Host truy cập qua các cổng publish. Volume `postgres_data`
mount vào `/var/lib/postgresql/data`, còn `insightface_models` mount vào `/home/app/.insightface`;
thay container vẫn giữ dữ liệu nếu chưa xóa volume.

Model được tải khi dependency embedder khởi tạo và chưa có cache; nhờ `CheckInReadService` (`V05`),
các route `GET`/`DELETE /api/v1/checkins` không còn kích hoạt tải/nạp model. Về vận hành (`V06`),
`ObservabilityMiddleware` gắn `X-Request-Id` và ghi log JSON theo công đoạn tới `app.access` (không
ghi bí mật/ảnh/embedding), đồng thời tách `/health` (tương thích ngược), `/health/live` (không chạm
DB/model) và `/health/ready` (`SELECT 1` có timeout, không lộ DSN/traceback).

**Lý do và đánh đổi:** giữ triển khai gọn nhẹ — Phase 2 chỉ bổ sung cache ma trận trong RAM và
composite index SQL khi đã có số đo chứng minh nút thắt, vẫn tránh dựng thêm Redis, Read Replica,
pgvector hay FAISS. Tách liveness/readiness ngăn restart loop khi DB gián đoạn nhưng không thay thế
high-availability của PostgreSQL đơn lẻ. Migration chạy một lần trước app để tránh các replica cùng
nâng schema. Khóa dependency giúp tái lập package; build hai giai đoạn và loại dữ liệu phụ giảm thành
phần trong image chạy. Base image hiện chưa khóa theo digest, nên không bảo đảm image giống hệt ở mọi
lần build. Tải model lúc dùng giúp tách model khỏi image nhưng tạo độ trễ lần đầu và yêu cầu
Internet khi cache trống. Cách build, chuẩn bị model và xử lý lỗi nằm ở [hướng dẫn vận hành](running.md).

**Khi cần xem lại:** có nhu cầu scale nhiều replica hoặc high-availability (Redis cho rate-limit/cache,
PostgreSQL streaming replication). Hạ tầng mới cần đi cùng kiểm thử hành vi lỗi, tính nhất quán và
benchmark trước/sau.

### Benchmark

**Lựa chọn:** đo trên Kaggle CPU, Uvicorn một worker ngoài Compose; tách tải điểm danh và đọc lịch
sử, hỗ trợ đo cả SQLite (Pha 1 & Pha 2 Đợt 1) và PostgreSQL 16 (Pha 1 & bộ đo Đợt 2 tại
`scripts/phase2_pg_bench.py`, kèm `EXPLAIN (ANALYZE, BUFFERS)` và kịch bản diễn tập ngắt DB
`scripts/drill_db_outage.py`). Percentile dùng nearest-rank; warm-up tách khỏi số liệu và có khoảng
lặng trước khi đo CPU. Kết quả lưu CSV kèm metadata. Notebook Pha 1:
[Face Check-in Benchmark trên Kaggle](https://www.kaggle.com/code/tphu25/face-checkin-benchmark);
Notebook Pha 2: [SQLite A/B](benchmark/phase2/face-checkin-phase2-benchmark.ipynb) và
[PostgreSQL 16](benchmark/phase2/face-checkin-phase2-pg-benchmark.ipynb).

**Lý do và đánh đổi:** Kaggle notebook không chạy Docker; kết quả chỉ đại diện cấu hình đã đo.
Khi đo bulkhead (`V01b`), cần tách riêng độ trễ của request HTTP `201` khỏi phản hồi `503` trả nhanh
để không làm méo `p95`/`p99`. Bộ baseline Pha 1 đo ngày 27/10/2026 tại commit `3503b24`, 8.480 request
không lỗi HTTP; bộ đối chứng Đợt 1 Pha 2 đo 3 cặp luân phiên giữa `247db09` và `dce5f37`. Chi tiết
nằm trong [báo cáo baseline](phase-1-benchmark.md) và [báo cáo Phase 2](phase2-benchmark.md).

**Khi cần xem lại:** đổi phần cứng, dữ liệu, workload hoặc tham số phải đo lại baseline tương ứng.
CI kiểm tra unit/API/integration, phân tầng, Docker và Compose; test model thật chạy riêng.

Chi tiết: [ERD](erd.md), [API](api-spec.md), [cách chạy](running.md),
[kết quả baseline](phase-1-benchmark.md), [cách đo](phase-1-benchmark.md#7-chạy-lại-trên-kaggle-cpu),
[hướng cải tiến](phase-2-improvements.md).
