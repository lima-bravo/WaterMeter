#!/bin/bash
#
# Move the water meter from rc.local + screen to systemd. Run on the Pi:
#   sudo bin/installSystemd.sh
#
# Before running: remove the readWM and uploadData windows from the screen
# session (bin/watermeter.screenrc already has them commented out) and stop
# the old ones. Two readers on the same files would corrupt the counter, so
# this script refuses to continue while one is running outside systemd.
#
set -e
HERE="$(cd "$(dirname "$0")/.." && pwd)"

if [ "$(id -u)" -ne 0 ]; then
    echo "Run with sudo"; exit 1
fi
if ! systemctl is-active --quiet watermeter-reader.service \
   && pgrep -f "readWaterMeter.py" > /dev/null; then
    echo "readWaterMeter.py is still running outside systemd. Stop it first:"
    echo "  screen -r WaterPi, Ctrl-C in the readWM and uploadData windows, then close them"
    exit 1
fi
if ! systemctl is-active --quiet watermeter-upload.service \
   && pgrep -f "uploadData.sh" > /dev/null; then
    echo "uploadData.sh is still running outside systemd. Stop it first."
    exit 1
fi
if [ ! -f /home/pi/.pgpass ]; then
    echo "WARNING: /home/pi/.pgpass is missing; uploads will fail until it exists (see README)"
fi

chmod +x "${HERE}"/bin/*.sh "${HERE}"/processData/*.sh
cp "${HERE}"/systemd/watermeter-*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now watermeter-reader.service watermeter-upload.service
systemctl --no-pager status watermeter-reader.service watermeter-upload.service | head -20
echo
echo "Logs: journalctl -u watermeter-reader -f"
