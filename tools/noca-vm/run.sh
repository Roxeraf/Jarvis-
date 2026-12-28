#!/bin/bash
# Start the disposable test machine. All changes are thrown away when it stops.
#
#   tools/noca-vm/run.sh <folder> [first local port, default 18000]
#
# The machine cannot open connections to the outside (restrict=on). Its three controllers can be reached
# only through the loopback address of this computer.
set -euo pipefail
cd "$1"; port=${2:-18000}
accel=tcg,thread=multi; cpu=max
[ -w /dev/kvm ] && accel=kvm && cpu=host
net="user,id=n,restrict=on"
for i in 0 1 2; do net+=",hostfwd=tcp:127.0.0.1:$((port + i))-:$((8000 + i))"; done
exec qemu-system-x86_64 -name jarvis-noca-test -machine q35 -accel "$accel" -cpu "$cpu" -smp 4 -m 4096 \
  -drive file=target.qcow2,if=virtio,snapshot=on -netdev "$net" -device virtio-net-pci,netdev=n,romfile= \
  -display none -vga std -serial file:console.log -monitor none
