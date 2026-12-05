#!/bin/bash
#
# Set the water meter counter to the value on the physical meter.
# The reader picks up the file within ~10 s of quiet.
#
read -p "Please input the correct value in m3: [xxxx.yyy] " value
if ! [[ "$value" =~ ^[0-9]+(\.[0-9]{1,3})?$ ]]; then
    echo "Not a valid value: $value"
    exit 1
fi
echo "0 $value" > "$(dirname "$0")/../readWM/wmdata.correct"
echo "Done"
