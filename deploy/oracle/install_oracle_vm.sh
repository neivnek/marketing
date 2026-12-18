#!/usr/bin/env bash
# One-shot installer for Oracle Cloud Always Free VM (Ubuntu, ARM or x86).
# Usage (on the VM, inside the uploaded folder `deploy/`):  bash oracle/install_oracle_vm.sh
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"

echo "[1/4] Installing Docker..."
if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER" || true
fi

echo "[2/4] Adding 4GB swap (safety for AI models)..."
if ! swapon --show | grep -q swapfile; then
  sudo fallocate -l 4G /swapfile && sudo chmod 600 /swapfile
  sudo mkswap /swapfile && sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

echo "[3/4] Preparing .env..."
[ -f "$HERE/.env" ] || cp "$HERE/.env.example" "$HERE/.env"

echo "[4/4] Building & starting Web Studio + free Cloudflare tunnel (first build takes ~10 min)..."
cd "$HERE"
sudo docker compose up -d --build

echo "Waiting for public URL..."
for i in $(seq 1 30); do
  URL="$(sudo docker logs webstudio_tunnel 2>&1 | grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' | tail -1 || true)"
  [ -n "$URL" ] && break
  sleep 3
done
echo "=========================================="
echo " PUBLIC URL: ${URL:-<not ready - run: sudo docker logs webstudio_tunnel>}"
echo " Runs 24/7, auto-restarts after reboot."
echo " Update code: re-upload folder, then: sudo docker compose up -d --build"
echo " Show URL again: sudo docker logs webstudio_tunnel 2>&1 | grep trycloudflare | tail -1"
echo "=========================================="
