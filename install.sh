#!/usr/bin/env bash
# SHRESTH AI (PieBot) — Idempotent Linux Terminal Installer
# Works safely on Ubuntu, Debian, Raspberry Pi OS (PEP 668 compliant via isolated .venv).
#
# Quick Install (Dev / Simulation Mode):
#   curl -fsSL https://raw.githubusercontent.com/kaushalneoin-afk/shresth-ai-robot-car/main/install.sh | bash
#
# Systemd Robot Appliance Install (Raspberry Pi OS):
#   curl -fsSL https://raw.githubusercontent.com/kaushalneoin-afk/shresth-ai-robot-car/main/install.sh | sudo bash -s -- --with-systemd
set -Eeuo pipefail

REPO_URL="${SHRESTH_REPO_URL:-https://github.com/kaushalneoin-afk/shresth-ai-robot-car.git}"
BRANCH="${SHRESTH_BRANCH:-main}"
WITH_SYSTEMD=0
MODE_DEFAULT="dev"

for arg in "$@"; do
  case "$arg" in
    --with-systemd) WITH_SYSTEMD=1 ;;
    --hardware) MODE_DEFAULT="hardware-test" ;;
    -h|--help)
      cat <<'EOF'
SHRESTH AI (PieBot) Linux Installer

Options:
  --with-systemd    Install & enable systemd units (requires root / sudo)
  --hardware        Configure default ROBOT_MODE=hardware-test
  -h, --help        Show this help message
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

if [ "${EUID:-$(id -u)}" -eq 0 ]; then
  INSTALL_DIR="/opt/shresth-ai"
  BIN_DIR="/usr/local/bin"
else
  INSTALL_DIR="${HOME}/.local/share/shresth-ai"
  BIN_DIR="${HOME}/.local/bin"
fi

log()  { printf "\033[1;32m[shresth-ai]\033[0m %s\n" "$1"; }
warn() { printf "\033[1;33m[shresth-ai]\033[0m %s\n" "$1"; }
fail() { printf "\033[1;31m[shresth-ai ERROR]\033[0m %s\n" "$1" >&2; exit 1; }

command -v git >/dev/null 2>&1 || fail "git is required. Install with: sudo apt-get install -y git"
command -v python3 >/dev/null 2>&1 || fail "python3 (>=3.10) is required."

mkdir -p "$(dirname "$INSTALL_DIR")" "$BIN_DIR"

if [ -d "$INSTALL_DIR/.git" ]; then
  log "Updating existing installation at $INSTALL_DIR..."
  git -C "$INSTALL_DIR" fetch --depth 1 origin "$BRANCH"
  git -C "$INSTALL_DIR" checkout -q "$BRANCH"
  git -C "$INSTALL_DIR" reset --hard "origin/$BRANCH"
else
  log "Cloning SHRESTH AI into $INSTALL_DIR..."
  rm -rf "$INSTALL_DIR"
  git clone --depth 1 --branch "$BRANCH" "$REPO_URL" "$INSTALL_DIR"
fi

log "Creating isolated Python virtual environment (PEP 668 safe)..."
python3 -m venv "$INSTALL_DIR/.venv"
"$INSTALL_DIR/.venv/bin/pip" install --upgrade pip wheel >/dev/null
"$INSTALL_DIR/.venv/bin/pip" install -e "$INSTALL_DIR" >/dev/null

ln -sf "$INSTALL_DIR/.venv/bin/shresth" "$BIN_DIR/shresth"
ln -sf "$INSTALL_DIR/.venv/bin/piebot" "$BIN_DIR/piebot"

if [ "$WITH_SYSTEMD" -eq 1 ]; then
  [ "${EUID:-$(id -u)}" -eq 0 ] || fail "--with-systemd requires sudo / root."
  log "Installing systemd service configuration..."
  mkdir -p /etc/shresth-ai
  if [ ! -f /etc/shresth-ai/env ]; then
    cp "$INSTALL_DIR/.env.example" /etc/shresth-ai/env
    sed -i "s/^ROBOT_MODE=.*/ROBOT_MODE=${MODE_DEFAULT}/" /etc/shresth-ai/env
  fi
  if [ -d "$INSTALL_DIR/robot/systemd" ]; then
    cp "$INSTALL_DIR/robot/systemd/"*.service /etc/systemd/system/
    systemctl daemon-reload
    log "Systemd units copied. Review /etc/shresth-ai/env and run: sudo systemctl enable --now shresth-core.service"
  fi
fi

log "Installation complete!"
echo ""
echo "Try SHRESTH AI right now (safe simulated mode):"
echo "  $BIN_DIR/shresth --mode dev env"
echo "  $BIN_DIR/shresth --mode dev diagnose"
echo "  $BIN_DIR/shresth --mode dev demo"
echo "  $BIN_DIR/shresth --mode simulation sim-nav --cycles 60 --json"
if [[ ":$PATH:" != *":$BIN_DIR:"* ]]; then
  warn "Add $BIN_DIR to PATH: export PATH=\"$BIN_DIR:\$PATH\""
fi
