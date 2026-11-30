#!/usr/bin/env bash
# Unmounts the media drive after catfin-drive.service (runs as root). Never lazy: if it is busy, it says so.
# A drive that was pulled mid-copy leaves a dead mount behind; umount clears it.
MNT=/mnt/catfin-usb
if findmnt -n "$MNT" >/dev/null; then
  sync
  umount "$MNT" && echo "unmounted $MNT: the drive can be pulled" || { echo "could not unmount $MNT"; exit 1; }
fi
exit 0
