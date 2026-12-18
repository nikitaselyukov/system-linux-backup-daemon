#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"

if [[ $EUID -ne 0 ]]; then
    echo "Нужны права root: sudo ./install.sh" >&2
    exit 1
fi

RUN_USER="${SUDO_USER:-root}"
RUN_GROUP="$(id -gn "$RUN_USER")"
RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"
LIB=/usr/local/lib/snapshotd
CONF=/etc/snapshotd/snapshotd.conf
UNITS=/etc/systemd/system

# Старая версия на C++ с таймером
systemctl disable --now snapshotd.timer 2>/dev/null || true
rm -rf "$UNITS/snapshotd.timer" "$UNITS/snapshotd.timer.d"
rm -f /usr/local/bin/snapshot_worker /usr/local/bin/snapshotctl

install -d "$LIB" /etc/snapshotd
install -m 755 snapshotd.py snapshotctl.py "$LIB/"
ln -s "$LIB/snapshotctl.py" /usr/local/bin/snapshotctl

# Существующие настройки не затираем
if [[ ! -f "$CONF" ]]; then
    sed "s|__HOME__|$RUN_HOME|" snapshotd.conf > "$CONF"
fi
chown "root:$RUN_GROUP" "$CONF"
chmod 640 "$CONF"

sed "s|__USER__|$RUN_USER|" snapshotd.service > "$UNITS/snapshotd.service"
chmod 644 "$UNITS/snapshotd.service"
systemctl daemon-reload
systemctl try-restart snapshotd.service

echo "Установлено. Дальше:"
echo "  snapshotctl set source /что/копировать"
echo "  snapshotctl set target /куда/копировать"
echo "  snapshotctl enable"
