# Multi-Asset Swing Trading Bot v2 (`BTC`, `ETH`, `XAU`, `TradFi`)

Phiên bản nâng cấp hoàn toàn độc lập dùng cho danh mục **Đa Tài Sản (Multi-Asset)** trên **Binance USD-M Futures**, lấy cảm hứng từ cấu trúc danh mục của `trader Yy` nhưng ưu tiên tối đa sự **an toàn và bảo toàn vốn**.

---

## 1. Những tính năng cốt lõi

1. **Rổ tài sản ưu tiên đa dạng (`WATCHLIST`):**
   - **Crypto chủ lực:** `BTC/USDT:USDT`, `ETH/USDT:USDT`, `SOL/USDT:USDT`
   - **Vàng / Hàng hóa:** `XAU/USDT:USDT`
   - **TradFi Perpetuals (Cổ phiếu & ETF Mỹ trên Binance Futures):** `NVDA`, `SPY`, `QQQ`, `TSLA`, `MU`, `ANT`, `SNSK` *(có thể thêm/bớt trực tiếp trong `.env`)*.

2. **Tự động đọc số dư & Khóa chặt trong Ví USD-M Futures (Không đụng ví khác):**
   - Bot chỉ kết nối tới phân hệ `USD-M Futures` (`defaultType='future'`), **không chứa bất kỳ lệnh chuyển tiền nội bộ (transfer) nào** -> tuyệt đối không bao giờ rút hay đụng tới tài sản ở ví Spot, Funding hay Earn.
   - Tự động kiểm tra số dư USDT hiện có trong ví Futures:
     - Giữ lại **20% ví Futures** làm đệm dự phòng an toàn (`PORTFOLIO_RESERVE_RATIO=0.20`).
     - **80% còn lại** chia đều cho tối đa **3 slot vị thế** (~26.67% ví Futures cho mỗi lệnh).
     - *(Tùy chọn)* Hỗ trợ `FUTURES_BUDGET_CAP_USDT` trong `.env`: để `0` để tự động dùng theo 100% ví Futures hiện có, hoặc điền một con số (ví dụ `150`) nếu muốn giới hạn trần vốn khi test trên tài khoản Demo.

3. **Giới hạn tối đa 3 lệnh & Xếp hạng Điểm Tối Ưu (`0 – 100 Score`):**
   - Không bao giờ mở quá `MAX_CONCURRENT_POSITIONS=3` lệnh cùng một thời điểm.
   - Khi có nhiều mã cùng báo tín hiệu, bot chấm điểm từng mã trên thang **100 điểm** (Sức mạnh xu hướng `1H` 30đ + Độ sắc nét nến `15m` 25đ + Xung lực `MACD/Volume` 20đ + Vị trí `RSI/ATR` 15đ + Độ ưu tiên nhóm tài sản 10đ) và **chỉ chọn các mã có điểm cao nhất (`Score >= 58`)** để lấp vào số slot còn trống.

4. **5 Chốt Lọc Bảo Vệ Vốn & Chốt Lời 2 Giai Đoạn:**
   - Lọc phiên nghỉ/mất thanh khoản + Xu hướng `1H` + Điểm nổ `15m` + Xung lực `MACD` + Chống đu đỉnh/bán đáy `RSI` + **Chốt 5 (Cầu chì ngắt mạch bão biến động `ATR/Range`)**.
   - Đặt sẵn **SL + TP1 (50%) + TP2 (50%)** trực tiếp trên server Binance; tự động **dời SL về Hòa Vốn (+phí)** ngay khi khớp TP1.

---

## 2. Hướng dẫn chạy lệnh

Mở PowerShell tại thư mục `multi-asset-swing-bot`:

### Xem bảng điều khiển ví Futures & Bảng xếp hạng 8 tài sản trực tiếp
```powershell
.\.venv\Scripts\python.exe bot.py --status
```

### Bắn thử 1 lệnh Demo trên bất kỳ tài sản nào (ví dụ `XAU`, `NVDA`, `BTC`)
*(Có khóa an toàn, chỉ chạy được khi `DEMO_MODE=true`)*
```powershell
.\.venv\Scripts\python.exe bot.py --test-order XAU long
.\.venv\Scripts\python.exe bot.py --test-order NVDA short
```

### Đóng nhanh 1 mã hoặc đóng toàn bộ danh mục
```powershell
.\.venv\Scripts\python.exe bot.py --close XAU
.\.venv\Scripts\python.exe bot.py --close-all
```

### Chạy bot tự động quản lý danh mục 24/7
```powershell
.\.venv\Scripts\python.exe bot.py
```
