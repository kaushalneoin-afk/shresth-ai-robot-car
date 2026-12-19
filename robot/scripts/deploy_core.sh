#!/bin/bash
# SHRESTH AI CORE — Deployment & Migration Script
#
# Deploys the unified SHRESTH AI CORE platform to the Raspberry Pi.
# Replaces independent services (shresth-robot, shresth-vision, shresth-kiosk)
# with a single central supervisor (shresth-core).
#
# Usage: sudo bash scripts/deploy_core.sh [--pi-host <ip>] [--deploy-mode <local|remote>]
#
# Modes:
#   local   - Deploy on the current machine (Raspberry Pi)
#   remote  - Deploy to a remote Pi via SSH

set -euo pipefail

PI_HOST="${PI_HOST:-192.168.1.64}"
PI_USER="${PI_USER:-krptech}"
PI_DIR="${PI_DIR:-/home/krptech/piebot}"
DEPLOY_MODE="${1:-local}"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

log_info()  { echo -e "${GREEN}[INFO]${NC}  $*"; }
log_warn()  { echo -e "${YELLOW}[WARN]${NC}  $*"; }
log_error() { echo -e "${RED}[ERROR]${NC} $*"; }

# ---------------------------------------------------------------------------
# Prerequisites
# ---------------------------------------------------------------------------
check_prerequisites() {
    log_info "Checking prerequisites..."
    if ! command -v python3 &> /dev/null; then
        log_error "python3 not found"
        exit 1
    fi
    if ! command -v systemctl &> /dev/null; then
        log_error "systemctl not found (not on a systemd host)"
        exit 1
    fi
    log_info "Prerequisites OK"
}

# ---------------------------------------------------------------------------
# Copy files to Pi
# ---------------------------------------------------------------------------
copy_files() {
    log_info "Copying SHRESTH AI CORE files to $PI_DIR..."

    # Core supervisor and module files
    scp robot/app/core/supervisor.py       "${PI_USER}@${PI_HOST}:${PI_DIR}/app/core/supervisor.py"
    scp robot/app/core/managed_module.py   "${PI_USER}@${PI_HOST}:${PI_DIR}/app/core/managed_module.py"
    scp robot/app/core/module_registry.py  "${PI_USER}@${PI_HOST}:${PI_DIR}/app/core/module_registry.py"
    scp robot/app/core/module_lifecycle.py "${PI_USER}@${PI_HOST}:${PI_DIR}/app/core/module_lifecycle.py"
    scp robot/app/core/event_bus.py        "${PI_USER}@${PI_HOST}:${PI_DIR}/app/core/event_bus.py"
    scp robot/app/core/__init__.py         "${PI_USER}@${PI_HOST}:${PI_DIR}/app/core/__init__.py"

    # Hardware manager
    scp robot/app/hardware/manager.py      "${PI_USER}@${PI_HOST}:${PI_DIR}/app/hardware/manager.py"

    # Boot splash
    scp robot/app/boot/splash.py           "${PI_USER}@${PI_HOST}:${PI_DIR}/app/boot/splash.py"
    scp robot/app/boot/__init__.py         "${PI_USER}@${PI_HOST}:${PI_DIR}/app/boot/__init__.py"

    # System Control Center UI
    scp robot/app/ui/control_center.py     "${PI_USER}@${PI_HOST}:${PI_DIR}/app/ui/control_center.py"

    # Updated main.py
    scp robot/app/main.py                  "${PI_USER}@${PI_HOST}:${PI_DIR}/app/main.py"

    # Branding assets (logo)
    scp robot/assets/branding/shresth_logo.png "${PI_USER}@${PI_HOST}:${PI_DIR}/robot/assets/branding/shresth_logo.png"

    # Systemd units
    scp robot/systemd/shresth-core.service "${PI_USER}@${PI_HOST}:${PI_DIR}/systemd/shresth-core.service"
    scp robot/systemd/shresth-boot-splash.service "${PI_USER}@${PI_HOST}:${PI_DIR}/systemd/shresth-boot-splash.service"

    # Boot splash script
    scp robot/scripts/shresth-boot-splash.sh "${PI_USER}@${PI_HOST}:${PI_DIR}/scripts/shresth-boot-splash.sh"

    log_info "Files copied successfully"
}

# ---------------------------------------------------------------------------
# Install systemd units on Pi
# ---------------------------------------------------------------------------
install_systemd_units() {
    log_info "Installing systemd units on Pi..."

    ssh "${PI_USER}@${PI_HOST}" << 'SSH_EOF'
        set -e
        PI_DIR="/home/krptech/piebot"

        # Copy systemd units to /etc/systemd/system/
        sudo cp "${PI_DIR}/systemd/shresth-core.service" /etc/systemd/system/
        sudo cp "${PI_DIR}/systemd/shresth-boot-splash.service" /etc/systemd/system/

        # Make boot splash script executable
        sudo chmod +x "${PI_DIR}/scripts/shresth-boot-splash.sh"

        # Reload systemd
        sudo systemctl daemon-reload

        # Disable old independent services (they are replaced by shresth-core)
        sudo systemctl disable shresth-robot.service 2>/dev/null || true
        sudo systemctl disable shresth-vision.service 2>/dev/null || true
        sudo systemctl disable shresth-kiosk.service 2>/dev/null || true
        sudo systemctl stop shresth-robot.service 2>/dev/null || true
        sudo systemctl stop shresth-vision.service 2>/dev/null || true
        sudo systemctl stop shresth-kiosk.service 2>/dev/null || true

        # Enable new unified services
        sudo systemctl enable shresth-boot-splash.service
        sudo systemctl enable shresth-core.service

        log_info "Systemd units installed and enabled"
SSH_EOF
}

# ---------------------------------------------------------------------------
# Configure boot to skip desktop (direct to SHRESTH)
# ---------------------------------------------------------------------------
configure_direct_boot() {
    log_info "Configuring direct-to-SHRESTH boot (no desktop)..."

    ssh "${PI_USER}@${PI_HOST}" << 'SSH_EOF'
        set -e

        # Set default target to multi-user (no graphical desktop)
        sudo systemctl set-default multi-user.target

        # Disable the display manager (lightdm, etc.) to prevent desktop
        sudo systemctl disable lightdm 2>/dev/null || true
        sudo systemctl disable gdm 2>/dev/null || true
        sudo systemctl disable sddm 2>/dev/null || true
        sudo systemctl disable x11vnc 2>/dev/null || true

        # Enable automatic login on tty1 (for the boot splash)
        # Create getty autologin override
        sudo mkdir -p /etc/systemd/system/getty@tty1.service.d/
        cat | sudo tee /etc/systemd/system/getty@tty1.service.d/autologin.conf << 'EOF'
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin krptech --noclear %I $TERM
EOF

        sudo systemctl daemon-reload
        log_info "Direct boot configured (multi-user.target, autologin on tty1)"
SSH_EOF
}

# ---------------------------------------------------------------------------
# Install Plymouth boot splash
# ---------------------------------------------------------------------------
install_plymouth_splash() {
    log_info "Installing Plymouth boot splash..."

    ssh "${PI_USER}@${PI_HOST}" << 'SSH_EOF'
        set -e

        # Install Plymouth if not present
        sudo apt-get update -qq
        sudo apt-get install -y -qq plymouth plymouth-themes 2>/dev/null || true

        # Create SHRESTH Plymouth theme
        PLYMOUTH_DIR="/usr/share/plymouth/themes/shresth"
        sudo mkdir -p "${PLYMOUTH_DIR}"

        # Copy logo to Plymouth theme directory
        sudo cp "/home/krptech/piebot/robot/assets/branding/shresth_logo.png" "${PLYMOUTH_DIR}/shresth_logo.png"

        # Create Plymouth theme script
        cat | sudo tee "${PLYMOUTH_DIR}/shresth.plymouth" << 'EOF'
[Plymouth Theme]
Name=SHRESTH AI
Description=SHRESTH AI Robot Boot Splash
ModuleName=script

[script]
ImageDir=/usr/share/plymouth/themes/shresth
LogoFile=shresth_logo.png
BackgroundColor=0x000000
EOF

        # Create Plymouth script
        cat | sudo tee "${PLYMOUTH_DIR}/shresth.script" << 'EOF'
# SHRESTH AI Plymouth boot splash script
import "plymouth-utils" as plymouth;

var logo = plymouth.image_new("/usr/share/plymouth/themes/shresth/shresth_logo.png");
var screen_width = plymouth.get_screen_width();
var screen_height = plymouth.get_screen_height();

var logo_width = plymouth.image_get_width(logo);
var logo_height = plymouth.image_get_height(logo);

// Center the logo
var x = (screen_width - logo_width) / 2;
var y = (screen_height - logo_height) / 2;

plymouth.image_draw(logo, x, y, 0);

echo("SHRESTH AI boot splash loaded");
EOF

        # Set SHRESTH as the default Plymouth theme
        sudo plymouth-set-default-theme -R shresth 2>/dev/null || true

        log_info "Plymouth boot splash installed"
SSH_EOF
}

# ---------------------------------------------------------------------------
# Configure framebuffer permissions for boot splash
# ---------------------------------------------------------------------------
configure_framebuffer() {
    log_info "Configuring framebuffer permissions..."

    ssh "${PI_USER}@${PI_HOST}" << 'SSH_EOF'
        set -e

        # Add krptech to video group for framebuffer access
        sudo usermod -aG video krptech 2>/dev/null || true
        sudo usermod -aG input krptech 2>/dev/null || true

        # Set framebuffer permissions
        sudo chmod 666 /dev/fb0 2>/dev/null || true

        log_info "Framebuffer permissions configured"
SSH_EOF
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
main() {
    log_info "=== SHRESTH AI CORE Deployment ==="
    log_info "Target: ${PI_USER}@${PI_HOST}:${PI_DIR}"
    log_info "Mode: ${DEPLOY_MODE}"

    check_prerequisites

    if [ "${DEPLOY_MODE}" = "remote" ]; then
        copy_files
    fi

    install_systemd_units
    configure_direct_boot
    configure_framebuffer
    install_plymouth_splash

    log_info "=== Deployment Complete ==="
    log_info "Next steps:"
    log_info "  1. Reboot the Pi: sudo reboot"
    log_info "  2. Verify: ssh ${PI_USER}@${PI_HOST} 'systemctl status shresth-core'"
    log_info "  3. Rollback: sudo systemctl disable shresth-core && sudo systemctl enable shresth-robot shresth-kiosk"
}

main "$@"
