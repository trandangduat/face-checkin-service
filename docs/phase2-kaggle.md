# Đánh giá Pha 2: Kaggle CPU

Notebook: [kaggle-23020023.ipynb](benchmark/phase2/kaggle-23020023.ipynb).
Số liệu gốc: [kaggle-23020023-3b8f8df](benchmark/phase2/kaggle-23020023-3b8f8df/), gồm
[bảng A vs B](benchmark/phase2/kaggle-23020023-3b8f8df/integrated/AB-23020023-247db09-3b8f8df.csv),
[A vs Thành](benchmark/phase2/kaggle-23020023-3b8f8df/Thanh/AB-23020023-247db09-7648849.csv),
[A vs Sơn](benchmark/phase2/kaggle-23020023-3b8f8df/Son/AB-23020023-247db09-9c7618b.csv) và
[freeze.json](benchmark/phase2/kaggle-23020023-3b8f8df/freeze.json).

## 1. Tóm tắt

Lượt đo đối chứng chạy trong cùng một phiên Kaggle CPU, so sánh bản gốc A ở commit 247db09 với
bản tích hợp B ở commit 3b8f8df trên cùng snapshot SQLite tạo từ A. Mỗi cặp đo chạy luân phiên
3 lần theo thứ tự A–B, B–A, A–B để giảm sai lệch do máy ảo.

- Ở mức 4 request đồng thời, đường check-in giảm độ trễ p95 từ **706,78 ms** xuống **249,03 ms**,
  tức giảm 64,76%. Throughput tăng từ 7,41 lên 22,55 req/s và RAM đỉnh giảm từ 1.011.400 xuống
  524.012 KiB.
- Với 1.000 profile có một nửa khác model, thời gian đọc và so khớp giảm từ 78,55 ms xuống
  20,85 ms, tức giảm 73,45%. Khi cả 1.000 profile cùng model hoặc khi gọi API đọc lịch sử, tốc độ
  gần như giữ nguyên.
- Ở bài kiểm tra rollback qua 50 lượt có lỗi, bản A để sót dữ liệu ghi dở ở 10/10 lượt lỗi
  nghiệp vụ sau flush, còn bản B sạch toàn bộ 50/50 lượt. Tất cả 121 dòng chỉ số của cặp A–B đều
  qua kiểm tra đầu ra.

## 2. Điều kiện đo

| Hạng mục | Giá trị |
|---|---|
| Máy Kaggle | Intel Xeon 2.20 GHz, 4 vCPU, RAM 31,3 GiB, không bật GPU |
| Hệ điều hành và Python | Linux 6.18.55, glibc 2.39, Python 3.12.3, SQLite 3.45.1 |
| Thư viện chính | numpy 2.2.6, insightface 2.0, onnxruntime 1.23.2 CPU, uvicorn 0.53.0 |
| Bản gốc A | 247db09d98f4cedcc9ad22fdbd112ba328324aa9 |
| Bản tích hợp B | 3b8f8df33c27e7d21d5dcb56b91b77c261902b76 |
| Các nhánh đo riêng | Inference 7648849, lọc SQL 9c7618b, runner 4930c43 |
| Server | Uvicorn 1 worker trên 127.0.0.1, mỗi ô đo dùng một bản sao snapshot SQLite riêng |
| Số luồng thư viện | OMP_NUM_THREADS=1, OPENBLAS_NUM_THREADS=1, MKL_NUM_THREADS=1 |
| Warm-up và khoảng nghỉ | 5 request warm-up không tính vào số liệu, nghỉ 2 giây trước khi đo, timeout 60 giây |

RAM đỉnh của các ô HTTP lấy theo VmRSS cao nhất đo mỗi 50 ms. Riêng hai phép đo M1 và probe chạy
ở tiến trình riêng và ghi VmHWM, trong đó probe gallery không nạp ONNX để tránh cộng nhầm bộ nhớ
của model vào phần đọc database.

## 3. Đường check-in và embedder

Các giá trị trong bảng là trung vị của 3 lượt đo; khoảng min–max từng lượt lưu trong file CSV gốc.

| Kịch bản | Luồng | Bản A (ms) | Bản B (ms) | Thay đổi |
|---|---:|---:|---:|---:|
| Check-in p95 | 1 | 231,19 | 64,42 | −72,13% |
| Check-in p95 | 2 | 332,87 | 113,94 | −65,77% |
| Check-in p95 | 4 | 706,78 | 249,03 | −64,76% |
| Check-in p95 | 8 | 1.193,87 | 562,41 | −52,89% |
| Embed nóng M1 p95 | 1 | 224,59 | 53,94 | −75,98% |
| Nạp model lần đầu M1 | 1 | 962,34 | 988,85 | +2,76% |

Ở mức 1 luồng, throughput check-in tăng từ 4,83 lên 16,28 req/s. Ở mức 4 luồng, throughput tăng từ
7,41 lên 22,55 req/s và RAM đỉnh của server giảm từ 1.011.400 xuống 524.012 KiB, tức giảm 48,19%.

Trước khi sửa, FaceAnalysis nạp cả 5 module của buffalo_s dù API chỉ cần detection và recognition.
Bỏ 3 module landmark 68 điểm, landmark 106 điểm và giới tính/tuổi giúp thời gian embed nóng giảm
75,98% mà vẫn giữ nguyên vector 512 chiều. Thời gian nạp model lần đầu tăng nhẹ 26,51 ms, tức
+2,76%, nhưng chỉ chạy một lần lúc bật server nên không ảnh hưởng đến request điểm danh.

## 4. So khớp 1.000 profile và đường đọc

| Kịch bản | Luồng | Bản A (ms) | Bản B (ms) | Thay đổi |
|---|---:|---:|---:|---:|
| Probe 1.000 profile hỗn hợp, p95 | 1 | 78,55 | 20,85 | −73,45% |
| Probe 1.000 profile thuần, p95 | 1 | 86,61 | 85,85 | −0,87% |
| Check-in 1.000 profile hỗn hợp, p95 | 1 | 266,33 | 88,72 | −66,69% |
| Check-in 1.000 profile hỗn hợp, p95 | 4 | 897,27 | 445,23 | −50,38% |
| Check-in 1.000 profile thuần, p95 | 1 | 260,07 | 153,75 | −40,88% |
| Check-in 1.000 profile thuần, p95 | 4 | 932,05 | 796,24 | −14,57% |
| Đọc lịch sử, p95 | 1 | 8,03 | 8,08 | +0,64% |
| Đọc lịch sử, p95 | 2 | 15,57 | 15,58 | +0,07% |
| Đọc lịch sử, p95 | 4 | 48,70 | 48,68 | −0,05% |
| Đọc lịch sử, p95 | 8 | 130,41 | 131,25 | +0,64% |

Khi gallery có 500 profile khác model hoặc khác số chiều, lọc model_name và embedding_dim ngay
trong SQL giúp probe hỗn hợp giảm 73,45% độ trễ và tăng throughput từ 30,77 lên 46,72 req/s. Khi
cả 1.000 profile cùng model, DB vẫn phải trả về toàn bộ 1.000 BLOB nên chi phí đọc và so khớp giữ
nguyên ở mức 85,85 ms; phần giảm độ trễ ở bài đo check-in toàn luồng chủ yếu đến từ bước inference
nhanh hơn.

Đường đọc lịch sử giữ nguyên hiệu năng ở cả 4 mức tải đồng thời, với sai khác dưới 1%. Ở mức 4
luồng, throughput là 101,88 req/s trên A và 100,94 req/s trên B.

## 5. Đóng góp từng nhánh và kiểm tra rollback

Mỗi thay đổi cũng được đo tách riêng với bản gốc 247db09 trong cùng phiên Kaggle để xác nhận phần
đóng góp:

- Nhánh inference 7648849: M1 embed nóng giảm 76,43% từ 228,28 xuống 53,81 ms; check-in 4 luồng
  giảm 66,88% từ 740,86 xuống 245,41 ms; probe hỗn hợp hầu như không đổi ở mức +0,50%.
- Nhánh lọc SQL 9c7618b: probe hỗn hợp giảm 74,30% từ 78,76 xuống 20,24 ms; probe thuần dao động
  +1,27% từ 85,60 lên 86,69 ms; check-in 4 luồng nằm trong dải nhiễu 658–725 ms.
- Nhánh transaction 3b8f8df với bài kiểm tra R1: trên bản gốc A tại [log R1 của A](benchmark/phase2/kaggle-23020023-3b8f8df/integrated/R1-23020023-247db09d98f4cedcc9ad22fdbd112ba328324aa9.log),
  40 lượt lỗi empty, unmatched, invalid và system đạt, nhưng 10/10 lượt lỗi business sau flush để
  lại bản ghi unmatched dở vì get_session commit mọi DomainError. Trên bản B tại [log R1 của B](benchmark/phase2/kaggle-23020023-3b8f8df/integrated/R1-23020023-3b8f8df33c27e7d21d5dcb56b91b77c261902b76.log),
  toàn bộ 50/50 lượt sạch dữ liệu dở và vẫn lưu đủ 20 bản ghi audit của hai nhánh NoFaceDetected và
  UnmatchedFace có record_id.

## 6. Giới hạn của phép đo

- Notebook Kaggle chạy trực tiếp một worker Uvicorn với SQLite, chưa đo lại trên Docker Compose
  và PostgreSQL.
- Bộ 1.000 profile được sinh ngẫu nhiên theo seed 23020023 để đo chi phí đọc và nhân ma trận, chưa
  dùng để đánh giá độ chính xác nhận diện trên ảnh người thật.
- Client bắn tải chạy cùng máy ảo với server qua 127.0.0.1, nên ở mức 8 luồng cả hai phía cùng
  cạnh tranh 4 vCPU.
- Trong CSV, phần trăm giảm độ trễ tính theo công thức 100 × (A − B) / A, phần trăm tăng
  throughput tính theo 100 × (B − A) / A, và các phân vị tính theo nearest-rank gồm cả request lỗi
  nếu có.

## 7. Chạy lại

Mở [kaggle-23020023.ipynb](benchmark/phase2/kaggle-23020023.ipynb) trên Kaggle với Accelerator tắt
và Internet bật, chạy lần lượt các cell để tái lập toàn bộ lượt đo bằng [scripts/phase2_bench.py](../scripts/phase2_bench.py).

Để kiểm tra nhanh trên máy thường trước khi chạy Kaggle:

```bash
uv sync --python 3.12 --frozen --extra dev
export JWT_SECRET="$(uv run python -c 'import secrets; print(secrets.token_hex(32))')"
uv run ruff check . && uv run ruff format --check . && uv run lint-imports
uv run pytest -q -m "not real_model"
PHASE2_R1=1 uv run python -m unittest tests.unit.test_phase2_bench.TransactionTests -v
```
