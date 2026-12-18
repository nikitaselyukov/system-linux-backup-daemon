#!/bin/bash
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "Нужны права root: sudo ./uninstall.sh" >&2
    exit 1
fi

systemctl disable --now snapshotd.service 2>/dev/null || true
rm -f /etc/systemd/system/snapshotd.service /usr/local/bin/snapshotctl
rm -rf /usr/local/lib/snapshotd /etc/snapshotd
systemctl daemon-reload

echo "Удалено. Сами резервные копии остались на месте."
