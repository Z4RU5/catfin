#!/usr/bin/env bash
# Mounts the media drive read-only at /mnt/catfin-usb for catfin-drive.service (runs as root, before the copy).
# The drive is named by its file-system UUID in /etc/catfin/usb.env (CATFIN_USB_UUID=...), written on the server only.
# ntfs3 (in the kernel) first; if it refuses a drive Windows left "dirty", ntfs-3g read-only when it is installed.
set -euo pipefail
. /etc/catfin/usb.env
MNT=/mnt/catfin-usb
DEV=/dev/disk/by-uuid/$CATFIN_USB_UUID
for i in $(seq 1 20); do [ -e "$DEV" ] && break; sleep 0.5; done
[ -e "$DEV" ] || { echo "the drive $CATFIN_USB_UUID is not there"; exit 1; }
if findmnt -n "$MNT" >/dev/null; then umount "$MNT"; fi
[ -d "$MNT" ] || install -d -m 755 "$MNT"  # (never chmod it while the read-only drive sits on it)
OPTS=ro,nosuid,nodev,noexec,uid=catfin,gid=catfin
if ! mount -t ntfs3 -o "$OPTS" "$DEV" "$MNT" 2>/tmp/catfin-mount.err; then
  if command -v ntfs-3g >/dev/null; then
    mount -t ntfs-3g -o "$OPTS" "$DEV" "$MNT"
  else
    cat /tmp/catfin-mount.err; exit 1
  fi
fi
findmnt -n -o OPTIONS "$MNT" | grep -qw ro || { umount "$MNT"; echo "not read-only: unmounted again"; exit 1; }
echo "mounted $DEV read-only at $MNT"
