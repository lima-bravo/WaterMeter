# WaterMeter

Reads a magnetic sensor on a water meter with a Raspberry Pi and uploads the readings to Postgres.

- `readWM/readWaterMeter.py` samples GPIO 23 (physical pin 16) every 10 ms. Each debounced pulse is one litre and is appended as `unixtime m3` to `readWM/wmdata.<unixtime>`. A file is moved to `data/` 5 minutes after its first pulse, whether or not water is still flowing. Started by `bin/readWM.sh`, which restarts it if it exits.
- `processData/uploadData.sh` checks `data/` every minute and runs `processWMdata.py`, which inserts each file into the `water` table in its own transaction and renames it to `wmproc.*` only after the commit. On a database error it stops and the file is retried next minute.
- `processData/reprocessWMdata.py [DIR]` re-inserts all files in a directory; existing rows are skipped.
- `bin/correctMeter.sh` sets the counter to the value on the physical meter.

Both long-running scripts are started in GNU screen via `bin/watermeter.screenrc`.

## Database password

The uploader no longer contains the password. Put it in `~/.pgpass` of the user running the uploader (mode 600):

    postgres:5432:sensordata:sensor_main:<password>

Host, port, database and user can be overridden with `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`.

## Tests

The logic runs without a Pi or a database:

    python3 -m unittest discover tests

`tests/test_readwatermeter.py` checks that the debounce and pulse counting give the same result as the previous script on random noisy signals. The `test/` folder holds old hardware experiments.
