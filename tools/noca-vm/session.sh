#!/bin/bash
# The desktop of the test machine: one X display, a session bus, a window manager, then NOCA's own runner.
set -eu
export DISPLAY=:1 XAUTHORITY="$HOME/.Xauthority" HOME=/home/agent
touch "$XAUTHORITY"
Xvfb :1 -screen 0 1280x800x24 -nolisten tcp 2>/dev/null &
for _ in $(seq 100); do xdpyinfo >/dev/null 2>&1 && break; sleep 0.5; done
eval "$(dbus-launch --sh-syntax)"
export DBUS_SESSION_BUS_ADDRESS GTK_MODULES=gail:atk-bridge
gsettings set org.gnome.desktop.interface toolkit-accessibility true || true
openbox &
mkdir -p /home/agent/work
echo draft > /home/agent/work/note.txt
mousepad /home/agent/work/note.txt &
python3 /opt/jarvis-test/desk.py /home/agent/work &
cd /opt/noca/services
# NOCA's runner gives Chromium 30 seconds, which is too short without hardware virtualization. It uses a browser
# that already listens, so start the same launcher first and wait longer.
export BROWSER_USER_DATA_DIR=$HOME/.noca-browsers/profile/default
./launch-persistent-chromium.sh --remote-debugging-address=127.0.0.1 --remote-debugging-port=35427 about:blank &
for _ in $(seq 240); do curl -fsS http://127.0.0.1:35427/json/version >/dev/null 2>&1 && break; sleep 1; done
./run_executables.sh
wait
