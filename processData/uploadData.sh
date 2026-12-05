#!/bin/bash
#
# Uploads finished water meter files to Postgres and sends a heartbeat.
# Runs in an endless loop (systemd: watermeter-upload.service).
#
# The reader closes a file at most 5 minutes after its first pulse. This loop
# checks every minute, and runs the uploader when there is a file or when the
# last run is 5 minutes ago (heartbeat). Python is not started more often than
# that, to keep the single-core B+ free for the sampler.
#
SLEEP=60
HEARTBEAT=300
DATADIR=/home/pi/Programming/WaterMeter/data
UPLOADER=/home/pi/Programming/WaterMeter/processData/processWMdata.py

if [ $(pidof -x uploadData.sh | wc -w) -gt 2 ]; then
    echo "uploadData.sh is already running"
    exit 1
fi

LAST=0
while true; do
    NOW=$(date +%s)
    if compgen -G "${DATADIR}/wmdata.*" > /dev/null || [ $((NOW - LAST)) -ge ${HEARTBEAT} ]; then
        LAST=${NOW}
        if python3 "${UPLOADER}" --dir "${DATADIR}"; then
            echo "[$(date)] upload ok"
        else
            echo "[$(date)] upload FAILED, files kept for the next run"
        fi
    fi
    sleep ${SLEEP}
done
