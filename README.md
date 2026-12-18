# Gold Tracker

## Nguồn hiện được cấu hình
- Vàng Sinh Diễn: https://vangsinhdien.com/
- SJC: https://sjc.com.vn/gia-vang-online
- PNJ: https://www.pnj.com.vn/site/gia-vang
- DOJI: https://giavang.doji.vn/

## Chạy trên Windows
1. Cài Python 3.10 trở lên.
2. Giải nén thư mục.
3. Mở Command Prompt tại thư mục dự án.
4. Chạy:
   python -m venv .venv
   .venv\\Scripts\\activate
   pip install -r requirements.txt
   streamlit run app.py
5. Mở địa chỉ Local URL được hiển thị (thường là http://localhost:8501).

## Lưu ý quan trọng
- Ứng dụng lưu lịch sử vào SQLite file `gold_prices.db`.
- Cập nhật 5 phút/lần trong khi ứng dụng đang chạy.
- Bản đầu tiên đọc được bảng HTML tĩnh của Vàng Sinh Diễn.
- SJC, PNJ và DOJI được thêm sẵn nhưng có thể cần adapter riêng do nội dung được tải bằng JavaScript/iframe/API. Trạng thái nguồn sẽ báo NO_DATA nếu không tìm thấy bảng tĩnh.
- Đây là ứng dụng chạy cục bộ, chưa được đưa lên Internet. Muốn truy cập từ mọi nơi cần triển khai lên máy chủ.
- Hãy tuân thủ điều khoản sử dụng và giới hạn truy cập của từng website. Dữ liệu chỉ mang tính tham khảo.
