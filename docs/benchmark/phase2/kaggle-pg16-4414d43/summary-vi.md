# Tóm tắt kết quả Benchmark PostgreSQL 16 (Pha 2 · Đợt 2)

## Cấu hình môi trường đo

| Hạng mục | Giá trị |
|---|---|
| PostgreSQL | `PostgreSQL 16.16 (Ubuntu 16.16-0ubuntu0.24.04.1) on x86_64-pc-linux-gnu, compiled by gcc (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0, 64-bit` |
| CPU | `Intel(R) Xeon(R) CPU @ 2.20GHz` (4 vCPU) |
| RAM | `32869168 kB` |
| Bản gốc (A) | `247db09d98f4cedcc9ad22fdbd112ba328324aa9` |
| Bản Pha 2 (B) | `4414d431e023c968dcdbecc17af7b4de2d4d7049` |

## 1. Đối chứng A/B lõi trên PostgreSQL 16 (3 cặp luân phiên)

| Kịch bản | Fixture | Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | `p99` trước → sau (ms) | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| POST /api/v1/checkins | `single` | 1 | 238,12 | 71,10 | −70,14% | 306,99 → 87,67 | 4,67 → 15,47 | 606.328 → 309.992 |
| POST /api/v1/checkins | `single` | 2 | 351,36 | 105,70 | −69,92% | 389,92 → 130,96 | 6,65 → 20,81 | 896.048 → 438.328 |
| POST /api/v1/checkins | `single` | 4 | 713,55 | 239,40 | −66,45% | 898,51 → 307,24 | 6,95 → 21,91 | 932.780 → 546.100 |
| POST /api/v1/checkins | `single` | 8 | 1.198,17 | 467,49 | −60,98% | 1.293,11 → 540,28 | 8,02 → 22,47 | 1.172.028 → 708.672 |
| GET /api/v1/checkins | `history` | 1 | 11,42 | 11,46 | +0,35% | 12,96 → 14,11 | 101,83 → 102,24 | 549.976 → 206.928 |
| GET /api/v1/checkins | `history` | 2 | 18,48 | 18,80 | +1,78% | 20,87 → 21,89 | 126,71 → 127,22 | 782.764 → 202.332 |
| GET /api/v1/checkins | `history` | 4 | 44,11 | 41,44 | −6,05% | 56,15 → 55,01 | 114,72 → 120,43 | 1.125.492 → 208.348 |
| GET /api/v1/checkins | `history` | 8 | 117,49 | 114,60 | −2,46% | 140,48 → 141,61 | 105,68 → 107,01 | 1.298.300 → 212.428 |
| POST /api/v1/checkins (1.000 hồ sơ) | `pure` | 1 | 319,57 | 69,34 | −78,30% | 344,60 → 72,33 | 4,21 → 15,51 | 596.528 → 305.396 |
| POST /api/v1/checkins (1.000 hồ sơ) | `pure` | 4 | 1.098,42 | 240,22 | −78,13% | 1.189,61 → 257,75 | 4,84 → 22,01 | 980.096 → 537.244 |
| POST /api/v1/checkins (1.000 hồ sơ) | `mixed` | 1 | 280,01 | 68,03 | −75,70% | 293,14 → 74,37 | 4,36 → 15,58 | 602.668 → 305.772 |
| POST /api/v1/checkins (1.000 hồ sơ) | `mixed` | 4 | 946,76 | 256,91 | −72,86% | 985,96 → 310,46 | 5,17 → 21,33 | 1.009.888 → 533.316 |

## 2. Kiểm chứng `EXPLAIN (ANALYZE, BUFFERS)` trên PostgreSQL 16

| Fixture | Phiên bản | Kiểu quét | Chỉ mục | Heap Fetches | Shared Hit / Read | Execution Time (ms) |
|---|---|---|---|---:|---:|---:|
| `pure` | `base_0002` | `Seq Scan` | `—` | n/a | 11 / 0 | 0,356 |
| `pure` | `phase2_head` | `Seq Scan` | `—` | n/a | 11 / 0 | 0,248 |
| `mixed` | `base_0002` | `Seq Scan` | `—` | n/a | 11 / 0 | 0,198 |
| `mixed` | `phase2_head` | `Seq Scan` | `—` | n/a | 11 / 0 | 0,215 |

## 3. Tải hỗn hợp & Bulkhead (`V01b`: 8 POST + 4 GET)

Lưu ý: `p95`/`p99` của `POST /api/v1/checkins` chỉ tính trên các phản hồi **HTTP 201 thành công**, tách biệt hoàn toàn với các lượt từ chối nhanh `HTTP 503`.

| Chế độ | `GET` p95 (ms) | `GET` p99 (ms) | `POST` 201-only p95 (ms) | `POST` 201-only p99 (ms) | `POST` 201 Goodput (req/s) | Tỷ lệ `HTTP 503` |
|---|---:|---:|---:|---:|---:|---:|
| `bulkhead_off` | 294,99 | 350,00 | 607,15 | 692,70 | 17,64 | 0,00% |
| `bulkhead_on` | 118,29 | 163,92 | 736,24 | 830,02 | 12,84 | 0,00% |

## 4. Tách phiên DB & Pool nhỏ (`V05`: `DB_POOL_SIZE=2, DB_MAX_OVERFLOW=0`)

| Phiên bản | `GET` p95 (ms) | `GET` p99 (ms) | Lỗi `GET` / Pool Timeout | `POST` 201 p95 (ms) | `GET` có nạp InsightFace? |
|---|---:|---:|---:|---:|---|
| `base` | 198,76 | 230,95 | 0 | 1.152,78 | Có |
| `phase2` | 208,83 | 253,06 | 0 | 423,34 | Không (0 lần) |

## 5. Xác thực thiết bị & Giới hạn tốc độ (`V04`)

| Tác nhân | Tổng request | Mã HTTP thực tế | Tỷ lệ `401` | Tỷ lệ `429` | `p95` (ms) |
|---|---:|---|---:|---:|---:|
| `valid_device` | 10 | `201:10` | 0,00% | 0,00% | 734,33 |
| `revoked_device` | 20 | `401:20` | 100,00% | 0,00% | 11,50 |
| `missing_key` | 10 | `401:10` | 100,00% | 0,00% | 6,81 |
| `bad_key` | 10 | `401:10` | 100,00% | 0,00% | 15,05 |
| `spam_device` | 300 | `201:10, 429:290` | 0,00% | 96,67% | 191,29 |
| `legit_reader` | 100 | `200:100` | 0,00% | 0,00% | 274,24 |
