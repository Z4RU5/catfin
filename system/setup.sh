#!/usr/bin/env bash
# Sets Catfin up on the server, or updates it. Safe to run again: each step checks first and says what it did.
#   sudo bash system/setup.sh [owner-login]     (run by deploy.ps1 from ~/catfin-setup: server/, web/, system/, VERSION)
#
# Code: /opt/catfin (root-owned; the previous copy kept as /opt/catfin.prev). Data: /srv/data/catfin (user catfin).
# Config: /etc/catfin/config.json, written on the first run from the owner's Tailscale login (the argument, or
# CATFIN_OWNER), so it never passes through the repo; later runs keep it. The way in: tailscale serve https :8446 ->
# 127.0.0.1:8098. The USB drive's rule is installed only once /etc/catfin/usb.env names its UUID (CATFIN_USB_UUID=...).
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"  # the setup folder: server/, web/, system/ (this script), VERSION
CODE=/opt/catfin
DATA=/srv/data/catfin
CONF_DIR=/etc/catfin
CONF=$CONF_DIR/config.json
PORT=8098
TS_PORT=8446
OWNER="${1:-${CATFIN_OWNER:-}}"

[ "$(id -u)" = 0 ] || { echo "run it with sudo"; exit 1; }
for d in server web system; do [ -d "$HERE/$d" ] || { echo "$HERE/$d is missing"; exit 1; }; done
mounted="$(findmnt -n -o TARGET --target /srv/data 2>/dev/null || true)"
[ "$mounted" = /srv/data ] || { echo "the data disk is not mounted at /srv/data; nothing was changed"; exit 1; }
command -v ffprobe >/dev/null || { echo "ffmpeg is missing: sudo apt install ffmpeg"; exit 1; }

did=()

# 1. the service user (no login, no home)
if ! id catfin >/dev/null 2>&1; then
  useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin catfin
  did+=("made the user catfin")
fi

# 2. data folders on the data disk
for d in "$DATA" "$DATA/library" "$DATA/books" "$DATA/converted" "$DATA/meta" "$DATA/thumbs" "$DATA/requests" "$DATA/logs"; do
  if [ ! -d "$d" ]; then install -d -o catfin -g catfin -m 750 "$d"; did+=("made $d"); fi
done

# 3. config (kept when it exists)
if [ ! -f "$CONF" ]; then
  [ -n "$OWNER" ] || { echo "the first run needs the owner's Tailscale login: sudo bash $0 you@example.com"; exit 1; }
  install -d -o root -g root -m 755 "$CONF_DIR"
  python3 - "$CONF" "$OWNER" "$PORT" "$DATA" "$(hostname)" <<'PY'
import json, sys
path, owner, port, data, name = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4], sys.argv[5]
with open(path, "w") as f:
    json.dump({"owner_login": owner, "port": port, "data": data, "trusted_uids": [0],
               "usb_mount": "/mnt/catfin-usb", "usb_source": "media", "server_name": name}, f, indent=1)
PY
  chown root:catfin "$CONF"; chmod 640 "$CONF"
  did+=("wrote $CONF")
fi

# 4. code: the new copy beside the old one, then swapped in
changed=0
if ! diff -rq "$HERE/server" "$CODE/server" >/dev/null 2>&1 || ! diff -rq "$HERE/web" "$CODE/web" >/dev/null 2>&1 \
   || ! diff -rq "$HERE/system" "$CODE/system" >/dev/null 2>&1; then
  rm -rf "$CODE.new"
  install -d -o root -g root -m 755 "$CODE.new"
  cp -r "$HERE/server" "$HERE/web" "$HERE/system" "$CODE.new/"
  [ -f "$HERE/VERSION" ] && cp "$HERE/VERSION" "$CODE.new/"
  find "$CODE.new" -name __pycache__ -prune -exec rm -rf {} +
  chown -R root:root "$CODE.new"; chmod -R u=rwX,go=rX "$CODE.new"; chmod 755 "$CODE.new"/system/*.sh
  if [ -d "$CODE" ]; then rm -rf "$CODE.prev"; mv "$CODE" "$CODE.prev"; fi
  mv "$CODE.new" "$CODE"
  did+=("installed $CODE (the previous copy is $CODE.prev)"); changed=1
fi

# 5. units
# the first version's import unit is gone (the drive agent replaced it)
if [ -f /etc/systemd/system/catfin-import.service ]; then
  rm -f /etc/systemd/system/catfin-import.service; did+=("removed the old catfin-import.service"); changed=1
fi
for u in catfin.service catfin-cast.service catfin-drive.service catfin-usb-mount.service catfin-meta.service catfin-meta.timer catfin-meta.path; do
  if ! cmp -s "$CODE/system/$u" "/etc/systemd/system/$u"; then
    install -o root -g root -m 644 "$CODE/system/$u" "/etc/systemd/system/$u"
    did+=("installed /etc/systemd/system/$u"); changed=1
  fi
done
# the cast agent may reach the home network and nothing else: which network that is, is read off this machine
card="$(ip -4 route show default | awk '{ for (i = 1; i < NF; i++) if ($i == "dev") { print $(i + 1); exit } }')"
lan="$(ip -4 route show dev "${card:-none}" scope link 2>/dev/null | awk '$1 ~ /[/]/ { print $1; exit }' || true)"
drop=/etc/systemd/system/catfin-cast.service.d/lan.conf
if [ -z "$lan" ]; then
  echo "no home network found: no Chromecast will be found either, until setup.sh runs again"
elif ! grep -qsFx "IPAddressAllow=$lan" "$drop"; then
  install -d -o root -g root -m 755 "${drop%/*}"
  printf '[Service]\nIPAddressAllow=%s\n' "$lan" > "$drop"
  did+=("the cast agent may reach the home network ($lan)"); changed=1
fi
systemctl daemon-reload
if ! systemctl is-enabled --quiet catfin-cast; then systemctl enable --quiet catfin-cast; did+=("enabled catfin-cast"); fi
if ! systemctl is-active --quiet catfin-cast; then systemctl start catfin-cast; did+=("started catfin-cast")
elif [ "$changed" = 1 ]; then systemctl restart catfin-cast; did+=("restarted catfin-cast"); fi
if ! systemctl is-enabled --quiet catfin; then systemctl enable --quiet catfin; did+=("enabled catfin"); fi
for u in catfin-meta.timer catfin-meta.path; do
  if ! systemctl is-enabled --quiet $u; then systemctl enable --now --quiet $u; did+=("enabled $u"); fi
done
if ! systemctl is-active --quiet catfin; then systemctl start catfin; did+=("started catfin")
elif [ "$changed" = 1 ]; then systemctl restart catfin; did+=("restarted catfin"); fi

# 6. the USB drive's udev rule, once its UUID is known
if [ -f "$CONF_DIR/usb.env" ]; then
  . "$CONF_DIR/usb.env"
  sed "s/@UUID@/$CATFIN_USB_UUID/g" "$CODE/system/99-catfin-usb.rules.template" > /tmp/99-catfin-usb.rules
  if ! cmp -s /tmp/99-catfin-usb.rules /etc/udev/rules.d/99-catfin-usb.rules; then
    install -o root -g root -m 644 /tmp/99-catfin-usb.rules /etc/udev/rules.d/99-catfin-usb.rules
    udevadm control --reload
    did+=("installed the udev rule for the drive $CATFIN_USB_UUID")
  fi
  rm -f /tmp/99-catfin-usb.rules
fi

# 7. the one way in
if ! tailscale serve status 2>/dev/null | grep -q ":$TS_PORT"; then
  tailscale serve --bg --https=$TS_PORT "http://127.0.0.1:$PORT"
  did+=("tailscale serve: https :$TS_PORT -> 127.0.0.1:$PORT")
fi

# 8. checks: it answers root (the uid tailscaled has) with the owner's login, and refuses an ordinary program on
#    the server that sends the same header itself
login="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("owner_login",""))' "$CONF")"
ask() { curl -s -o /dev/null -w '%{http_code}' --max-time 3 -H "Tailscale-User-Login: $login" "http://127.0.0.1:$PORT/api/status" || true; }
root_code=""
for i in $(seq 1 20); do
  root_code="$(ask)"
  [ "$root_code" = 200 ] && break
  sleep 1
done
forged="$(runuser -u nobody -- curl -s -o /dev/null -w '%{http_code}' --max-time 3 -H "Tailscale-User-Login: $login" "http://127.0.0.1:$PORT/api/status" || true)"
echo "Catfin on $(hostname):"
if [ ${#did[@]} -eq 0 ]; then echo "  nothing to do, everything was in place"; else printf '  %s\n' "${did[@]}"; fi
echo "  as root with the owner's login: $root_code (200 is right); as user nobody, forged: $forged (403 is right)"
systemctl is-active catfin | sed 's/^/  service: /'
(systemctl is-active catfin-cast || true) | sed 's/^/  cast agent: /'
echo "  address: https://$(tailscale status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))'):$TS_PORT"
[ "$root_code" = 200 ] && [ "$forged" = 403 ] || { echo "the service does not answer as it should: journalctl -u catfin"; exit 1; }
echo
echo "To undo: sudo tailscale serve --https=$TS_PORT off; sudo systemctl disable --now catfin catfin-cast;"
echo "  sudo rm -r /etc/systemd/system/catfin* /etc/udev/rules.d/99-catfin-usb.rules; sudo rm -r $CODE $CONF_DIR"
echo "  (the library and the database stay in $DATA)"
