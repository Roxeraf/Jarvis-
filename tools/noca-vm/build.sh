#!/bin/bash
# Build the disposable test machine: Ubuntu 24.04, a small desktop, Chromium and the NOCA controllers.
#
#   sudo tools/noca-vm/build.sh <folder> <verified NOCA folder> <Chromium folder>
#
# <verified NOCA folder> comes from `jarvis noca fetch`. It is never unpacked here from an unchecked file.
# The image has no password, no SSH, no account of a person and no copy of the controller token: only its hash.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
out=$(realpath -m "$1") noca=$(realpath "$2") chromium=$(realpath "$3")
base=https://cloud-images.ubuntu.com/releases/noble/release
image=ubuntu-24.04-server-cloudimg-amd64.img
mkdir -p "$out" && cd "$out"
test -f "$noca/VERIFIED" || { echo "Run \`jarvis noca fetch\` first: $noca was not verified" >&2; exit 1; }
[ "$(head -c4 "$chromium/chrome" | tail -c3)" = ELF ] || { echo "$chromium/chrome is not the browser itself" >&2; exit 1; }
[ -f $image ] || curl -fsSLO $base/$image
curl -fsSL $base/SHA256SUMS | grep " \*$image\$" | sha256sum -c -

umask 077
openssl req -x509 -newkey rsa:3072 -noenc -sha256 -days 30 -keyout key.pem -out ca.pem -subj /CN=noca-test \
  -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1' -addext 'basicConstraints=critical,CA:FALSE' \
  -addext 'extendedKeyUsage=serverAuth' 2>/dev/null
python3 -c 'import secrets; print(secrets.token_urlsafe(32), end="")' > token
umask 022

qemu-img convert -O raw $image disk.raw
qemu-img resize -q -f raw disk.raw 10G
loop=$(losetup -f --show disk.raw)
root=$(mktemp -d)
cleanup() { umount -R "$root" 2>/dev/null || true; losetup -d "$loop" 2>/dev/null || true; rmdir "$root" || true; }
trap cleanup EXIT
growpart "$loop" 1 >/dev/null
offset=$(partx -g -o START -n 1 "$loop" | tr -d ' ') size=$(partx -g -o SECTORS -n 1 "$loop" | tr -d ' ')
losetup -d "$loop"
loop=$(losetup -f --show -o $((offset * 512)) --sizelimit $((size * 512)) disk.raw)
e2fsck -fp "$loop" >/dev/null || true
resize2fs "$loop" >/dev/null 2>&1
mount "$loop" "$root"
for d in dev proc sys; do mount --rbind /$d "$root/$d"; mount --make-rslave "$root/$d"; done
rm -f "$root/etc/resolv.conf"; cp /etc/resolv.conf "$root/etc/resolv.conf"
guest() { chroot "$root" env DEBIAN_FRONTEND=noninteractive "$@"; }
guest apt-get update -qq
guest apt-get purge -y -qq snapd cloud-init openssh-server unattended-upgrades >/dev/null
guest apt-get install -y -qq --no-install-recommends xvfb openbox dbus-x11 at-spi2-core curl lsof x11-utils x11-xserver-utils \
  xterm wmctrl xdotool python3-gi gir1.2-atspi-2.0 libnss3 libatk-bridge2.0-0 libgtk-3-0 libgbm1 libasound2t64 scrot \
  libglib2.0-bin gsettings-desktop-schemas mousepad fonts-dejavu-core >/dev/null
guest useradd -m -s /bin/bash agent
mkdir -p "$root/opt/noca/services" "$root/opt/jarvis-test" "$root/etc/noca" "$root/opt/chromium"
cp -a "$noca/." "$root/opt/noca/services/"
cp -aL "$chromium/." "$root/opt/chromium/"
cp "$here/desk.py" "$here/session.sh" "$root/opt/jarvis-test/" && chmod 755 "$root/opt/jarvis-test/session.sh"
cp "$here/jarvis-test.service" "$root/etc/systemd/system/"
install -m 644 ca.pem "$root/etc/noca/ca.pem" && install -m 600 key.pem "$root/etc/noca/key.pem"
printf 'sha256:%s\n' "$(sha256sum token | cut -d' ' -f1)" > "$root/etc/noca/tokens"
cat > "$root/etc/noca/env" <<ENV
NOCA_SERVICE_AUTH_TOKEN_FILE=/etc/noca/tokens
NOCA_SERVICE_CREDENTIAL_FORMAT=sha256-v1
NOCA_SERVICE_AUTH_PUBLIC_DOCS=false
NOCA_SERVICE_TLS_CERT_FILE=/etc/noca/ca.pem
NOCA_SERVICE_TLS_KEY_FILE=/etc/noca/key.pem
NOCA_SERVICE_TLS_CA_FILE=/etc/noca/ca.pem
BROWSER_EXECUTABLE_PATH=/opt/chromium/chrome
TERMINAL_WORKING_DIRECTORY=/home/agent
ENV
chown -R 0:0 "$root/opt" && guest chown -R agent:agent /opt/noca/services
guest chown agent /etc/noca/key.pem /etc/noca/tokens && chmod 400 "$root/etc/noca/key.pem" "$root/etc/noca/tokens"
printf '[Match]\nName=en*\n[Network]\nDHCP=yes\n' > "$root/etc/systemd/network/10-test.network"
guest systemctl enable -q systemd-networkd jarvis-test.service
guest systemctl mask -q systemd-networkd-wait-online.service apt-daily.timer apt-daily-upgrade.timer
rm -f "$root/etc/resolv.conf" "$root/etc/netplan/"*
cleanup; trap - EXIT
qemu-img convert -O qcow2 disk.raw target.qcow2 && rm -f disk.raw key.pem
chmod 600 target.qcow2 token
echo "Built $out/target.qcow2"
