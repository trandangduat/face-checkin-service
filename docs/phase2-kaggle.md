# Đánh giá Pha 2 — Kaggle CPU

Notebook: [kaggle-23020023.ipynb](benchmark/phase2/kaggle-23020023.ipynb).
Số liệu gốc: [kaggle-23020023-3b8f8df](benchmark/phase2/kaggle-23020023-3b8f8df/), gồm
[bảng A vs B](benchmark/phase2/kaggle-23020023-3b8f8df/integrated/AB-23020023-247db09-3b8f8df.csv),
[A vs Thành](benchmark/phase2/kaggle-23020023-3b8f8df/Thanh/AB-23020023-247db09-7648849.csv),
[A vs Sơn](benchmark/phase2/kaggle-23020023-3b8f8df/Son/AB-23020023-247db09-9c7618b.csv) và
[freeze.json](benchmark/phase2/kaggle-23020023-3b8f8df/freeze.json).

## 1. Tóm tắt

Lượt đo đối chứng được chạy trong cùng một phiên Kaggle CPU, so sánh bản gốc A (`247db09`) với bản
tích hợp B (`3b8f8df`) trên cùng snapshot database tạo từ A. Mỗi cặp đo chạy luân phiên 3 lần
(A–B, B–A, A–B) để tránh lệch do nhiệt độ hay tải nền của máy ảo.

- Ở 4 request đồng thời, `POST /api/v1/checkins` giảm p95 từ **706,78 ms** xuống **249,03 ms**
  (−64,76%), throughput tăng từ 7,41 lên 22,55 req/s và RAM đỉnh giảm gần một nửa (từ 1.011.400
  xuống 524.012 KiB).
- Khi database có 1.000 profile lẫn một nửa khác model, chi phí đọc và so khớp giảm từ 78,55 ms
  xuống 20,85 ms (−73,45%). Nếu cả 1.000 profile cùng model hoặc gọi `GET /api/v1/checkins`, thời
  gian xử lý gần như không đổi.
- Kiểm tra rollback khi phát sinh lỗi (`R1`, 50 lượt): bản A để sót dữ liệu ghi dở ở 10/10 lượt
  lỗi nghiệp vụ sau `flush`; bản B sạch hoàn toàn (0/50 lượt lỗi). Toàn bộ 121 dòng chỉ số của
  cặp A–B đều qua kiểm tra đúng đắn đầu ra.

## 2. Điều kiện đo

| Hạng mục | Giá trị |
|---|---|
| Máy Kaggle | `Intel(R) Xeon(R) CPU @ 2.20GHz`, 4 vCPU, RAM ~31,3 GiB, accelerator tắt |
| Hệ điều hành / Python | Linux 6.18.55, glibc 2.39, Python 3.12.3, SQLite 3.45.1 |
| Thư viện | `numpy 2.2.6`, `insightface 2.0`, `onnxruntime 1.23.2` (CPU), `uvicorn 0.53.0` |
| Bản gốc A | `247db09d98f4cedcc9ad22fdbd112ba328324aa9` |
| Bản tích hợp B | `3b8f8df33c27e7d21d5dcb56b91b77c261902b76` |
| Các nhánh đo riêng | Inference `7648849`, lọc SQL `9c7618b`, runner `4930c43` |
| Server | Uvicorn 1 worker trên `127.0.0.1`, mỗi ô đo dùng bản sao riêng của snapshot SQLite |
| Biến môi trường | `OMP_NUM_THREADS=1`, `OPENBLAS_NUM_THREADS=1`, `MKL_NUM_THREADS=1` |
| Warm-up và nghỉ | 5 request warm-up (bỏ khỏi số liệu), nghỉ 2 giây trước khi đo, timeout 60 giây |

RAM đỉnh của các ô HTTP lấy theo `VmRSS` cao nhất đo mỗi 50 ms. Riêng `M1` và `probe` chạy ở
tiến trình riêng và ghi `VmHWM` (`probe` gallery không nạp ONNX để tránh cộng nhầm RAM của model).

## 3. Đường check-in (`POST /api/v1/checkins`) và embedder

Số liệu dưới là trung vị `[min, max]` của 3 lượt đo.

| Ô đo | Chỉ số | Bản A (`247db09`) | Bản B (`3b8f8df`) | Thay đổi |
|---|---|---:|---:|---:|
| `E1` (1 luồng) | p95 (ms) | 231,19 `[228,56, 232,08]` | 64,42 `[63,41, 65,02]` | −72,13% |
| `E1` (1 luồng) | throughput (req/s) | 4,83 `[4,77, 4,85]` | 16,28 `[16,26, 16,39]` | +237,25% |
| `E1` (2 luồng) | p95 (ms) | 332,87 `[325,00, 358,78]` | 113,94 `[101,92, 115,40]` | −65,77% |
| `E1` (4 luồng) | p95 (ms) | 706,78 `[698,13, 736,83]` | 249,03 `[234,88, 257,89]` | −64,76% |
| `E1` (4 luồng) | throughput (req/s) | 7,41 `[7,34, 7,47]` | 22,55 `[22,34, 22,98]` | +204,20% |
| `E1` (4 luồng) | RAM đỉnh (KiB) | 1.011.400 `[963k, 1.015k]` | 524.012 `[516k, 573k]` | −48,19% |
| `E1` (8 luồng) | p95 (ms) | 1.193,87 `[1.168,4, 1.201,3]` | 562,41 `[495,54, 824,27]` | −52,89% |
| `M1` (embed nóng) | p95 (ms) | 224,59 `[222,47, 227,97]` | 53,94 `[53,27, 54,27]` | −75,98% |
| `M1` (nạp model lần đầu) | cold init (ms) | 962,34 `[952,62, 993,27]` | 988,85 `[981,03, 998,68]` | +2,76% |

Trước khi sửa, `FaceAnalysis(name="buffalo_s")` nạp cả 5 model nhưng API chỉ dùng `detection` và
`recognition`. Bỏ 3 model còn lại (landmark 68/106 điểm và giới tính/tuổi) giúp thời gian embed
nóng giảm 75,98%, kéo p95 toàn request ở mức 4 luồng giảm 64,76% mà vẫn giữ nguyên vector 512 chiều.

Điểm chậm hơn duy nhất là `cold_init_ms` ở `M1` tăng nhẹ từ 962,34 lên 988,85 ms (+2,76%, khoảng
26,5 ms). Việc này chỉ xảy ra một lần khi khởi động tiến trình server nên không ảnh hưởng đến thời
gian trả lời của các request điểm danh.

## 4. So khớp 1.000 profile và đường đọc (`GET /api/v1/checkins`)

| Ô đo | Chỉ số | Bản A (`247db09`) | Bản B (`3b8f8df`) | Thay đổi |
|---|---|---:|---:|---:|
| `probe` (1.000 profile hỗn hợp) | p95 (ms) | 78,55 `[77,52, 79,36]` | 20,85 `[20,01, 24,68]` | −73,45% |
| `probe` (1.000 profile hỗn hợp) | throughput (req/s) | 30,77 `[29,72, 31,14]` | 46,72 `[46,20, 47,87]` | +51,85% |
| `probe` (1.000 profile thuần) | p95 (ms) | 86,61 `[86,13, 87,10]` | 85,85 `[84,81, 86,96]` | −0,87% |
| `E3` (check-in, 1.000 hỗn hợp, 4 luồng) | p95 (ms) | 897,27 `[877,62, 926,05]` | 445,23 `[438,30, 446,03]` | −50,38% |
| `E3` (check-in, 1.000 thuần, 4 luồng) | p95 (ms) | 932,05 `[921,33, 993,48]` | 796,24 `[711,22, 804,34]` | −14,57% |
| `E2` (lịch sử, 1 luồng) | p95 (ms) | 8,03 `[7,95, 8,09]` | 8,08 `[8,02, 8,13]` | +0,64% |
| `E2` (lịch sử, 4 luồng) | p95 (ms) | 48,70 `[47,86, 49,52]` | 48,68 `[48,24, 48,79]` | −0,05% |
| `E2` (lịch sử, 4 luồng) | throughput (req/s) | 101,88 `[101,16, 102,40]` | 100,94 `[100,66, 101,25]` | −0,92% |
| `E2` (lịch sử, 8 luồng) | p95 (ms) | 130,41 `[129,90, 131,26]` | 131,25 `[130,24, 132,34]` | +0,64% |

Khi gallery có 500 profile khác model hoặc khác số chiều (`probe mixed`), lọc điều kiện
`model_name` và `embedding_dim` ngay trong SQL giúp giảm 73,45% độ trễ đọc và so khớp vì không
còn phải giải mã BLOB của các hàng không tương thích. Ở gallery 1.000 profile cùng model (`probe
pure`), DB vẫn phải đọc đủ 1.000 vector nên thời gian hầu như giữ nguyên (−0,87%); mức giảm 14,57%
ở `E3 pure` đến từ phần inference nhanh hơn.

Đường đọc `GET /api/v1/checkins` (`E2`) giữ nguyên hiệu năng ở cả 1, 2, 4 và 8 luồng (chênh lệch
dưới 1%, nằm trong dao động giữa các lượt chạy).

## 5. Đóng góp từng nhánh và kiểm tra rollback

Mỗi thay đổi được chạy tách riêng với cùng bản gốc `247db09` trong cùng phiên Kaggle:

- **Nhánh inference (`7648849`):** `M1` hot p95 giảm 76,43% (`228,28 → 53,81 ms`), `E1` 4 luồng giảm
  66,88% (`740,86 → 245,41 ms`), còn `probe mixed` không đổi (+0,50%). Đây là phần đóng góp chính
  vào tốc độ và mức giảm RAM của API check-in.
- **Nhánh lọc SQL (`9c7618b`):** `probe mixed` giảm 74,30% (`78,76 → 20,24 ms`), `probe pure` dao
  động +1,27% (`85,60 → 86,69 ms`), còn `E1` 4 luồng tăng +3,90% (vẫn nằm trong khoảng dao động
  658–725 ms của lượt đo này).
- **Nhánh transaction (`3b8f8df`, kiểm tra `R1`):** trên bản gốc A ([log R1 của A](benchmark/phase2/kaggle-23020023-3b8f8df/integrated/R1-23020023-247db09d98f4cedcc9ad22fdbd112ba328324aa9.log)),
  40 lượt `empty`, `unmatched`, `invalid`, `system` đạt, nhưng 10/10 lượt nhánh `business`
  (`MultipleFacesDetected` sau `flush`) để lại bản ghi `unmatched` dở do `get_session` commit mọi
  `DomainError`. Trên bản B ([log R1 của B](benchmark/phase2/kaggle-23020023-3b8f8df/integrated/R1-23020023-3b8f8df33c27e7d21d5dcb56b91b77c261902b76.log)),
  cả 50/50 lượt đều sạch dữ liệu dở và vẫn giữ nguyên 20 bản ghi audit của `NoFaceDetected` và
  `UnmatchedFace` có `record_id`.

## 6. Giới hạn của phép đo

- Notebook Kaggle chạy trực tiếp một worker Uvicorn với SQLite, chưa đo lại trên cụm Docker Compose
  và PostgreSQL.
- Bộ 1.000 profile của `E3` và `probe` được sinh ngẫu nhiên theo seed `23020023` để đo chi phí đọc
  và nhân ma trận; nó chưa đánh giá độ chính xác nhận diện (FAR/FRR) trên tập ảnh người thật.
- Client bắn tải chạy trên cùng máy ảo với server (`127.0.0.1`), nên ở mức 8 luồng cả hai phía cùng
  cạnh tranh 4 vCPU.
- Các phép tính phần trăm trong CSV dùng công thức `100 × (A − B) / A` cho độ trễ và `100 × (B − A) / A`
  cho throughput; `p95` tính theo nearest-rank bao gồm cả request lỗi nếu có.

## 7. Chạy lại

Mở [kaggle-23020023.ipynb](benchmark/phase2/kaggle-23020023.ipynb) trên Kaggle (Accelerator tắt,
Internet bật) và chạy lần lượt các cell để tái lập toàn bộ lượt đo bằng [scripts/phase2_bench.py](../scripts/phase2_bench.py).

Để kiểm tra nhanh trên máy thường trước khi chạy Kaggle:

```bash
uv sync --python 3.12 --frozen --extra dev
export JWT_SECRET="$(uv run python -c 'import secrets; print(secrets.token_hex(32))')"
uv run ruff check . && uv run ruff format --check . && uv run lint-imports
uv run pytest -q -m "not real_model"
PHASE2_R1=1 uv run python -m unittest tests.unit.test_phase2_bench.TransactionTests -v
```
