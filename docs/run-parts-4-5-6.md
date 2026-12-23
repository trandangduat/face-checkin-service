# Hướng dẫn setup và chạy lại kiểm thử, thực nghiệm (Phần 4, 5, 6)

Tài liệu này gom các bước đơn giản nhất để bạn tự chạy lại bài kiểm thử và xem thực nghiệm cho 3 phần:
- Phần 4 (V04): xác thực khóa thiết bị và rate limit
- Phần 5 (V05): tách luồng đọc/ghi và tách phiên DB khỏi bước chạy AI
- Phần 6 (V06): ghi log JSON, kiểm tra sức khỏe (/health, /health/live, /health/ready) và diễn tập ngắt DB

## 1. Chuẩn bị (làm 1 lần mỗi khi mở cửa sổ PowerShell mới)

Mở PowerShell tại thư mục PHASE_2 rồi đặt biến môi trường tạm:

```powershell
cd C:\Users\ADMIN\Desktop\KTPM-TEAM-14\PHASE_2
$env:JWT_SECRET = "demo-secret"
```

Nếu máy chưa cài môi trường .venv, chạy thêm 1 dòng:

```powershell
uv sync --python 3.12 --frozen --extra dev
```

## 2. Chạy kiểm thử cho từng phần (không cần Docker, không cần PostgreSQL)

### Phần 4: xác thực thiết bị và rate limit

```powershell
.venv\Scripts\pytest.exe tests/api/test_device_security_api.py -v
```

Kiểm tra nhanh:
- Người dùng thường không tạo được thiết bị (mã 403)
- Admin tạo được thiết bị và chỉ xem được khóa gốc 1 lần
- Thiếu khóa, khóa sai hoặc khóa đã thu hồi trả về mã 401
- Vượt hạn mức trả về mã 429 kèm header Retry-After
- Thu hồi lại thiết bị đã thu hồi trả về mã 409

### Phần 5: tách luồng đọc/ghi và giải phóng kết nối DB

```powershell
.venv\Scripts\pytest.exe tests/api/test_checkin_session_api.py -v
```

Kiểm tra nhanh:
- GET /api/v1/checkins, GET /{id}, DELETE /{id} không bao giờ nạp mô hình AI
- POST /api/v1/checkins chạy bước trích xuất khuôn mặt khi không có DB session nào đang mở

### Phần 6: log JSON, health probes và script diễn tập ngắt DB

Chạy 3 bộ kiểm thử chính:

```powershell
.venv\Scripts\pytest.exe tests/api/test_observability.py tests/api/test_health_probes.py tests/api/test_drill_db_outage.py -v
```

Muốn in trực tiếp ví dụ log JSON thật của request check-in ra màn hình (chạy khoảng 4 giây):

```powershell
.venv\Scripts\pytest.exe tests/api/test_observability_e2e.py --log-cli-level=INFO -q
```

Bạn sẽ thấy 4 dòng log JSON:
- /health/live chỉ có các trường cơ bản và giữ nguyên X-Request-Id gửi lên
- /health/ready có thêm thời gian ping DB (db_ms)
- POST /api/v1/checkins lần 1 có cache_hit: false
- POST /api/v1/checkins lần 2 có cache_hit: true

## 3. Chạy thử cả 3 phần trong 1 lệnh

```powershell
.venv\Scripts\pytest.exe tests/api/test_device_security_api.py tests/api/test_checkin_session_api.py tests/api/test_observability.py tests/api/test_health_probes.py tests/api/test_drill_db_outage.py tests/api/test_observability_e2e.py -v
```

## 4. Chạy thử diễn tập ngắt DB (không cần Docker)

```powershell
.venv\Scripts\python.exe scripts/drill_db_outage.py --dry-run --output artifacts/db_outage_dry_run
```

Kết quả nằm trong thư mục artifacts/db_outage_dry_run gồm summary.json và timeline.csv.

Nếu muốn chạy ngắt PostgreSQL thật (cần Docker Compose đang bật):

```powershell
.venv\Scripts\python.exe scripts/drill_db_outage.py --base-url http://127.0.0.1:8000 --outage-seconds 5 --output artifacts/db_outage_drill
```

## 5. Chạy server thật để demo trên Swagger (tùy chọn)

Chạy migration (nếu dùng DB SQLite mới):

```powershell
.venv\Scripts\python.exe -m alembic upgrade head
```

Bật server:

```powershell
.venv\Scripts\uvicorn.exe app.main:app --port 8000
```

Mở trình duyệt vào http://127.0.0.1:8000/docs, thử gọi /health/live, /health/ready, hoặc gửi 1 ảnh vào POST /api/v1/checkins. Dòng log JSON sẽ in ngay ở cửa sổ PowerShell đang chạy Uvicorn.

## 6. Chạy lại thực nghiệm benchmark trên Kaggle

Các bài đo tải đầy đủ (mất khoảng 25 đến 30 phút mỗi bài, nên không nên chạy trực tiếp lúc bảo vệ):
- Benchmark PostgreSQL 16: https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-pg-benchmark
- Benchmark SQLite: https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-benchmark

Khi mở trên Kaggle: tắt GPU (Accelerator: None), bật Internet, rồi bấm Run All. Hai notebook tự kéo mã nguồn mới nhất từ nhánh main trên GitHub và so sánh với bản gốc Pha 1.

Số liệu gốc đã chạy sẵn trong repo (dùng để mở nhanh khi vấn đáp):
- docs/benchmark/phase2/kaggle-pg16-943390a/
- docs/benchmark/phase2/kaggle-sqlite-943390a/

## 7. Lỗi thường gặp

- **Báo thiếu jwt_secret:** quên chạy lệnh đặt biến JWT_SECRET ở mục 1 trong cửa sổ PowerShell hiện tại.
- **Không tìm thấy .venv\Scripts\pytest.exe:** đang đứng sai thư mục, chạy lại lệnh cd vào thư mục PHASE_2.
- **Chạy uv bị chậm:** dùng thẳng .venv\Scripts\pytest.exe như ở trên để chạy ngay mà không đồng bộ lại gói.
