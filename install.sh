#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_UDEV=0

for arg in "$@"; do
  case "$arg" in
    --udev)
      INSTALL_UDEV=1
      ;;
    -h|--help)
      echo "Usage: $0 [--udev]"
      echo "  --udev   Install udev rules to /etc/udev/rules.d/ (requires sudo)"
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 1
      ;;
  esac
done

chmod +x "$SCRIPT_DIR/mifi_widget.py" "$SCRIPT_DIR/mifi_panel.py" "$SCRIPT_DIR/diag_at.py"

mkdir -p "$HOME/.local/bin" "$HOME/.local/share/applications"

ln -sf "$SCRIPT_DIR/mifi_widget.py" "$HOME/.local/bin/lenovo-mifi-widget"
ln -sf "$SCRIPT_DIR/mifi_panel.py" "$HOME/.local/bin/lenovo-mifi-panel"

cat > "$HOME/.local/share/applications/lenovo-mifi-widget.desktop" <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=Lenovo MiFi Radar
Name[zh_CN]=随身网络
Comment=联想紫光展锐 4G 随身 WiFi 信号监控与管理控制台
Exec=$HOME/.local/bin/lenovo-mifi-widget
Icon=$SCRIPT_DIR/icon.svg
Terminal=false
Categories=Network;Monitor;
StartupNotify=true
StartupWMClass=lenovo-mifi-widget
EOF

echo "Installed symlinks:"
echo "  $HOME/.local/bin/lenovo-mifi-widget -> $SCRIPT_DIR/mifi_widget.py"
echo "  $HOME/.local/bin/lenovo-mifi-panel  -> $SCRIPT_DIR/mifi_panel.py"
echo "Installed desktop entry:"
echo "  $HOME/.local/share/applications/lenovo-mifi-widget.desktop"

if [[ "$INSTALL_UDEV" -eq 1 ]]; then
  RULES_SRC="$SCRIPT_DIR/udev/99-lenovo-unisoc-mifi.rules"
  RULES_DST="/etc/udev/rules.d/99-lenovo-unisoc-mifi.rules"
  echo "Installing udev rules to $RULES_DST (requires sudo)..."
  sudo install -m 0644 "$RULES_SRC" "$RULES_DST"
  sudo udevadm control --reload-rules
  sudo udevadm trigger
  echo "udev rules installed and reloaded."
else
  echo ""
  echo "Optional: to enable plug-and-play USB serial telemetry & SPRD DIAG without sudo, run:"
  echo "  \"$SCRIPT_DIR/install.sh\" --udev"
fi
