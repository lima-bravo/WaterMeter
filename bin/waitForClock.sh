#!/bin/bash
#
# Wait until the system clock is synchronised, at most MAX_WAIT seconds.
# The B+ has no hardware clock: until NTP has run, time can be hours off and
# every pulse would get a wrong timestamp. After MAX_WAIT we start anyway,
# because counting with a possibly wrong time beats not counting at all.
#
MAX_WAIT=${1:-180}

synced() {
    [ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" = "yes" ] && return 0
    timedatectl status 2>/dev/null | grep -qi "synchronized: yes"
}

for ((i = 0; i < MAX_WAIT; i += 5)); do
    if synced; then
        echo "Clock synchronised"
        exit 0
    fi
    sleep 5
done
echo "WARNING: clock not synchronised after ${MAX_WAIT} s, starting anyway"
exit 0
