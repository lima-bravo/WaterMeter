#!/usr/bin/env python3
#
# Re-inserts every wmdata.*/wmproc.* file in a directory into Postgres.
# Safe to repeat: rows that already exist are skipped.
#
# Usage: reprocessWMdata.py [DIR]
#
import sys

from processWMdata import reprocess, psycopg2

DEFAULT_DIR = "/zfs/lodewijk/Programming/HomeAutomation/WaterMeter/data/"

if __name__ == "__main__":
    directory = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DIR
    try:
        reprocess(directory)
    except (psycopg2.Error, OSError) as e:
        print("Reprocess failed: %s" % e)
        sys.exit(1)
    print("Done")
