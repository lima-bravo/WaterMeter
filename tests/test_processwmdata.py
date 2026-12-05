"""Tests for processData/processWMdata.py without a database."""
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "processData"))
try:
    import psycopg2  # noqa: F401
except ImportError:  # allow running the tests where psycopg2 is not installed
    fake = types.ModuleType("psycopg2")
    fake.Error = type("Error", (Exception,), {})
    fake.connect = None
    fake_sql = types.ModuleType("psycopg2.sql")
    fake_sql.SQL = lambda text: mock.MagicMock()
    fake_sql.Identifier = lambda name: name
    fake.sql = fake_sql
    sys.modules["psycopg2"] = fake
    sys.modules["psycopg2.sql"] = fake_sql
import processWMdata as up  # noqa: E402


class FakeConn:
    def __init__(self, fail_on=None):
        self.fail_on = fail_on
        self.committed = []
        self.pending = []

    def __enter__(self):
        self.pending = []
        return self

    def __exit__(self, exc_type, *_):
        if exc_type is None:
            self.committed += self.pending
        return False

    def cursor(self):
        conn = self

        class Cur:
            rowcount = 1

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def execute(self, query, row):
                if conn.fail_on is not None and row[0] == conn.fail_on:
                    raise up.psycopg2.Error("boom")
                conn.pending.append(row)
        return Cur()

    def close(self):
        pass


class UploadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        with open(os.path.join(self.dir, name), "w") as fh:
            fh.write(text)

    def test_parse_skips_bad_lines(self):
        self.write("wmdata.1", "10.0001 1.0000\nbad\n11 1.001\n12 1.0")
        rows = up.parse_file(os.path.join(self.dir, "wmdata.1"))
        self.assertEqual(rows, [(10.0, "1.0000"), (11.0, "1.0010"), (12.0, "1.0000")])

    def test_commit_then_rename_and_stop_on_error(self):
        self.write("wmdata.100", "100 1.000\n")
        self.write("wmdata.200", "200 1.001\n")
        self.write("wmdata.300", "300 1.002\n")
        self.write("wmdata.correct", "0 5\n")
        conn = FakeConn(fail_on=200.0)
        with mock.patch.object(up, "connect", return_value=conn), \
                mock.patch.object(up, "table_exists", return_value=True):
            with self.assertRaises(up.psycopg2.Error):
                up.upload(self.dir, "/nonexistent")
        # written to both tables, in one transaction
        self.assertEqual(conn.committed, [(100.0, "1.0000")] * 2)
        self.assertEqual(sorted(os.listdir(self.dir)),
                         ["wmdata.200", "wmdata.300", "wmdata.correct", "wmproc.100"])

    def test_without_utc_table_only_old_table(self):
        self.write("wmdata.100", "100 1.000\n")
        conn = FakeConn()
        with mock.patch.object(up, "connect", return_value=conn), \
                mock.patch.object(up, "table_exists", return_value=False), \
                mock.patch.object(up, "send_heartbeat") as hb:
            up.upload(self.dir, "/nonexistent")
        self.assertEqual(conn.committed, [(100.0, "1.0000")])
        hb.assert_not_called()

    def test_heartbeat_sent_even_without_files(self):
        conn = FakeConn()
        with mock.patch.object(up, "connect", return_value=conn), \
                mock.patch.object(up, "table_exists", return_value=True), \
                mock.patch.object(up, "send_heartbeat") as hb:
            up.upload(self.dir, "/some/heartbeat")
        hb.assert_called_once_with(conn, "/some/heartbeat")

    def test_read_heartbeat(self):
        self.write("heartbeat", "1700000000.500 1268.465\n")
        self.assertEqual(up.read_heartbeat(os.path.join(self.dir, "heartbeat")),
                         (1700000000.5, "1268.4650"))
        self.assertEqual(up.read_heartbeat(os.path.join(self.dir, "missing")), (None, None))

    def test_main_exit_code(self):
        self.write("wmdata.100", "100 1.000\n")
        with mock.patch.object(up, "connect", side_effect=up.psycopg2.Error("down")), \
                mock.patch.object(sys, "argv", ["x", "--dir", self.dir]):
            self.assertEqual(up.main(), 1)
        self.assertEqual(os.listdir(self.dir), ["wmdata.100"])


if __name__ == "__main__":
    unittest.main()
