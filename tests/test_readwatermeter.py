"""Tests for readWM/readWaterMeter.py. Run: python3 -m unittest discover tests"""
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "readWM"))
import readWaterMeter as wm  # noqa: E402


def original_counts(samples, max_spin=6):
    """The debounce and counting of the pre-cleanup script, copied verbatim
    in logic, used as the reference."""
    current = samples[0]
    previous = current
    spin = max_spin if current == 1 else 0
    ticks = []
    for i, pin in enumerate(samples[1:], 1):
        if pin == 1:
            if spin < max_spin:
                spin += 1
            else:
                current = 1
        else:
            if spin > 0:
                spin -= 1
            else:
                current = 0
        if current != previous:
            if current == 1:
                ticks.append(i)
            previous = current
    return ticks


def new_counts(samples):
    d = wm.Debouncer(samples[0])
    return [i for i, pin in enumerate(samples[1:], 1) if d.update(pin) == wm.PIN_ON]


class DebounceTest(unittest.TestCase):
    def test_matches_original_on_random_noisy_signals(self):
        rng = random.Random(42)
        for _ in range(300):
            samples, level = [], rng.randint(0, 1)
            for _ in range(rng.randint(50, 3000)):
                if rng.random() < 0.05:
                    level ^= 1
                noise = rng.random() < 0.1
                samples.append(level ^ 1 if noise else level)
            self.assertEqual(new_counts(samples), original_counts(samples))

    def test_clean_pulse_counts_once(self):
        samples = [0] * 20 + [1] * 20 + [0] * 20
        self.assertEqual(len(new_counts(samples)), 1)

    def test_short_glitch_ignored(self):
        samples = [0] * 20 + [1] * 5 + [0] * 20
        self.assertEqual(new_counts(samples), [])

    def test_starting_on_does_not_count(self):
        self.assertEqual(new_counts([1] * 50), [])


class ParseTest(unittest.TestCase):
    def test_rounding_not_truncation(self):
        self.assertEqual(wm.m3_to_litres("1.001"), 1001)
        self.assertEqual(wm.m3_to_litres("1024.003"), 1024003)
        bad = [n for n in range(1000000, 1100000)
               if wm.m3_to_litres(wm.litres_to_m3(n)) != n]
        self.assertEqual(bad, [])

    def test_torn_lines(self):
        self.assertIsNone(wm.parse_line("1705925394.4"))
        self.assertIsNone(wm.parse_line("1705925394.461 12x"))
        self.assertEqual(wm.parse_line("1705925394.461 1268.4650\n"),
                         ("1705925394.461", 1268465))


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = os.path.join(self.tmp.name, "readWM")
        os.makedirs(self.work)
        self.data = os.path.join(self.tmp.name, "data")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        with open(os.path.join(self.work, name), "w") as fh:
            fh.write(text)

    def test_creates_data_dir(self):
        wm.MeterStore(self.work)
        self.assertTrue(os.path.isdir(self.data))

    def test_recover_from_newest_file_numeric_order(self):
        self.write("wmdata.0", "1 1000.000")
        self.write("wmdata.999999999", "1 1100.000\n")
        self.write("wmdata.1000000000", "2 1200.000\n")
        self.write("wmdata.correct", "0 5.000\n")  # must not be taken as data
        store = wm.MeterStore(self.work)
        self.assertEqual(store.recover(), 1200000)
        self.assertEqual(sorted(os.listdir(self.data)),
                         ["wmdata.1000000000", "wmdata.999999999"])
        self.assertTrue(os.path.exists(os.path.join(self.work, "wmdata.correct")))
        self.assertEqual(store.last_valid("wmdata.0", False), ("2", 1200000))

    def test_recover_skips_torn_last_line(self):
        self.write("wmdata.0", "1 1000.000")
        self.write("wmdata.1700000000", "1 1268.464\n2 1268.465\n3 1268.4")
        self.assertEqual(wm.MeterStore(self.work).recover(), 1268465)

    def test_recover_falls_back_past_empty_and_garbage(self):
        self.write("wmdata.0", "1 1000.123")
        self.write("wmdata.1700000000", "")
        self.write("wmdata.1700000001", "garbage")
        self.assertEqual(wm.MeterStore(self.work).recover(), 1000123)

    def test_recover_old_checkpoint_format(self):
        self.write("wmdata.0", "1705925480.8940842 1268.465")
        self.assertEqual(wm.MeterStore(self.work).recover(), 1268465)

    def test_recover_without_any_value_fails_loudly(self):
        self.write("wmdata.0", "")
        with self.assertRaises(RuntimeError):
            wm.MeterStore(self.work).recover()

    def test_second_reader_is_refused(self):
        first = wm.acquire_lock(self.work)
        self.assertIsNotNone(first)
        self.assertIsNone(wm.acquire_lock(self.work))
        first.close()
        self.assertIsNotNone(wm.acquire_lock(self.work))

    def test_correction(self):
        store = wm.MeterStore(self.work)
        self.assertIsNone(store.read_correction())
        self.write("wmdata.correct", "0 1300.002\n")
        self.assertEqual(store.read_correction(), 1300002)
        self.assertFalse(os.path.exists(os.path.join(self.work, "wmdata.correct")))

    def test_bad_correction_is_set_aside(self):
        store = wm.MeterStore(self.work)
        self.write("wmdata.correct", "0 abc\n")
        self.assertIsNone(store.read_correction())
        self.assertTrue(os.path.exists(os.path.join(self.work, "wmdata.correct.bad")))

    def test_checkpoint_is_replaced_atomically(self):
        store = wm.MeterStore(self.work)
        store.write_checkpoint(1268465, "123")
        self.assertEqual(store.last_valid("wmdata.0", False), ("123", 1268465))
        self.assertFalse(os.path.exists(os.path.join(self.work, "wmdata.0.tmp")))


class MeterTest(unittest.TestCase):
    """Drives the main loop with a fake pin and clock."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = os.path.join(self.tmp.name, "readWM")
        os.makedirs(self.work)
        self.data = os.path.join(self.tmp.name, "data")
        self.now = 1_700_000_000.0
        self.pin = 0

    def tearDown(self):
        self.tmp.cleanup()

    def clock(self):
        return self.now

    def run_samples(self, meter, pins):
        for p in pins:
            self.pin = p
            self.now += wm.SAMPLE_INTERVAL
            meter.step()

    def pulse(self, meter, n):
        for _ in range(n):
            self.run_samples(meter, [1] * 600 + [0] * 85)  # ~8.6 L/min

    def data_lines(self):
        lines = []
        for name in sorted(os.listdir(self.data)):
            with open(os.path.join(self.data, name)) as fh:
                lines += fh.read().splitlines()
        return lines

    def test_counts_and_rotates_during_continuous_flow(self):
        store = wm.MeterStore(self.work)
        meter = wm.Meter(store, 1000000, lambda: self.pin, self.clock)
        self.pulse(meter, 100)  # ~11 min of uninterrupted flow
        self.assertEqual(meter.litres, 1000100)
        # files were handed over without waiting for the water to stop
        self.assertGreaterEqual(len(os.listdir(self.data)), 2)
        meter.stop()
        lines = self.data_lines()
        self.assertEqual(len(lines), 100)
        self.assertEqual(lines[-1].split()[1], "1000.100")
        self.assertEqual(store.last_valid("wmdata.0")[1], 1000100)

    def test_rotation_when_flow_stops(self):
        store = wm.MeterStore(self.work)
        meter = wm.Meter(store, 0, lambda: self.pin, self.clock)
        self.pulse(meter, 3)
        self.assertEqual(os.listdir(self.data), [])
        self.run_samples(meter, [0] * int(wm.MAX_FILE_SECONDS / wm.SAMPLE_INTERVAL))
        self.assertEqual(len(self.data_lines()), 3)

    def test_no_empty_files(self):
        store = wm.MeterStore(self.work)
        meter = wm.Meter(store, 0, lambda: self.pin, self.clock)
        self.run_samples(meter, [0] * 50000)
        meter.stop()
        self.assertEqual(os.listdir(self.data), [])

    def test_correction_applied_when_quiet(self):
        store = wm.MeterStore(self.work)
        meter = wm.Meter(store, 5, lambda: self.pin, self.clock)
        with open(os.path.join(self.work, "wmdata.correct"), "w") as fh:
            fh.write("0 1300.000\n")
        self.run_samples(meter, [0] * 1100)
        self.assertEqual(meter.litres, 1300000)
        self.assertEqual(store.last_valid("wmdata.0")[1], 1300000)

    def test_heartbeat_written_every_interval(self):
        store = wm.MeterStore(self.work)
        meter = wm.Meter(store, 1234567, lambda: self.pin, self.clock)
        hb = os.path.join(self.work, wm.HEARTBEAT_FILE)
        self.run_samples(meter, [0])
        with open(hb) as fh:
            first = fh.read().split()
        self.assertEqual(first[1], "1234.567")
        self.run_samples(meter, [0] * int(wm.HEARTBEAT_SECONDS / wm.SAMPLE_INTERVAL + 10))
        with open(hb) as fh:
            second = fh.read().split()
        self.assertGreaterEqual(float(second[0]) - float(first[0]), wm.HEARTBEAT_SECONDS)
        self.assertEqual(store.data_files(), [store.filename])  # heartbeat is not data


if __name__ == "__main__":
    unittest.main()
