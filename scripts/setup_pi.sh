#!/usr/bin/env bash
# ============================================================
# Raspberry Pi Setup Script for Trading Bot
# Run once as the 'pi' user: bash scripts/setup_pi.sh
# ============================================================
set -e

INSTALL_DIR="/home/pi/TradingBot"
SERVICE_NAME="tradingbot"

echo "=== Trading Bot — Raspberry Pi Setup ==="
echo "Install directory: $INSTALL_DIR"

# 1. System packages
echo "[1/6] Installing system packages..."
sudo apt-get update -qq
sudo apt-get install -y python3 python3-pip python3-venv git

# 2. Create virtualenv
echo "[2/6] Creating Python virtual environment..."
cd "$INSTALL_DIR"
python3 -m venv venv
source venv/bin/activate

# 3. Install Python dependencies
echo "[3/6] Installing Python dependencies (this may take a few minutes on Pi)..."
pip install --upgrade pip wheel
pip install -r requirements.txt

# 4. Create data directories
echo "[4/6] Creating data directories..."
mkdir -p data/logs

# 5. Copy .env if not exists
if [ ! -f .env ]; then
    cp .env.example .env
    echo ""
    echo "*** ACTION REQUIRED ***"
    echo "Edit .env and fill in your API keys: nano .env"
    echo ""
fi

# 6. Install and enable systemd service
echo "[5/6] Installing systemd service..."
sudo cp deploy/tradingbot.service /etc/systemd/system/
# Update WorkingDirectory to actual path
sudo sed -i "s|/home/pi/TradingBot|$INSTALL_DIR|g" /etc/systemd/system/tradingbot.service
sudo systemctl daemon-reload
sudo systemctl enable "$SERVICE_NAME"

# 7. Logrotate
echo "[6/6] Configuring log rotation..."
sudo cp deploy/logrotate.conf /etc/logrotate.d/tradingbot
sudo sed -i "s|/home/pi/TradingBot|$INSTALL_DIR|g" /etc/logrotate.d/tradingbot

echo ""
echo "=== Setup complete! ==="
echo ""
echo "Next steps:"
echo "  1. Edit your API keys:     nano $INSTALL_DIR/.env"
echo "  2. Start in paper mode:    sudo systemctl start tradingbot"
echo "  3. Watch logs:             journalctl -u tradingbot -f"
echo "  4. Check status:           sudo systemctl status tradingbot"
echo ""
echo "The bot will restart automatically on crash or reboot."
echo "Start with TRADING_MODE=paper until you are confident it works!"
