#!/bin/bash
#
# Uploads finished water meter files to Postgres. Runs in an endless loop
# (started from bin/watermeter.screenrc).
#
# The reader closes a file at most MAX_FILE_SECONDS (5 min) after its first
# pulse, so checking every minute keeps the database within ~6 min of the meter.
# Python only starts when there is a file, to keep CPU free for the sampler.
#
SLEEP=60
DATADIR=/home/pi/Programming/WaterMeter/data
UPLOADER=/home/pi/Programming/WaterMeter/processData/processWMdata.py

if [ $(pidof -x uploadData.sh | wc -w) -gt 2 ]; then
    echo "uploadData.sh is already running"
    exit 1
fi

while true; do
    if compgen -G "${DATADIR}/wmdata.*" > /dev/null; then
        if python3 "${UPLOADER}" --dir "${DATADIR}"; then
            echo "[$(date)] upload ok"
        else
            echo "[$(date)] upload FAILED, files kept for the next run"
        fi
    fi
    sleep ${SLEEP}
done
