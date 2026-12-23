# Tóm tắt kết quả Benchmark PostgreSQL 16 (Pha 2 · Đợt 2)

## Cấu hình môi trường đo

| Hạng mục | Giá trị |
|---|---|
| PostgreSQL | `PostgreSQL 16.16 (Ubuntu 16.16-0ubuntu0.24.04.1) on x86_64-pc-linux-gnu, compiled by gcc (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0, 64-bit` |
| CPU | `Intel(R) Xeon(R) CPU @ 2.20GHz` (4 vCPU) |
| RAM | `32869160 kB` |
| Bản gốc (A) | `247db09d98f4cedcc9ad22fdbd112ba328324aa9` |
| Bản Pha 2 (B) | `943390a0edbdebcddbada6bd1d61ab72725bb416` |

## 1. Đối chứng A/B lõi trên PostgreSQL 16 (3 cặp luân phiên)

| Kịch bản | Fixture | Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | `p99` trước → sau (ms) | Throughput trước → sau (req/s) | RAM Peak trước → sau (KiB) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| POST /api/v1/checkins | `single` | 1 | 180,26 | 71,98 | −60,07% | 200,60 → 79,69 | 6,06 → 15,79 | 611.400 → 309.296 |
| POST /api/v1/checkins | `single` | 2 | 288,81 | 104,71 | −63,74% | 312,27 → 143,66 | 7,97 → 22,17 | 831.272 → 392.568 |
| POST /api/v1/checkins | `single` | 4 | 650,05 | 218,11 | −66,45% | 787,71 → 225,94 | 8,36 → 24,15 | 974.444 → 533.860 |
| POST /api/v1/checkins | `single` | 8 | 1.087,70 | 446,95 | −58,91% | 1.298,84 → 526,07 | 8,91 → 24,63 | 1.189.892 → 735.028 |
| GET /api/v1/checkins | `history` | 1 | 14,20 | 13,74 | −3,23% | 16,46 → 15,16 | 81,97 → 83,90 | 549.008 → 202.360 |
| GET /api/v1/checkins | `history` | 2 | 21,60 | 22,42 | +3,83% | 24,68 → 25,30 | 108,38 → 104,93 | 783.128 → 201.940 |
| GET /api/v1/checkins | `history` | 4 | 51,60 | 52,04 | +0,85% | 63,72 → 59,39 | 99,09 → 98,85 | 1.129.012 → 208.140 |
| GET /api/v1/checkins | `history` | 8 | 127,82 | 127,18 | −0,50% | 159,82 → 160,83 | 91,95 → 91,22 | 1.289.988 → 206.384 |
| POST /api/v1/checkins (1.000 hồ sơ) | `pure` | 1 | 320,89 | 69,03 | −78,49% | 373,10 → 75,42 | 4,09 → 15,90 | 591.428 → 306.876 |
| POST /api/v1/checkins (1.000 hồ sơ) | `pure` | 4 | 1.042,88 | 227,95 | −78,14% | 1.126,51 → 254,45 | 4,96 → 23,01 | 969.260 → 561.440 |
| POST /api/v1/checkins (1.000 hồ sơ) | `mixed` | 1 | 293,96 | 73,40 | −75,03% | 384,42 → 93,42 | 4,37 → 15,23 | 592.916 → 306.984 |
| POST /api/v1/checkins (1.000 hồ sơ) | `mixed` | 4 | 898,07 | 228,09 | −74,60% | 1.031,50 → 243,03 | 5,77 → 24,01 | 983.916 → 557.580 |

## 2. Kiểm chứng `EXPLAIN (ANALYZE, BUFFERS)` trên PostgreSQL 16

| Fixture | Phiên bản | Kiểu quét | Chỉ mục | Heap Fetches | Shared Hit / Read | Execution Time (ms) |
|---|---|---|---|---:|---:|---:|
| `pure` | `base_0002` | `Seq Scan` | `—` | n/a | 11 / 0 | 0,375 |
| `pure` | `phase2_head` | `Seq Scan` | `—` | n/a | 11 / 0 | 0,375 |
| `mixed` | `base_0002` | `Seq Scan` | `—` | n/a | 11 / 0 | 0,370 |
| `mixed` | `phase2_head` | `Seq Scan` | `—` | n/a | 11 / 0 | 0,248 |

## 3. Tải hỗn hợp & Bulkhead (`V01b`: 8 POST + 4 GET)

Lưu ý: `p95`/`p99` của `POST /api/v1/checkins` chỉ tính trên các phản hồi **HTTP 201 thành công**, tách biệt hoàn toàn với các lượt từ chối nhanh `HTTP 503`.

| Chế độ | `GET` p95 (ms) | `GET` p99 (ms) | `POST` 201-only p95 (ms) | `POST` 201-only p99 (ms) | `POST` 201 Goodput (req/s) | Tỷ lệ `HTTP 503` |
|---|---:|---:|---:|---:|---:|---:|
| `bulkhead_off` | 326,69 | 379,62 | 539,49 | 606,72 | 19,73 | 0,00% |
| `bulkhead_on` | 129,67 | 162,28 | 677,78 | 718,53 | 13,86 | 0,00% |

## 4. Tách phiên DB & Pool nhỏ (`V05`: `DB_POOL_SIZE=2, DB_MAX_OVERFLOW=0`)

| Phiên bản | `GET` p95 (ms) | `GET` p99 (ms) | Lỗi `GET` / Pool Timeout | `POST` 201 p95 (ms) | `GET` có nạp InsightFace? |
|---|---:|---:|---:|---:|---|
| `base` | 210,65 | 275,52 | 0 | 1.017,23 | Có |
| `phase2` | 231,27 | 267,69 | 0 | 362,32 | Không (0 lần) |

## 5. Xác thực thiết bị & Giới hạn tốc độ (`V04`)

| Tác nhân | Tổng request | Mã HTTP thực tế | Tỷ lệ `401` | Tỷ lệ `429` | `p95` (ms) |
|---|---:|---|---:|---:|---:|
| `valid_device` | 10 | `201:10` | 0,00% | 0,00% | 708,53 |
| `revoked_device` | 20 | `401:20` | 100,00% | 0,00% | 13,44 |
| `missing_key` | 10 | `401:10` | 100,00% | 0,00% | 6,83 |
| `bad_key` | 10 | `401:10` | 100,00% | 0,00% | 12,12 |
| `spam_device` | 300 | `201:10, 429:290` | 0,00% | 96,67% | 226,78 |
| `legit_reader` | 100 | `200:100` | 0,00% | 0,00% | 370,56 |
