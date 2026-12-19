#!/bin/bash
# hapoalim-fix-r2 ROLLBACK of install-unit.sh: put back the unit file that was there before r2, remove ONLY the two
# drop-ins r2 created (zz-hapoalim-fix-r2.conf, and 50-preserved-local.conf if it carries our marker), then
# daemon-reload. limits.conf / paths.conf / anything else is left alone. Test hooks: SYSTEMD_DIR, UNIT_BACKUP_DIR,
# NO_DAEMON_RELOAD=1.
set -euo pipefail
SD="${SYSTEMD_DIR:-/etc/systemd/system}"
BK="${UNIT_BACKUP_DIR:-/var/lib/hapoalim/unit-backup}"
UNIT=hapoalim-run.service
DROP="$SD/$UNIT.d"
[ -e "$BK/$UNIT.pre-r2" ] || { echo "STOP: no r2 unit backup in $BK (install-unit.sh never ran?)"; exit 1; }
if [ -e "$BK/$UNIT.pre-r2.absent" ]; then rm -f "$SD/$UNIT"; else install -m 0644 "$BK/$UNIT.pre-r2" "$SD/$UNIT"; fi
rm -f "$DROP/zz-hapoalim-fix-r2.conf"
if [ -f "$DROP/50-preserved-local.conf" ] && head -1 "$DROP/50-preserved-local.conf" | grep -q '^# hapoalim-fix-r2 preserved-local'; then
  rm -f "$DROP/50-preserved-local.conf"
fi
if [ -f "$BK/$UNIT.d.pre-r2/paths.conf" ]; then install -m 0644 "$BK/$UNIT.d.pre-r2/paths.conf" "$DROP/paths.conf"; fi
echo "unit restored from the pre-r2 backup; drop-ins now: $(cd "$DROP" && ls -1 *.conf 2>/dev/null | tr '\n' ' ')"
[ "${NO_DAEMON_RELOAD:-0}" = 1 ] || systemctl daemon-reload
