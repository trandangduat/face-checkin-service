# Đánh giá Pha 2: Kaggle CPU

Notebook tái lập: [kaggle-23020023.ipynb](benchmark/phase2/kaggle-23020023.ipynb).
Số liệu gốc: [kaggle-23020023-3b8f8df](benchmark/phase2/kaggle-23020023-3b8f8df/), kèm
[freeze.json](benchmark/phase2/kaggle-23020023-3b8f8df/freeze.json),
[bảng A vs B](benchmark/phase2/kaggle-23020023-3b8f8df/integrated/AB-23020023-247db09-3b8f8df.csv),
[bảng A vs Thành](benchmark/phase2/kaggle-23020023-3b8f8df/Thanh/AB-23020023-247db09-7648849.csv),
[bảng A vs Sơn](benchmark/phase2/kaggle-23020023-3b8f8df/Son/AB-23020023-247db09-9c7618b.csv) và
[smoke cục bộ](benchmark/phase2/smoke-23020023-b34aaa8/).

## 1. Tóm tắt

Bộ số liệu đối chứng được chạy trong cùng một phiên Kaggle CPU (`session = a1281bb702ea4b06ad3ad2a86ac4b81c`) trên cùng snapshot khởi tạo từ bản gốc `247db09` (`rng = 23020023`), so sánh bản gốc A (`247db09`) với bản tích hợp B (`3b8f8df`) qua 3 cặp luân phiên A–B / B–A / A–B.

- Check-in (`POST /api/v1/checkins`, `E1`, 4 request đồng thời): độ trễ `p95` giảm từ **706,78 ms** xuống **249,03 ms** (**−64,76%**), `success_rps` tăng từ **7,41** lên **22,55 req/s** (**+204,20%**), RAM đỉnh (`VmRSS`) giảm từ **1.011.400 KiB** xuống **524.012 KiB** (**−48,19%**).
- So khớp 1.000 hồ sơ (`probe`, 1 luồng): gallery hỗn hợp (50% khác model) giảm `p95` từ **78,55 ms** xuống **20,85 ms** (**−73,45%**); gallery thuần (cùng model) giữ nguyên (**86,61 → 85,85 ms**, **−0,87%**).
- Tra cứu lịch sử (`GET /api/v1/checkins`, `E2`, 4 request đồng thời): độ trễ `p95` giữ nguyên (**48,70 → 48,68 ms**, **−0,05%**).
- Kiểm tra rollback transaction (`R1`, 50 lượt): bản A để lại dữ liệu ghi dở ở **10/10** lượt nhánh `business` (`MultipleFacesDetected` sau `flush`); bản B đạt **50/50** lượt không ghi dở dữ liệu.
- Toàn bộ **121/121** dòng chỉ số của cặp A–B đều đạt kiểm tra đúng đắn đầu ra (`all_oracles_pass = True`). Thời gian nạp model lần đầu (`M1 cold_init_ms`) tăng nhẹ **+2,76%** (**962,34 → 988,85 ms**).

## 2. Điều kiện đo

| Hạng mục | Giá trị |
|---|---|
| Phiên Kaggle | `a1281bb702ea4b06ad3ad2a86ac4b81c`, accelerator tắt |
| CPU và RAM | `Intel(R) Xeon(R) CPU @ 2.20GHz`, 4 vCPU (`affinity = [0, 1, 2, 3]`, `quota = 400000 100000`), RAM `32869296 kB` (~31,3 GiB) |
| Hệ điều hành và Python | `Linux-6.18.55+-x86_64-with-glibc2.39`, Python `3.12.3`, SQLite `3.45.1` |
| Thư viện chính | `numpy 2.2.6`, `insightface 2.0`, `onnxruntime 1.23.2` (`CPUExecutionProvider`), `uvicorn 0.53.0` |
| Lock SHA-256 | `ddaac31b49e3ee61f888fb44b63e81b5a4cd1a574dc520babd6aea22eb0f085b` |
| Bản gốc A | `247db09d98f4cedcc9ad22fdbd112ba328324aa9` |
| Bản runner đo | `4930c43e9548f8078ef92472a7b2c278a1c52479` |
| Nhánh Thành (inference) | `76488497cb388522e985737d75fcd081fc17ad40` |
| Nhánh Sơn (lọc SQL) | `9c7618bad992d5700bd65c84bb2a3f0c6a5a9ad3` |
| Bản tích hợp B | `3b8f8df33c27e7d21d5dcb56b91b77c261902b76` |
| Server và biến luồng | Uvicorn 1 worker trên `127.0.0.1`, SQLite file riêng từ cùng snapshot cho mỗi ô đo; `OMP_NUM_THREADS=1`, `OPENBLAS_NUM_THREADS=1`, `MKL_NUM_THREADS=1` |
| Warm-up và khoảng nghỉ | 5 request warm-up (không tính vào số liệu), nghỉ 2 giây trước khi đo, timeout 60 giây |

Mỗi ô HTTP khởi động một tiến trình Uvicorn mới từ bản sao sạch của snapshot, đăng nhập xong rồi mới vào warm-up và đo. RAM đỉnh HTTP là `VmRSS` lớn nhất lấy mẫu mỗi 50 ms; các lượt `M1` và `probe` chạy ở tiến trình riêng và ghi `VmHWM` (`M1` gọi `get_embedder()`, còn `probe` gallery không nạp model ONNX).

## 3. Kết quả A (`247db09`) vs B (`3b8f8df`) trên Kaggle CPU

Các số liệu dưới đây là trung vị `[min, max]` qua 3 cặp đo luân phiên A–B / B–A / A–B.

| Ô tải | Chỉ số | A median `[min, max]` | B median `[min, max]` | B − A | Thay đổi | Oracle |
|---|---|---:|---:|---:|---:|---|
| `E1` (`C=1`) | `p95_ms` | 231,19 `[228,56, 232,08]` | 64,42 `[63,41, 65,02]` | −166,77 ms | −72,13% | PASS |
| `E1` (`C=1`) | `success_rps` | 4,83 `[4,77, 4,85]` | 16,28 `[16,26, 16,39]` | +11,45 req/s | +237,25% | PASS |
| `E1` (`C=2`) | `p95_ms` | 332,87 `[325,00, 358,78]` | 113,94 `[101,92, 115,40]` | −218,94 ms | −65,77% | PASS |
| `E1` (`C=4`, chính) | `p95_ms` | 706,78 `[698,13, 736,83]` | 249,03 `[234,88, 257,89]` | −457,75 ms | −64,76% | PASS |
| `E1` (`C=4`, chính) | `success_rps` | 7,41 `[7,34, 7,47]` | 22,55 `[22,34, 22,98]` | +15,14 req/s | +204,20% | PASS |
| `E1` (`C=4`, chính) | `rss_kib` | 1.011.400 `[963k, 1.015k]` | 524.012 `[516k, 573k]` | −487.388 KiB | −48,19% | PASS |
| `E1` (`C=8`) | `p95_ms` | 1.193,87 `[1.168,4, 1.201,3]` | 562,41 `[495,54, 824,27]` | −631,45 ms | −52,89% | PASS |
| `E2` (`C=1`) | `p95_ms` | 8,03 `[7,95, 8,09]` | 8,08 `[8,02, 8,13]` | +0,05 ms | +0,64% | PASS |
| `E2` (`C=2`) | `p95_ms` | 15,57 `[15,56, 16,12]` | 15,58 `[15,13, 15,77]` | +0,01 ms | +0,07% | PASS |
| `E2` (`C=4`, chính) | `p95_ms` | 48,70 `[47,86, 49,52]` | 48,68 `[48,24, 48,79]` | −0,02 ms | −0,05% | PASS |
| `E2` (`C=4`, chính) | `rps` | 101,88 `[101,16, 102,40]` | 100,94 `[100,66, 101,25]` | −0,94 req/s | −0,92% | PASS |
| `E2` (`C=8`) | `p95_ms` | 130,41 `[129,90, 131,26]` | 131,25 `[130,24, 132,34]` | +0,84 ms | +0,64% | PASS |
| `E3 pure` (`C=1`) | `p95_ms` | 260,07 `[251,41, 266,31]` | 153,75 `[149,38, 153,88]` | −106,32 ms | −40,88% | PASS |
| `E3 pure` (`C=4`) | `p95_ms` | 932,05 `[921,33, 993,48]` | 796,24 `[711,22, 804,34]` | −135,80 ms | −14,57% | PASS |
| `E3 mixed` (`C=1`) | `p95_ms` | 266,33 `[257,04, 271,59]` | 88,72 `[84,15, 124,65]` | −177,61 ms | −66,69% | PASS |
| `E3 mixed` (`C=4`) | `p95_ms` | 897,27 `[877,62, 926,05]` | 445,23 `[438,30, 446,03]` | −452,03 ms | −50,38% | PASS |
| `probe mixed` (`C=1`) | `p95_ms` | 78,55 `[77,52, 79,36]` | 20,85 `[20,01, 24,68]` | −57,70 ms | −73,45% | PASS |
| `probe mixed` (`C=1`) | `rps` | 30,77 `[29,72, 31,14]` | 46,72 `[46,20, 47,87]` | +15,95 req/s | +51,85% | PASS |
| `probe pure` (`C=1`) | `p95_ms` | 86,61 `[86,13, 87,10]` | 85,85 `[84,81, 86,96]` | −0,76 ms | −0,87% | PASS |
| `M1` (`C=1`, embed) | `p95_ms` | 224,59 `[222,47, 227,97]` | 53,94 `[53,27, 54,27]` | −170,64 ms | −75,98% | PASS |
| `M1` (`C=1`, embed) | `cold_init_ms` | 962,34 `[952,62, 993,27]` | 988,85 `[981,03, 998,68]` | +26,51 ms | +2,76% | PASS |

Ở mức tải chính `E1 C=4`, độ trễ `p95` giảm 457,75 ms và throughput tăng hơn 3 lần mà không có lỗi HTTP hoặc sai lệch bản ghi check-in. Đường đọc `E2` và gallery 1.000 hồ sơ cùng model (`probe pure`) giữ nguyên mức hiệu năng trước cải tiến. Thời gian khởi tạo nguội `cold_init_ms` ở `M1` tăng nhẹ 26,51 ms (+2,76%) và chỉ xảy ra một lần khi tiến trình server nạp model.

## 4. Quy kết theo nhánh đơn lẻ và kiểm tra R1

Để tách rõ đóng góp của từng thay đổi, mỗi nhánh được đo riêng với cùng bản gốc A (`247db09`) trong cùng phiên Kaggle CPU.

| Nhánh | Số liệu tách riêng | Kết luận |
|---|---|---|
| Inference (`7648849`) | `M1` hot `p95`: `228,28 → 53,81 ms` (−76,43%); `E1 C=4 p95`: `740,86 → 245,41 ms` (−66,88%); `probe mixed`: `78,71 → 79,10 ms` (+0,50%) | Việc chỉ nạp `detection` và `recognition` là nguyên nhân trực tiếp giúp giảm độ trễ `E1` và giảm ~48% RSS của server. |
| Lọc SQL (`9c7618b`) | `probe mixed C=1 p95`: `78,76 → 20,24 ms` (−74,30%); `probe pure C=1 p95`: `85,60 → 86,69 ms` (+1,27%); `E1 C=4 p95`: `661,37 → 687,15 ms` (+3,90%, trong dải nhiễu `658–725 ms`) | Lọc `model_name` và `embedding_dim` trong SQL giảm mạnh chi phí đọc BLOB khi gallery có nhiều model khác nhau mà không làm chậm gallery thuần. |
| Transaction (`3b8f8df`) | [R1 trên A](benchmark/phase2/kaggle-23020023-3b8f8df/integrated/R1-23020023-247db09d98f4cedcc9ad22fdbd112ba328324aa9.log): FAIL 10/10 ở nhánh `business` (`MultipleFacesDetected` sau flush để lại `[(21..30, 'unmatched')]`). [R1 trên B](benchmark/phase2/kaggle-23020023-3b8f8df/integrated/R1-23020023-3b8f8df33c27e7d21d5dcb56b91b77c261902b76.log): PASS 50/50 (10/10 `empty` 422 có 1 audit, 10/10 `unmatched` 404 có 1 audit, 10/10 `invalid` 400 có 0 audit, 10/10 `business` 422 có 0 audit, 10/10 `system` 500 có 0 audit) | Không còn dữ liệu ghi dở sau flush ở các nhánh lỗi không được phép lưu audit, đồng thời giữ nguyên 2 nhánh audit `NoFaceDetected` và `UnmatchedFace` có `record_id`. |

## 5. Nhận xét

- Bỏ 3 module không dùng của `buffalo_s` (`landmark_3d_68`, `landmark_2d_106`, `genderage`) giúp giảm gần 3/4 thời gian embed nóng và giảm gần một nửa RAM thường trú của server mà vẫn giữ nguyên vector 512 chiều và kết quả top-1.
- Lọc hồ sơ ngay ở câu lệnh SQL phát huy tác dụng rõ khi database chứa nhiều hồ sơ khác model hoặc khác số chiều (`probe mixed` giảm 73,45%, `E3 mixed` giảm 50,38–66,69%). Khi toàn bộ 1.000 hồ sơ cùng model (`probe pure`), DB vẫn phải trả về đủ 1.000 BLOB nên chi phí `probe` giữ nguyên; phần giảm ở `E3 pure` chủ yếu đến từ bước inference nhanh hơn.
- Chỉnh `app/api/deps.py::get_session` để phân biệt `NoFaceDetected` / `UnmatchedFace` có `record_id` với các `DomainError` khác loại bỏ được lỗi ghi dở dữ liệu sau `flush()` trên toàn bộ 50 lượt kiểm tra `R1`.

## 6. Giới hạn của phép đo

- **Một worker Uvicorn và SQLite.** Phép đo Kaggle không dùng Docker Compose hay PostgreSQL; kết quả phản ánh cấu hình một worker chạy trực tiếp trong notebook.
- **Gallery 1.000 hồ sơ được tạo tổng hợp.** Dữ liệu nhiễu sinh bằng seed `23020023` để đo chi phí đọc và so khớp vector, chưa dùng để đánh giá độ chính xác nhận diện (FAR/FRR) trên tập ảnh thực tế nhiều người.
- **Client chạy cùng máy.** Client tạo tải chạy trên loopback `127.0.0.1` cùng 4 vCPU với server nên cạnh tranh CPU ở mức đồng thời cao (`C=8`).
- **Tăng nhẹ thời gian khởi tạo nguội.** `M1 cold_init_ms` trên B chậm hơn A khoảng 26,5 ms (+2,76%) và được ghi nhận là kết quả không cải thiện của phép đo.

## 7. Chạy lại và đối chiếu số liệu

Toàn bộ lệnh dựng môi trường, chạy lại cặp đo A/B trên Kaggle CPU và xuất bảng đối chiếu nằm trong [kaggle-23020023.ipynb](benchmark/phase2/kaggle-23020023.ipynb) và script [scripts/phase2_bench.py](../scripts/phase2_bench.py). Trong CSV đối chiếu, phần trăm giảm độ trễ được tính theo `100 × (A − B) / A`, phần trăm tăng throughput theo `100 × (B − A) / A`, và các phân vị `p50`/`p95` dùng nearest-rank sau khi tính cả request lỗi hoặc timeout.

Để kiểm tra nhanh bộ test đơn vị và kịch bản rollback `R1` trên máy local trước khi chạy Kaggle:

```bash
uv sync --python 3.12 --frozen --extra dev
export JWT_SECRET="$(uv run python -c 'import secrets; print(secrets.token_hex(32))')"
uv run ruff check . && uv run ruff format --check . && uv run lint-imports
uv run pytest -q -m "not real_model"
PHASE2_R1=1 uv run python -m unittest tests.unit.test_phase2_bench.TransactionTests -v
```
