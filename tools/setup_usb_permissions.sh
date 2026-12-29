#!/usr/bin/env bash
# Configure Linux udev rules once so ordinary desktop users can access
# Stouch Collector cameras (UVC / Ego / DECXIN / Sightac) and serial devices
# (UMI ESP32 / STM32 gloves / USB-serial) without running the GUI as root.
set -euo pipefail

RULES_FILE="/etc/udev/rules.d/99-stouch-collector.rules"
TARGET_USER="${1:-${SUDO_USER:-}}"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "请使用管理员权限运行：sudo $0" >&2
  exit 1
fi

if [[ -z "$TARGET_USER" && -n "${PKEXEC_UID:-}" ]]; then
  TARGET_USER="$(getent passwd "$PKEXEC_UID" 2>/dev/null | cut -d: -f1 || true)"
fi

mkdir -p /etc/udev/rules.d
cat >"$RULES_FILE" <<'EOF'
# stouch-collector-udev-version: 1
# Stouch Collector SDK / PC UI USB & serial device permissions.
# Managed by setup_usb_permissions.sh; safe to keep across upgrades.

# Populate ID_USB_INTERFACES for class-based matching (cameras & CDC-ACM serial).
ACTION=="add|change", SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ENV{ID_USB_INTERFACES}=="", IMPORT{builtin}="usb_id"

# 1. All USB serial adapters & CDC-ACM devices (gloves, grippers, future serial sensors)
SUBSYSTEM=="tty", KERNEL=="ttyACM[0-9]*", TAG+="uaccess", MODE="0666"
SUBSYSTEM=="tty", KERNEL=="ttyUSB[0-9]*", TAG+="uaccess", MODE="0666"
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ENV{ID_USB_INTERFACES}=="*:0202??:*", TAG+="uaccess", MODE="0666"

# 2. All standard UVC cameras (future & current USB cameras: V4L2 + libuvc /dev/bus/usb)
SUBSYSTEM=="video4linux", KERNEL=="video[0-9]*", TAG+="uaccess", MODE="0666"
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ENV{ID_USB_INTERFACES}=="*:0e????:*", TAG+="uaccess", MODE="0666"

# 3. Known Stouch Collector vendor/custom USB hardware
# YCTC Ego stereo camera
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="1d6b", ATTR{idProduct}=="0004", TAG+="uaccess", MODE="0666"
# FT602 / Fays USB3 stereo bridge
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="0403", ATTR{idProduct}=="602e", TAG+="uaccess", MODE="0666"
# DECXIN wrist / overhead cameras (vendor 1bcf)
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="1bcf", TAG+="uaccess", MODE="0666"
# Sightac / Sonix tactile cameras
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="0c45", ATTR{idProduct}=="636f", TAG+="uaccess", MODE="0666"
# ESP32-S3 UMI gripper controller
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="303a", ATTR{idProduct}=="1001", TAG+="uaccess", MODE="0666"
# STM32 hand / fingertip sensor
SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", ATTR{idVendor}=="0483", ATTR{idProduct}=="5740", TAG+="uaccess", MODE="0666"
EOF
chmod 0644 "$RULES_FILE"

# Add target desktop user to standard hardware groups (effective on next login;
# udev rules + immediate chmod below make devices usable right now).
if [[ -n "$TARGET_USER" && "$TARGET_USER" != "root" ]] && id "$TARGET_USER" >/dev/null 2>&1; then
  for grp in dialout video plugdev; do
    if getent group "$grp" >/dev/null 2>&1; then
      usermod -aG "$grp" "$TARGET_USER" 2>/dev/null || true
    fi
  done
fi

if command -v udevadm >/dev/null 2>&1; then
  udevadm control --reload-rules || true
  udevadm trigger --subsystem-match=usb --subsystem-match=video4linux --subsystem-match=tty || true
  udevadm settle --timeout=3 2>/dev/null || true
fi

# Immediately grant rw access on already-connected matching device nodes so the
# user does not need to unplug/replug cables or log out.
shopt -s nullglob
for node in /dev/ttyACM[0-9]* /dev/ttyUSB[0-9]* /dev/video[0-9]*; do
  chmod 0666 "$node" 2>/dev/null || true
done
for dev in /sys/bus/usb/devices/[0-9]*-*; do
  [[ -r "$dev/idVendor" && -r "$dev/busnum" && -r "$dev/devnum" ]] || continue
  vid="$(tr '[:upper:]' '[:lower:]' <"$dev/idVendor" 2>/dev/null || true)"
  pid="$(tr '[:upper:]' '[:lower:]' <"$dev/idProduct" 2>/dev/null || true)"
  matched=0
  case "$vid:$pid" in
    1d6b:0004|0403:602e|1bcf:*|0c45:636f|303a:1001|0483:5740) matched=1 ;;
  esac
  if [[ "$matched" -eq 0 ]]; then
    for iface in "$dev"/"${dev##*/}":*/bInterfaceClass; do
      cls="$(tr '[:upper:]' '[:lower:]' <"$iface" 2>/dev/null || true)"
      if [[ "$cls" == "0e" || "$cls" == "02" ]]; then
        matched=1
        break
      fi
    done
  fi
  if [[ "$matched" -eq 1 ]]; then
    raw_bus="$(cat "$dev/busnum" 2>/dev/null || true)"
    raw_num="$(cat "$dev/devnum" 2>/dev/null || true)"
    [[ "$raw_bus" =~ ^[0-9]+$ && "$raw_num" =~ ^[0-9]+$ ]] || continue
    bus="$(printf '%03d' "$((10#$raw_bus))")"
    num="$(printf '%03d' "$((10#$raw_num))")"
    if [[ -c "/dev/bus/usb/$bus/$num" ]]; then
      chmod 0666 "/dev/bus/usb/$bus/$num" 2>/dev/null || true
    fi
  fi
done

echo "[OK] Installed $RULES_FILE and refreshed USB/serial permissions."
