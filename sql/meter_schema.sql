-- Tables the water meter uploader writes besides the original "water" table.
-- Run once as a database owner:  psql -d sensordata -f sql/meter_schema.sql
--
-- meter.water stores the exact instant (timestamptz), so there is no time zone
-- or October-hour ambiguity. Fill its history from the archived files with:
--   processData/reprocessWMdata.py <dir with wmdata.*/wmproc.* files>

CREATE SCHEMA IF NOT EXISTS meter;

CREATE TABLE IF NOT EXISTS meter.water (
    ts  timestamptz PRIMARY KEY,
    val numeric(10,4) NOT NULL          -- cumulative m3, one row per litre
);

-- One row per uploader run (at least every 5 minutes).
-- ts: when the uploader ran. reader_ts/val: the reader's last heartbeat.
-- Uploader alive but reader_ts old => the reader is down.
CREATE TABLE IF NOT EXISTS meter.heartbeat (
    source    text        NOT NULL,
    ts        timestamptz NOT NULL DEFAULT now(),
    reader_ts timestamptz,
    val       numeric(10,4),
    PRIMARY KEY (source, ts)
);

GRANT USAGE ON SCHEMA meter TO sensor_main;
GRANT SELECT, INSERT ON meter.water, meter.heartbeat TO sensor_main;
