# WaterMeter

Reads a magnetic sensor on a water meter with a Raspberry Pi and uploads the readings to Postgres.

- `readWM/readWaterMeter.py` samples GPIO 23 (physical pin 16) every 10 ms. Each debounced pulse is one litre and is appended as `unixtime m3` to `readWM/wmdata.<unixtime>`. A file is moved to `data/` 5 minutes after its first pulse, whether or not water is still flowing. Every 5 minutes it also writes `readWM/heartbeat`. A lock file stops a second copy from running.
- `processData/uploadData.sh` checks `data/` every minute. When there is a file, or 5 minutes have passed, it runs `processWMdata.py`, which:
  - inserts each file into `water` and `meter.water` in one transaction, and renames it to `wmproc.*` only after the commit. On a database error it exits with code 1 and the file is retried next minute.
  - writes a row to `meter.heartbeat` with the time of the run and the reader's last heartbeat.
- `processData/reprocessWMdata.py [DIR]` re-inserts all files in a directory; existing rows are skipped.
- `bin/correctMeter.sh` sets the counter to the value on the physical meter.

## Database password

**The password is no longer in this repository, and must never be added back: the repository is public.** The password that was committed in earlier versions is still visible in the git history, so treat it as known and change it on the database:

    ALTER ROLE sensor_main PASSWORD '<new password>';

Then put the new password in `~/.pgpass` of user `pi` on the Pi (and of anyone running the scripts elsewhere):

    echo 'postgres:5432:sensordata:sensor_main:<new password>' >> ~/.pgpass
    chmod 600 ~/.pgpass

libpq ignores `~/.pgpass` unless it is mode 600. Host, port, database and user can be overridden with `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`; `PGPASSWORD` also works but is visible to other processes.

## Database tables

`water (ts timestamp, val numeric)` is the original table. Its `ts` is stored in the database session's time zone, which makes the October clock change ambiguous.

`sql/meter_schema.sql` creates the schema `meter` with:

- `meter.water (ts timestamptz, val numeric)`: the same readings as exact UTC instants.
- `meter.heartbeat (source, ts, reader_ts, val)`: one row per uploader run. An old `ts` means the uploader or network is down; a recent `ts` with an old `reader_ts` means the reader is down.

Run it once as a database owner: `psql -d sensordata -f sql/meter_schema.sql`. Until then the uploader writes only `water` and prints a warning. To fill `meter.water` with the history, run `processData/reprocessWMdata.py` on the archived `wmdata.*`/`wmproc.*` files. Set `WM_SCHEMA` to use another schema name.

## Running on the Pi (systemd)

The reader and uploader run as systemd services, `systemd/watermeter-reader.service` and `systemd/watermeter-upload.service`. They restart on failure and log to the journal (`journalctl -u watermeter-reader -f`). The reader waits up to 3 minutes for the clock to synchronise (`bin/waitForClock.sh`), because the B+ has no hardware clock.

Move from screen to systemd in one session, so there is never a moment with two readers or none:

1. `git pull` (or `./git-update.sh`). `bin/watermeter.screenrc` no longer starts the reader and uploader.
2. Create `~/.pgpass` (above).
3. In `screen -r WaterPi`, stop the readWM and uploadData windows: press Ctrl-C, and in the readWM window press it again when it says "Control-C now to exit loop" (within 2 s), otherwise `readWM.sh` restarts the reader. The reader saves its file and checkpoint on exit.
4. `sudo bin/installSystemd.sh`. It refuses to start while an old reader is still running.

`bin/readWM.sh` still works for running the reader by hand.

## Tests

The logic runs without a Pi or a database:

    python3 -m unittest discover tests

`tests/test_readwatermeter.py` checks that the debounce and pulse counting give the same result as the previous script on random noisy signals. The `test/` folder holds old hardware experiments.
