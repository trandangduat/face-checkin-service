# Đánh giá và kết quả cải tiến Pha 2

Notebook: [Face Check-in Phase 2 Benchmark trên Kaggle](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-benchmark) (bản lưu trong repo: [face-checkin-phase2-benchmark.ipynb](benchmark/phase2/face-checkin-phase2-benchmark.ipynb)).
Số liệu gốc: [kaggle-23020023-3b8f8df](benchmark/phase2/kaggle-23020023-3b8f8df/).

Sau khi tiếp nhận mã nguồn từ Pha 1, nhóm tiến hành đo lại trên cùng cấu hình Kaggle CPU 4 vCPU để xác định nút thắt thực tế, triển khai 3 cải tiến trọng tâm và chạy đối chứng trước/sau trên cùng dữ liệu mẫu.

| Hạng mục kiểm tra | Trước cải tiến | Sau cải tiến | Kết quả |
|---|---:|---:|---|
| Điểm danh (`POST /api/v1/checkins`, 4 luồng), độ trễ `p95` | 706,78 ms | 249,03 ms | Giảm 64,76% |
| Điểm danh (`POST /api/v1/checkins`, 4 luồng), Throughput | 7,41 req/s | 22,55 req/s | Tăng 204,20% |
| Điểm danh (`POST /api/v1/checkins`, 4 luồng), RAM Peak | 1.011.400 KiB | 524.012 KiB | Giảm 48,19% |
| Đọc & so khớp 1.000 hồ sơ hỗn hợp (nửa khác mô hình AI), `p95` | 78,55 ms | 20,85 ms | Giảm 73,45% |
| Tra cứu lịch sử (`GET /api/v1/checkins`, 4 luồng), `p95` | 48,70 ms | 48,68 ms | Giảm 0,05% (giữ nguyên) |
| Kiểm tra toàn vẹn dữ liệu khi phát sinh lỗi (50 lượt) | 10/10 ca ghi dở | 0/50 ca ghi dở | Sạch dữ liệu dở |

## 1. Lý do chọn 3 cải tiến từ đề xuất Pha 1

Trong tài liệu bàn giao [đề xuất cải tiến Pha 2](phase-2-improvements.md), nhóm Pha 1 liệt kê 9 vấn đề (`V01` đến `V09`), đồng thời lưu ý chỉ nên chọn 2 đến 3 cải tiến có mục tiêu đo kiểm rõ ràng thay vì thêm hạ tầng khi chưa có bằng chứng. Dựa trên kết quả đo lại bản gốc, nhóm chốt 3 mục ưu tiên cao (`P1`) có tác động trực tiếp nhất và giữ nguyên 6 mục còn lại.

| Mã | Thuộc tính chất lượng | Quyết định Pha 2 | Lý do |
|---|---|---|---|
| V01 | `P1` · Hiệu năng | Chọn làm | CPU chạm ngưỡng 100% và độ trễ `p95` tăng nhanh khi tăng tải đồng thời; cần giải quyết nút thắt suy luận mô hình AI trên CPU. |
| V02 | `P1` · Khả năng mở rộng | Chọn làm | Hệ thống đang tải toàn bộ hồ sơ khuôn mặt về ứng dụng rồi mới lọc và so khớp; nhóm tối ưu qua 2 bước: lọc ngay tại SQL, sau đó kết hợp cache ma trận trong RAM và composite index mà không phải dựng thêm Redis hay cơ sở dữ liệu vector. |
| V03 | `P1` · Toàn vẹn dữ liệu | Chọn làm | Khi phát sinh lỗi nghiệp vụ khác sau bước ghi tạm, giao dịch database vẫn bị lưu lại và để sót bản ghi dở; sửa được gọn ở tầng xử lý phiên làm việc mà vẫn giữ nguyên API contract. |
| V04 | `P1` · Bảo mật | Giữ nguyên | Xác thực thiết bị kiosk, giới hạn tần suất hay kiểm tra người thật phụ thuộc vào bài toán triển khai phần cứng và sẽ làm thay đổi API công khai hiện tại. |
| V09 | `P1` · Độ chính xác | Giữ nguyên | Đánh giá tỷ lệ nhận sai hoặc bỏ sót cần bộ ảnh người thật có quyền sử dụng, nằm ngoài phạm vi benchmark tải trên Kaggle CPU. |
| V05–V08 | `P2` · Sẵn sàng, Vận hành, Tin cậy, Contract | Hoãn lại | Thuộc nhóm ưu tiên thấp hơn, phù hợp để mở rộng sau khi đã xử lý xong 3 vấn đề cốt lõi ở trên. |

## 2. Cải tiến 1: Giảm tải suy luận khuôn mặt (Hiệu năng · V01)

### Hiện trạng và số đo bản gốc

Trên bản gốc Pha 1, khi tăng số luồng gọi `POST /api/v1/checkins` từ 1 lên 8 trên máy Kaggle 4 vCPU, CPU nhanh chóng bão hòa và độ trễ tăng rất mạnh. Ở mức 1 luồng, độ trễ `p95` là 231,19 ms (Throughput 4,83 req/s, RAM Peak 571.284 KiB). Lên 4 luồng, `p95` tăng thành 706,78 ms (Throughput 7,41 req/s, RAM Peak 1.011.400 KiB). Tới 8 luồng, `p95` lên tới 1.193,87 ms (Throughput 8,37 req/s, RAM Peak 1.295.996 KiB). Khi đo tách riêng bước xử lý ảnh, riêng phần suy luận mô hình AI đã mất 224,59 ms (`p95`) cho mỗi lượt.

### Giới hạn và cách xử lý

Khi khởi tạo bộ nhận diện `FaceAnalysis` với gói mô hình AI `buffalo_s`, thư viện mặc định nạp đầy đủ cả 5 module con:

- `detection`: tìm khung chứa khuôn mặt và 5 điểm mốc cơ bản (hai mắt, mũi, hai khóe miệng).
- `recognition`: căn chỉnh khuôn mặt theo 5 điểm mốc đó và trích xuất vector đặc trưng 512 chiều.
- `landmark_3d_68`: dự đoán 68 điểm mốc 3D trên khuôn mặt.
- `landmark_2d_106`: dự đoán 106 điểm mốc 2D trên khuôn mặt.
- `genderage`: dự đoán giới tính và độ tuổi.

Trong khi đó, nghiệp vụ điểm danh chỉ cần tìm khuôn mặt và trích xuất vector đặc trưng (`detection` và `recognition`). Ba module thừa còn lại vẫn chạy trên từng khuôn mặt mỗi khi có yêu cầu gửi lên, gây tốn CPU và RAM không cần thiết.

Nhóm giữ nguyên gói mô hình AI `buffalo_s`, kích thước đầu vào bộ phát hiện 640×640 và vector 512 chiều để tương thích hoàn toàn với hồ sơ đã đăng ký từ Pha 1, chỉ giới hạn lại 2 module cần thiết ở [app/ml/insightface_embedder.py](../app/ml/insightface_embedder.py#L36-L43):

```python
runtime = FaceAnalysis(
    name=model_name,
    root=model_root,
    allowed_modules=["detection", "recognition"],
    providers=list(providers),
)
```

### Kết quả đo sau cải tiến

Bảng dưới đối chiếu toàn luồng điểm danh `POST /api/v1/checkins` (lấy trung vị qua 3 cặp đo luân phiên):

| Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | Throughput trước (req/s) | Throughput sau (req/s) | Thay đổi Throughput | RAM Peak trước (KiB) | RAM Peak sau (KiB) | Thay đổi RAM Peak |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 231,19 | 64,42 | −72,13% | 4,83 | 16,28 | +237,25% | 571.284 | 308.408 | −46,01% |
| 2 | 332,87 | 113,94 | −65,77% | 6,86 | 21,12 | +207,84% | 790.408 | 472.248 | −40,25% |
| 4 | 706,78 | 249,03 | −64,76% | 7,41 | 22,55 | +204,20% | 1.011.400 | 524.012 | −48,19% |
| 8 | 1.193,87 | 562,41 | −52,89% | 8,37 | 22,79 | +172,31% | 1.295.996 | 734.568 | −43,32% |

Khi đo tách riêng bước xử lý mô hình AI ở mức 1 luồng:

| Công đoạn | Trước cải tiến (ms) | Sau cải tiến (ms) | Thay đổi |
|---|---:|---:|---|
| Trích xuất vector khi mô hình AI đã sẵn sàng (`p95`) | 224,59 | 53,94 | Giảm 75,98% |
| Nạp mô hình AI lần đầu khi khởi động server | 962,34 | 988,85 | Tăng 2,76% (+26,51 ms) |

Ở lượt đo tách riêng nhánh tối ưu suy luận với bản gốc, thời gian trích xuất vector giảm 76,43% (228,28 xuống 53,81 ms) và điểm danh 4 luồng giảm 66,88% (740,86 xuống 245,41 ms), cho thấy hiệu quả đến trực tiếp từ việc bỏ 3 module thừa. Thời gian nạp mô hình AI lúc khởi động tăng nhẹ 26,51 ms (+2,76%), nhưng bước này chỉ chạy một lần duy nhất khi bật server nên không ảnh hưởng đến các lượt điểm danh thực tế.

## 3. Cải tiến 2: Tối ưu truy vấn và so khớp hồ sơ khuôn mặt (Khả năng mở rộng · V02)

### Hiện trạng và số đo bản gốc

Ở bản gốc, mỗi lượt điểm danh hệ thống tải toàn bộ hồ sơ khuôn mặt từ database lên tầng ứng dụng, giải mã hết dữ liệu vector nhị phân rồi mới lọc lấy những hồ sơ được tạo từ cùng mô hình nhận diện (và cùng số chiều vector) để đem đi so khớp. Khi đo trên tập 1.000 hồ sơ với kịch bản hỗn hợp (500 hồ sơ cùng mô hình nhận diện, 500 hồ sơ thuộc mô hình nhận diện khác), riêng bước đọc và so khớp tốn 78,55 ms (`p95`). Nếu cả 1.000 hồ sơ đều dùng cùng một mô hình nhận diện, bước này tốn 86,61 ms (`p95`).

### Bước 1: Lọc hồ sơ tương thích ngay tại database

Việc giải mã toàn bộ vector rồi mới loại bỏ các bản ghi lệch mô hình nhận diện hoặc lệch số chiều vừa tốn CPU vừa tốn bộ nhớ không cần thiết khi số lượng hồ sơ tăng lên hoặc khi hệ thống nâng cấp mô hình AI qua nhiều giai đoạn.

Nhóm bổ sung phương thức truy vấn có điều kiện lọc vào lớp hợp đồng dữ liệu ([app/domain/ports.py](../app/domain/ports.py#L44-L52)), đẩy điều kiện lọc theo tên mô hình nhận diện và số chiều xuống thẳng câu lệnh SQL tại [app/repositories/face_profile_repository.py](../app/repositories/face_profile_repository.py#L38-L47), rồi cập nhật luồng điểm danh sử dụng hàm lọc mới ở [app/services/check_in_service.py](../app/services/check_in_service.py#L45-L48).

Kết quả đo trên Kaggle CPU với tập 1.000 hồ sơ cho cả bước đọc + so khớp tách riêng lẫn toàn luồng điểm danh:

| Kịch bản kiểm tra | Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | Throughput trước (req/s) | Throughput sau (req/s) | Thay đổi Throughput |
|---|---:|---:|---:|---:|---:|---:|---:|
| Đọc & so khớp 1.000 hồ sơ hỗn hợp (nửa khác mô hình AI) | 1 | 78,55 | 20,85 | −73,45% | 30,77 | 46,72 | +51,85% |
| Đọc & so khớp 1.000 hồ sơ cùng mô hình AI | 1 | 86,61 | 85,85 | −0,87% | 24,48 | 25,12 | +2,61% |
| Điểm danh toàn luồng · 1.000 hồ sơ hỗn hợp | 1 | 266,33 | 88,72 | −66,69% | 4,61 | 12,02 | +160,51% |
| Điểm danh toàn luồng · 1.000 hồ sơ hỗn hợp | 4 | 897,27 | 445,23 | −50,38% | 5,90 | 12,60 | +113,72% |
| Điểm danh toàn luồng · 1.000 hồ sơ cùng mô hình AI | 1 | 260,07 | 153,75 | −40,88% | 4,57 | 9,65 | +111,23% |
| Điểm danh toàn luồng · 1.000 hồ sơ cùng mô hình AI | 4 | 932,05 | 796,24 | −14,57% | 5,55 | 7,17 | +29,26% |

Để chắc chắn các thay đổi không ảnh hưởng xấu đến luồng tra cứu dữ liệu, nhóm đo đối chứng thêm API tra cứu lịch sử `GET /api/v1/checkins` (1.000 request mỗi mức):

| Số luồng | `p95` trước (ms) | `p95` sau (ms) | Thay đổi `p95` | Throughput trước (req/s) | Throughput sau (req/s) |
|---:|---:|---:|---:|---:|---:|
| 1 | 8,03 | 8,08 | +0,64% | 131,68 | 133,37 |
| 2 | 15,57 | 15,58 | +0,07% | 149,61 | 149,91 |
| 4 | 48,70 | 48,68 | −0,05% | 101,88 | 100,94 |
| 8 | 130,41 | 131,25 | +0,64% | 70,74 | 70,64 |

Số liệu cho thấy lọc ở SQL giúp giảm 73,45% độ trễ đọc và so khớp trên tập 1.000 hồ sơ hỗn hợp (đo tách riêng nhánh lọc SQL cũng giảm 74,30%). Với tập 1.000 hồ sơ cùng mô hình nhận diện, database vẫn phải trả về đủ 1.000 vector nên bước đọc và so khớp giữ nguyên quanh 85,85 ms (−0,87%); phần nhanh lên ở luồng điểm danh tổng thể lúc này chủ yếu nhờ Cải tiến 1. API tra cứu lịch sử giữ nguyên hiệu năng qua cả 4 mức tải (lệch dưới 1%).

### Bước 2: Cache ma trận trong RAM kết hợp Composite Index

Khi bóc tách sâu chi phí `85,85 ms` của tập 1.000 hồ sơ cùng mô hình nhận diện, nhóm nhận thấy bản thân phép nhân ma trận tìm người giống nhất chỉ tốn chưa tới 1% thời gian (dưới 1 ms); gần 99% thời gian còn lại bị đốt vào việc lặp đi lặp lại khâu truy vấn ORM, giải mã dữ liệu nhị phân và chuẩn hóa lại toàn bộ vector trên mỗi yêu cầu điểm danh.

Để giải quyết triệt để nút thắt này mà vẫn giữ kiến trúc gọn nhẹ (chưa cần thêm Redis hay cơ sở dữ liệu vector), nhóm bổ sung hai lớp tối ưu đi kèm nhau:

1. **Cache ma trận vector trong RAM:** Lưu sẵn ma trận vector đã chuẩn hóa trong bộ nhớ ([entities.py](../app/domain/entities.py), [ports.py](../app/domain/ports.py)). Ở mỗi lượt điểm danh, hệ thống chỉ bắn một truy vấn nhẹ lấy dấu vân tay của tập hồ sơ (số lượng bản ghi, mã định danh lớn nhất và tổng mã định danh); nếu trùng với bản đang giữ trong RAM thì tính thẳng điểm tương đồng, chỉ nạp lại khi có người đăng ký mới hoặc xóa hồ sơ/tài khoản ([face_profile_repository.py](../app/repositories/face_profile_repository.py), [check_in_service.py](../app/services/check_in_service.py)).
2. **Composite Index phủ trên bảng hồ sơ:** Bổ sung chỉ mục tổng hợp theo mô hình nhận diện, số chiều và mã định danh trong [face_profile.py](../app/models/face_profile.py) và file migration [0003_add_face_profile_candidate_index.py](../alembic/versions/0003_add_face_profile_candidate_index.py) (đã kiểm chứng kế hoạch thực thi SQLite dùng trực tiếp covering index, không chạm vào cột vector nhị phân khi kiểm tra dấu vân tay).

Kiểm chứng tự động tính đúng đắn và cơ chế tự hủy cache khi dữ liệu thay đổi tại [test_gallery_cache.py](../tests/api/test_gallery_cache.py). Kết quả đo kiểm chứng trên máy cá nhân (60 lượt đo sau 5 lượt làm nóng; chưa cập nhật vào lượt đo Kaggle trước đó):

| Kịch bản kiểm tra | Không cache (`p50` / `p95`) | Chỉ cache RAM (`p50` / `p95`) | Cache RAM + Index (`p50` / `p95`) | Giảm `p95` tổng cộng |
|---|---:|---:|---:|---:|
| 1.000 hồ sơ hỗn hợp (500 khớp) | 11,92 / 24,79 ms | 6,64 / 8,61 ms | 0,46 / 0,73 ms | −97,1% |
| 1.000 hồ sơ cùng mô hình AI | 24,75 / 44,24 ms | 4,26 / 5,94 ms | 0,63 / 0,85 ms | −98,1% |
| 10.000 hồ sơ cùng mô hình AI | 251,06 / 329,79 ms | 26,49 / 33,55 ms | 2,14 / 2,76 ms | −99,2% |

## 4. Cải tiến 3: Chống ghi dở dữ liệu khi phát sinh lỗi (Toàn vẹn dữ liệu · V03)

### Hiện trạng và kết quả kiểm chứng bản gốc

Theo đặc tả nghiệp vụ, khi điểm danh thất bại do ảnh không có khuôn mặt hoặc không khớp với ai, hệ thống vẫn phải lưu lại một bản ghi lịch sử thất bại. Để làm việc này, cơ chế quản lý phiên làm việc ở bản gốc luôn xác nhận lưu giao dịch database mỗi khi gặp bất kỳ lỗi nghiệp vụ nào. Cách xử lý quá rộng này tạo ra một kẽ hở: nếu một lỗi nghiệp vụ khác không được phép lưu lịch sử (ví dụ ảnh có nhiều khuôn mặt hoặc lỗi trùng dữ liệu) phát sinh sau khi dữ liệu đã được ghi tạm xuống database, bản ghi dở dang đó vẫn bị lưu luôn thay vì hủy bỏ.

Khi kiểm chứng bằng bộ kiểm thử giả lập lỗi gồm 50 lượt độc lập (5 kịch bản, mỗi kịch bản 10 lượt) trên bản gốc, tất cả 10/10 lượt gặp lỗi nghiệp vụ sau khi ghi tạm đều để sót một bản ghi dở dang trong SQLite ([log kiểm chứng bản gốc](benchmark/phase2/kaggle-23020023-3b8f8df/integrated/R1-23020023-247db09d98f4cedcc9ad22fdbd112ba328324aa9.log)).

### Giới hạn và cách xử lý

Nhóm thu hẹp quy tắc xác nhận lưu giao dịch trong [app/api/deps.py](../app/api/deps.py#L44-L78): hệ thống chỉ lưu giao dịch khi yêu cầu thành công, hoặc khi lỗi đúng là trường hợp không có khuôn mặt / không khớp hồ sơ đã tạo sẵn mã bản ghi lịch sử hợp lệ. Mọi lỗi nghiệp vụ khác và lỗi hệ thống đều phải hủy toàn bộ thay đổi chưa hoàn tất (rollback). Quy tắc mới được kiểm chứng tự động bằng bộ test tại [tests/api/test_phase2_audit.py](../tests/api/test_phase2_audit.py).

### Kết quả kiểm chứng sau cải tiến

| Kịch bản kiểm tra (10 lượt mỗi ca) | Bản gốc | Sau cải tiến |
|---|---|---|
| Ảnh không có khuôn mặt (HTTP 422) | 10/10 giữ đủ 1 bản ghi lịch sử | 10/10 giữ đủ 1 bản ghi lịch sử |
| Ảnh không khớp hồ sơ nào (HTTP 404) | 10/10 giữ đủ 1 bản ghi lịch sử | 10/10 giữ đủ 1 bản ghi lịch sử |
| Ảnh rỗng hoặc hỏng (HTTP 400) | 0/10 ghi dở | 0/10 ghi dở |
| Lỗi hệ thống sau khi ghi tạm (HTTP 500) | 0/10 ghi dở | 0/10 ghi dở |
| Lỗi ảnh nhiều khuôn mặt sau khi ghi tạm (HTTP 422) | 10/10 để sót bản ghi dở | 0/10 ghi dở (rollback sạch) |

Lý do chỉ riêng kịch bản cuối cùng để sót dữ liệu dở trên bản gốc:
- Hai kịch bản đầu (không có mặt, không khớp ai) bắt buộc phải lưu 1 bản ghi lịch sử thất bại theo đặc tả.
- Kịch bản ảnh rỗng hoặc hỏng bị chặn ngay ở bước kiểm tra đầu vào, chưa hề ghi gì xuống database.
- Kịch bản lỗi hệ thống (HTTP 500) vốn đã được bản gốc tự động hủy giao dịch.
- Riêng kịch bản giả lập lỗi ảnh chứa nhiều khuôn mặt sau khi ghi tạm thuộc nhóm lỗi nghiệp vụ nhưng theo đặc tả lại không được lưu lịch sử; bản gốc đánh đồng mọi lỗi nghiệp vụ nên đem lưu luôn bản ghi tạm đó.

Toàn bộ 50/50 lượt trên bản sau cải tiến đều đạt chuẩn toàn vẹn dữ liệu và giữ đủ 20 bản ghi lịch sử thất bại bắt buộc ([log kiểm chứng bản sau cải tiến](benchmark/phase2/kaggle-23020023-3b8f8df/integrated/R1-23020023-3b8f8df33c27e7d21d5dcb56b91b77c261902b76.log)).

## 5. Giới hạn phép đo và phụ lục kỹ thuật

### Giới hạn phép đo

Các lượt đo trên Kaggle chạy trực tiếp bằng Uvicorn một worker với SQLite file trên máy ảo đơn lẻ, chưa chạy lại qua Docker Compose và PostgreSQL. Bộ 1.000 hồ sơ được sinh vector ngẫu nhiên theo seed `23020023` chỉ dùng để đo chi phí đọc và nhân ma trận, chưa đánh giá độ chính xác nhận diện trên ảnh người thật. Ngoài ra, tiến trình bắn tải chạy chung máy ảo với server qua `127.0.0.1`, nên ở mức 8 luồng cả hai phía cùng chia sẻ 4 vCPU.

Trong các bảng số liệu, phần trăm giảm độ trễ tính theo `100 × (Trước − Sau) / Trước`, phần trăm tăng Throughput tính theo `100 × (Sau − Trước) / Trước`, và phân vị `p95` tính theo phương pháp nearest-rank.

### Điều kiện đo và mã phiên bản

| Hạng mục | Giá trị |
|---|---|
| Máy Kaggle CPU | Intel Xeon 2.20 GHz, 4 vCPU, RAM 31,3 GiB, không bật GPU |
| Hệ điều hành & runtime | Linux 6.18.55, glibc 2.39, Python 3.12.3, SQLite 3.45.1 |
| Thư viện chính | `numpy` 2.2.6, `insightface` 2.0, `onnxruntime` 1.23.2 CPU, `uvicorn` 0.53.0 |
| Cấu hình server | Uvicorn 1 worker trên `127.0.0.1`; `OMP_NUM_THREADS=1`, `OPENBLAS_NUM_THREADS=1`, `MKL_NUM_THREADS=1` |
| Quy trình đo | Mỗi cấu hình đo chạy warm-up 5 request (không tính vào số liệu), nghỉ 2 giây trước khi đo, timeout 60 giây; lặp 3 cặp luân phiên (Trước–Sau, Sau–Trước, Trước–Sau) trên bản sao SQLite riêng |
| Theo dõi bộ nhớ | RAM Peak các lượt HTTP lấy theo `VmRSS` cao nhất mỗi 50 ms; các lượt đo tách riêng lấy theo `VmHWM` |
| Mã commit đối chứng | Bản gốc: `247db09d98f4cedcc9ad22fdbd112ba328324aa9` · Bản tích hợp: `3b8f8df33c27e7d21d5dcb56b91b77c261902b76` |
| Mã commit đo tách nhánh | Suy luận mô hình AI: `7648849` · Lọc SQL: `9c7618b` · Runner đo: `4930c43` |
| Số liệu CSV gốc | [Bảng tổng hợp Trước vs Sau](benchmark/phase2/kaggle-23020023-3b8f8df/integrated/AB-23020023-247db09-3b8f8df.csv) · [Nhánh suy luận](benchmark/phase2/kaggle-23020023-3b8f8df/Thanh/AB-23020023-247db09-7648849.csv) · [Nhánh lọc SQL](benchmark/phase2/kaggle-23020023-3b8f8df/Son/AB-23020023-247db09-9c7618b.csv) · [Ngưỡng chốt trước khi đo](benchmark/phase2/kaggle-23020023-3b8f8df/freeze.json) |

### Cách chạy lại

Để tái lập toàn bộ lượt đo trên Kaggle CPU, mở [Face Check-in Phase 2 Benchmark trên Kaggle](https://www.kaggle.com/code/duttrnng/face-check-in-phase-2-benchmark) (hoặc nạp [face-checkin-phase2-benchmark.ipynb](benchmark/phase2/face-checkin-phase2-benchmark.ipynb)) với Accelerator tắt và Internet bật, chạy lần lượt các cell để thực thi [scripts/phase2_bench.py](../scripts/phase2_bench.py).

Để kiểm tra nhanh trên máy cá nhân trước khi chạy benchmark:

```bash
uv sync --python 3.12 --frozen --extra dev
export JWT_SECRET="$(uv run python -c 'import secrets; print(secrets.token_hex(32))')"
uv run ruff check . && uv run ruff format --check . && uv run lint-imports
uv run pytest -q -m "not real_model"
PHASE2_R1=1 uv run python -m unittest tests.unit.test_phase2_bench.TransactionTests -v
```
