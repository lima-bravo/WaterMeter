#!/usr/bin/env python3
#
# Uploads water meter files from the data directory to Postgres.
#
# Each wmdata.<unixtime> file is inserted in its own transaction. Only after
# the commit succeeds is it renamed to wmproc.<unixtime>, so a file is never
# marked done unless its rows are in the database. On any database error the
# script stops with exit code 1 and the file is retried on the next run.
#
# Inserts use ON CONFLICT DO NOTHING, so re-running a file is harmless.
#
# Two destinations, written in the same transaction:
#   water        the original table, ts timestamp (local time of the DB session)
#   meter.water  ts timestamptz: the exact UTC instant, no time zone ambiguity
# meter.water and meter.heartbeat are created by sql/meter_schema.sql. Until
# that has been run, only the original table is written and a warning is shown.
#
# Every run also records a heartbeat in meter.heartbeat: when the uploader ran,
# and the reader's own last heartbeat (readWM/heartbeat), so a monitor can tell
# "no water used" from "reader down" or "uploader down".
#
# Usage:
#   processWMdata.py                 upload new wmdata.* files and rename them
#   processWMdata.py --reprocess DIR re-insert all wm* files in DIR, no renames
#                                    (also backfills meter.water from the archive)
#
# Connection settings come from the standard libpq environment variables
# (PGHOST, PGPORT, PGDATABASE, PGUSER, PGPASSWORD) with the defaults below.
# Keep the password in ~/.pgpass (mode 600) rather than in this file:
#   postgres:5432:sensordata:sensor_main:<password>
#
import argparse
import os
import re
import sys

import psycopg2
from psycopg2 import sql

DEFAULT_DIR = "/home/pi/Programming/WaterMeter/data/"
DEFAULT_HEARTBEAT = "/home/pi/Programming/WaterMeter/readWM/heartbeat"
TABLE = "water"
SCHEMA = os.environ.get("WM_SCHEMA", "meter")
UTC_TABLE = "water"
HEARTBEAT_TABLE = "heartbeat"
SOURCE = "watermeter"
DEFAULTS = {"host": "postgres", "port": "5432", "dbname": "sensordata", "user": "sensor_main"}
_ENV = {"host": "PGHOST", "port": "PGPORT", "dbname": "PGDATABASE", "user": "PGUSER"}

_NEW_RE = re.compile(r"^wmdata\.(\d+)$")
_ANY_RE = re.compile(r"^wm(?:data|proc)\.(\d+)$")


def connect():
    params = {k: os.environ.get(_ENV[k], v) for k, v in DEFAULTS.items()}
    return psycopg2.connect(**params)  # password: PGPASSWORD or ~/.pgpass


def parse_file(path):
    """Return [(ts, m3_text)] for the valid lines; report the bad ones."""
    rows = []
    with open(path) as fh:
        for n, line in enumerate(fh, 1):
            fields = line.split()
            if not fields:
                continue
            try:
                if len(fields) != 2:
                    raise ValueError("expected 2 fields")
                rows.append((round(float(fields[0]), 3), "%.4f" % float(fields[1])))
            except ValueError as e:
                print("Skipping %s line %d (%s): %r" % (path, n, e, line))
    return rows


def table_exists(conn, table):
    with conn:
        with conn.cursor() as cur:
            cur.execute("SELECT to_regclass(%s)", ("%s.%s" % (SCHEMA, table),))
            found = cur.fetchone()[0] is not None
    if not found:
        print("Warning: %s.%s does not exist yet; run sql/meter_schema.sql" % (SCHEMA, table))
    return found


def insert_rows(conn, rows, utc_table=False):
    """Insert in one transaction, into water and, if utc_table, meter.water.
    Returns (rows added to water, rows added to meter.water). Raises on error."""
    query = sql.SQL(
        "INSERT INTO {} VALUES (to_timestamp(%s), %s) ON CONFLICT (ts) DO NOTHING"
    )
    old = query.format(sql.Identifier(TABLE))
    new = query.format(sql.Identifier(SCHEMA, UTC_TABLE))
    added = added_utc = 0
    with conn:  # commit on success, rollback on exception
        with conn.cursor() as cur:
            for row in rows:
                cur.execute(old, row)
                added += cur.rowcount
                if utc_table:
                    cur.execute(new, row)
                    added_utc += cur.rowcount
    return added, added_utc


def read_heartbeat(path):
    """Return (unixtime, m3_text) from the reader's heartbeat file, or (None, None)."""
    try:
        with open(path) as fh:
            ts, val = fh.read().split()
        return float(ts), "%.4f" % float(val)
    except (OSError, ValueError) as e:
        print("No usable reader heartbeat in %s: %s" % (path, e))
        return None, None


def send_heartbeat(conn, path):
    reader_ts, val = read_heartbeat(path)
    query = sql.SQL(
        "INSERT INTO {} (source, ts, reader_ts, val) "
        "VALUES (%s, now(), to_timestamp(%s), %s)"
    ).format(sql.Identifier(SCHEMA, HEARTBEAT_TABLE))
    with conn:
        with conn.cursor() as cur:
            cur.execute(query, (SOURCE, reader_ts, val))


def files_in(directory, pattern):
    found = []
    for name in os.listdir(directory):
        m = pattern.match(name)
        if m:
            found.append((int(m.group(1)), name))
    return [os.path.join(directory, name) for _, name in sorted(found)]


def upload(directory, heartbeat_path):
    files = files_in(directory, _NEW_RE)
    conn = connect()
    try:
        utc = table_exists(conn, UTC_TABLE)
        for path in files:
            rows = parse_file(path)
            added, added_utc = insert_rows(conn, rows, utc) if rows else (0, 0)
            done = os.path.join(directory, "wmproc." + os.path.basename(path)[len("wmdata."):])
            os.rename(path, done)
            print("%s: %d lines, %d added, %d added to %s.%s"
                  % (os.path.basename(path), len(rows), added, added_utc, SCHEMA, UTC_TABLE))
        if table_exists(conn, HEARTBEAT_TABLE):
            send_heartbeat(conn, heartbeat_path)
    finally:
        conn.close()


def reprocess(directory):
    conn = connect()
    try:
        utc = table_exists(conn, UTC_TABLE)
        for path in files_in(directory, _ANY_RE):
            rows = parse_file(path)
            if rows:
                added, added_utc = insert_rows(conn, rows, utc)
                if added or added_utc:
                    print("%s - Total %d , Added %d, added to %s.%s %d"
                          % (path, len(rows), added, SCHEMA, UTC_TABLE, added_utc))
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Upload water meter files to Postgres.")
    parser.add_argument("--reprocess", metavar="DIR",
                        help="re-insert all wmdata.*/wmproc.* files in DIR without renaming")
    parser.add_argument("--dir", default=DEFAULT_DIR, help="data directory (default %(default)s)")
    parser.add_argument("--heartbeat-file", default=DEFAULT_HEARTBEAT,
                        help="reader heartbeat file (default %(default)s)")
    args = parser.parse_args()
    try:
        if args.reprocess:
            reprocess(args.reprocess)
        else:
            upload(args.dir, args.heartbeat_file)
    except (psycopg2.Error, OSError) as e:
        print("Upload failed, will retry next run: %s" % e)
        return 1
    print("Done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
