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
# Usage:
#   processWMdata.py                 upload new wmdata.* files and rename them
#   processWMdata.py --reprocess DIR re-insert all wm* files in DIR, no renames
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
TABLE = "water"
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


def insert_rows(conn, rows):
    """Insert in one transaction. Returns rows actually added. Raises on error."""
    query = sql.SQL(
        "INSERT INTO {} VALUES (to_timestamp(%s), %s) ON CONFLICT (ts) DO NOTHING"
    ).format(sql.Identifier(TABLE))
    added = 0
    with conn:  # commit on success, rollback on exception
        with conn.cursor() as cur:
            for row in rows:
                cur.execute(query, row)
                added += cur.rowcount
    return added


def files_in(directory, pattern):
    found = []
    for name in os.listdir(directory):
        m = pattern.match(name)
        if m:
            found.append((int(m.group(1)), name))
    return [os.path.join(directory, name) for _, name in sorted(found)]


def upload(directory):
    files = files_in(directory, _NEW_RE)
    if not files:
        return
    conn = connect()
    try:
        for path in files:
            rows = parse_file(path)
            added = insert_rows(conn, rows) if rows else 0
            done = os.path.join(directory, "wmproc." + os.path.basename(path)[len("wmdata."):])
            os.rename(path, done)
            print("%s: %d lines, %d added" % (os.path.basename(path), len(rows), added))
    finally:
        conn.close()


def reprocess(directory):
    conn = connect()
    try:
        for path in files_in(directory, _ANY_RE):
            rows = parse_file(path)
            if rows:
                added = insert_rows(conn, rows)
                if added:
                    print("%s - Total %d , Added %d" % (path, len(rows), added))
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description="Upload water meter files to Postgres.")
    parser.add_argument("--reprocess", metavar="DIR",
                        help="re-insert all wmdata.*/wmproc.* files in DIR without renaming")
    parser.add_argument("--dir", default=DEFAULT_DIR, help="data directory (default %(default)s)")
    args = parser.parse_args()
    try:
        if args.reprocess:
            reprocess(args.reprocess)
        else:
            upload(args.dir)
    except (psycopg2.Error, OSError) as e:
        print("Upload failed, will retry next run: %s" % e)
        return 1
    print("Done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
