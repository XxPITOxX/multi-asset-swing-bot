#!/usr/bin/env bash
set -e

echo "============================================================"
echo " CÀI ĐẶT TỰ ĐỘNG MULTI-ASSET SWING BOT TRÊN ORACLE UBUNTU VPS"
echo "============================================================"

# 1. Tạo Swap 1GB (nếu chưa có) để máy Always Free 1GB RAM chạy cực mượt không bao giờ tràn RAM
if [ ! -f /swapfile ]; then
    echo "[1/5] Đang tạo bộ nhớ đệm Swap 1GB cho VPS..."
    sudo fallocate -l 1G /swapfile || sudo dd if=/dev/zero of=/swapfile bs=1M count=1024
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile
    sudo swapon /swapfile
    if ! grep -q '/swapfile' /etc/fstab; then
        echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
    fi
else
    echo "[1/5] Đã có sẵn Swapfile."
fi

# 2. Cài đặt Python, venv, git
echo "[2/5] Đang cài đặt Python3, venv và Git..."
sudo apt-get update -y
sudo apt-get install -y python3 python3-venv python3-pip git curl

# 3. Tải hoặc cập nhật source code từ GitHub
APP_DIR="$HOME/multi-asset-swing-bot"
if [ ! -d "$APP_DIR/.git" ]; then
    echo "[3/5] Đang tải mã nguồn bot từ GitHub..."
    git clone https://github.com/XxPITOxX/multi-asset-swing-bot.git "$APP_DIR"
else
    echo "[3/5] Đang cập nhật mã nguồn mới nhất từ GitHub..."
    git -C "$APP_DIR" pull origin main
fi

cd "$APP_DIR"

# 4. Tạo môi trường ảo Python và cài thư viện
echo "[4/5] Đang cài đặt thư viện Python (ccxt, pandas, python-dotenv)..."
python3 -m venv .venv
./.venv/bin/pip install --upgrade pip
./.venv/bin/pip install -r requirements.txt

if [ ! -f "$APP_DIR/.env" ]; then
    cp "$APP_DIR/.env.example" "$APP_DIR/.env"
    chmod 600 "$APP_DIR/.env"
fi

# 5. Đăng ký dịch vụ chạy ngầm 24/7 với systemd (tự khởi động lại nếu server reboot)
echo "[5/5] Đang cấu hình dịch vụ chạy ngầm systemd (multi-asset-bot)..."
SERVICE_FILE="/etc/systemd/system/multi-asset-bot.service"
CURRENT_USER="$(whoami)"

sudo tee "$SERVICE_FILE" >/dev/null <<EOF
[Unit]
Description=Multi-Asset Swing Trading Bot v2 (Binance Futures)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$CURRENT_USER
WorkingDirectory=$APP_DIR
ExecStart=$APP_DIR/.venv/bin/python $APP_DIR/bot.py
Restart=always
RestartSec=15
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-asset-bot.service multi-user.target
EOF

sudo sed -i 's/WantedBy=multi-asset-bot.service multi-user.target/WantedBy=multi-user.target/' "$SERVICE_FILE"
sudo systemctl daemon-reload
sudo systemctl enable multi-asset-bot

PUBLIC_IP="$(curl -4 -s https://api.ipify.org || echo 'Không đọc được')"

echo ""
echo "============================================================"
echo " HOÀN TẤT CÀI ĐẶT!"
echo " • Địa chỉ Public IPv4 của VPS này (điền vào Binance API):"
echo "   >>> $PUBLIC_IP <<<"
echo ""
echo " • Bước tiếp theo:"
echo "   1. Mở file cấu hình để dán API Key & Secret Key:"
echo "      nano ~/multi-asset-swing-bot/.env"
echo "      (Sửa xong bấm Ctrl+O -> Enter để lưu, Ctrl+X để thoát)"
echo "   2. Kiểm tra kết nối thử:"
echo "      ~/multi-asset-swing-bot/.venv/bin/python ~/multi-asset-swing-bot/bot.py --status"
echo "   3. Bật bot chạy ngầm 24/7 vĩnh viễn (tắt máy tính thoải mái):"
echo "      sudo systemctl restart multi-asset-bot"
echo "   4. Xem log trực tiếp bất cứ lúc nào:"
echo "      journalctl -u multi-asset-bot -f"
echo "============================================================"
