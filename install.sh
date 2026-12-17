#!/usr/bin/env bash
# One-time setup on the Raspberry Pi. Run from the cloned repo:
#   sudo ./install.sh
# Safe to run again (e.g. after a git pull). If the LED library is already
# installed it is not rebuilt; pass --rebuild to update and rebuild it.
set -euo pipefail

REBUILD=0
[[ "${1:-}" == "--rebuild" ]] && REBUILD=1

if [[ $EUID -ne 0 ]]; then
  echo "Please run with sudo: sudo ./install.sh" >&2
  exit 1
fi

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB_DIR=/opt/rpi-rgb-led-matrix
VENV_DIR=/opt/ledclock-venv
SERVICE=/etc/systemd/system/ledclock.service
OWNER="${SUDO_USER:-root}"
reboot_needed=0

echo "==> Installing build tools"
apt-get update
# python3-pil provides Imaging.h, which the Python bindings compile against.
# fonts-noto-color-emoji: colour emojis for messages sent through the API.
apt-get install -y git python3-venv python3-dev python3-pil cython3 cmake build-essential fonts-noto-color-emoji

if [[ $REBUILD -eq 0 ]] && [[ -x "$VENV_DIR/bin/python" ]] \
   && "$VENV_DIR/bin/python" -c "import rgbmatrix" 2>/dev/null; then
  echo "==> LED library already installed, skipping the build (use --rebuild to force it)"
else
  echo "==> Getting the rpi-rgb-led-matrix library"
  if [[ -d "$LIB_DIR/.git" ]]; then
    git -C "$LIB_DIR" pull --ff-only
  else
    git clone --depth 1 https://github.com/hzeller/rpi-rgb-led-matrix.git "$LIB_DIR"
  fi

  echo "==> Building the Python bindings (takes 10-20 minutes on a Pi 3)"
  [[ -d "$VENV_DIR" ]] || python3 -m venv "$VENV_DIR"
  "$VENV_DIR/bin/pip" install --upgrade pip
  "$VENV_DIR/bin/pip" install "$LIB_DIR"
fi

echo "==> Installing Pillow (draws emojis in messages)"
"$VENV_DIR/bin/pip" install --quiet pillow

echo "==> Turning off onboard audio (it clashes with the matrix timing)"
CONFIG=/boot/firmware/config.txt
[[ -f "$CONFIG" ]] || CONFIG=/boot/config.txt
if grep -q '^dtparam=audio=on' "$CONFIG"; then
  sed -i 's/^dtparam=audio=on/dtparam=audio=off/' "$CONFIG"
  reboot_needed=1
elif ! grep -q '^dtparam=audio=off' "$CONFIG"; then
  echo 'dtparam=audio=off' >> "$CONFIG"
  reboot_needed=1
fi
BLACKLIST=/etc/modprobe.d/blacklist-rgb-matrix.conf
if [[ ! -f "$BLACKLIST" ]]; then
  echo 'blacklist snd_bcm2835' > "$BLACKLIST"
  update-initramfs -u || true
  reboot_needed=1
fi

echo "==> Creating clock.env (your settings, not tracked by git)"
if [[ ! -f "$REPO_DIR/clock.env" ]]; then
  cp "$REPO_DIR/clock.env.example" "$REPO_DIR/clock.env"
  chown "$OWNER": "$REPO_DIR/clock.env"
fi

echo "==> Installing the ledclock service (starts on boot)"
cat > "$SERVICE" <<EOF
[Unit]
Description=LED matrix clock
After=multi-user.target

[Service]
Type=simple
Environment=LEDCLOCK_FONT_DIR=$LIB_DIR/fonts
EnvironmentFile=-$REPO_DIR/clock.env
ExecStart=$VENV_DIR/bin/python $REPO_DIR/clock.py \$CLOCK_ARGS
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable ledclock.service

if [[ $reboot_needed -eq 1 ]] || lsmod | grep -q '^snd_bcm2835'; then
  echo
  echo "Done. Reboot now (sudo reboot); the clock starts by itself afterwards."
else
  systemctl restart ledclock.service
  echo
  echo "Done. The clock is running. Status: systemctl status ledclock"
fi
