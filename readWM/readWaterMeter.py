#!/usr/bin/env python3
#
# Reads the water meter through a magnetic sensor on a Raspberry Pi GPIO pin.
#
# Every accepted pulse is one litre. Each pulse is appended as "unixtime m3"
# to readWM/wmdata.<unixtime>. Finished files are moved to ../data/, where
# processData/uploadData.sh picks them up.
#
# Restart and power loss: at startup the counter is taken from the last valid
# line of the newest wmdata.<unixtime> file, or else from the checkpoint file
# wmdata.0. Every write is fsync'ed and wmdata.0 is replaced atomically, so a
# power cut costs at most the pulse being written.
#
# Correction: bin/correctMeter.sh writes wmdata.correct ("0 <m3>"). It is
# picked up during a quiet stretch and replaces the counter.
#
# 20240121-174619 : updated script to use Python3
# 20251205        : cleanup; fsync and atomic checkpoint; time-based file
#                   rotation for near-real-time upload; testable structure
#
import fcntl
import os
import re
import signal
import sys
import time

# --- Hardware-tuned values. Do not change without testing on the meter. ---
PIN = 23                 # BCM numbering, physical pin 16
SAMPLE_INTERVAL = 0.01   # s between samples (20220616: 0.02 -> 0.01 to catch short pulses)
MAX_SPIN = 6             # debounce integrator depth (20220829: lowered to fix missed pulses)
PIN_ON = 1
PIN_OFF = 0

# --- Housekeeping, counted in samples of ~10 ms each. ---
CHECKPOINT_CYCLES = 8400     # ~85 s after the last state change: rewrite wmdata.0 once
CORRECTION_PERIOD = 1001     # check for wmdata.correct about every 10 s of quiet

# --- File rotation. ---
# A file is closed and handed to the uploader once its first pulse is this old.
# This does not wait for the water to stop, so a running leak is still uploaded.
MAX_FILE_SECONDS = 300

# The reader rewrites this file every HEARTBEAT_SECONDS with "unixtime m3",
# so the uploader can tell "no water used" from "reader not running".
HEARTBEAT_SECONDS = 300
HEARTBEAT_FILE = "heartbeat"

DATA_PREFIX = "wmdata."
CHECKPOINT_FILE = "wmdata.0"
CORRECTION_FILE = "wmdata.correct"
DATA_DIR = "../data"
LOCK_FILE = "readWM.lock"

_DATA_FILE_RE = re.compile(r"^wmdata\.(\d+)$")


def log(msg):
    print("[%.3f] %s" % (time.time(), msg), flush=True)


# --------------------------------------------------------------------------
# Pure logic
# --------------------------------------------------------------------------

def m3_to_litres(text):
    """Parse a cubic-metre string into whole litres. round(), not int():
    int(float("1.001") * 1000) is 1000."""
    return int(round(float(text) * 1000))


def litres_to_m3(litres):
    return "%.3f" % (litres / 1000.0)


def parse_line(line):
    """Return (timestamp_text, litres) for a "ts value" line, or None if it is
    not a complete, valid line (for example torn by a power cut)."""
    fields = line.split()
    if len(fields) != 2:
        return None
    try:
        float(fields[0])
        return fields[0], m3_to_litres(fields[1])
    except ValueError:
        return None


class Debouncer:
    """Integrator debounce, unchanged from the tuned original.

    The raw pin moves a counter between 0 and MAX_SPIN. The debounced state
    only flips to on when the counter is already at MAX_SPIN and another on
    sample arrives, and to off when it is at 0 and another off sample arrives.
    update() returns True on the off->on transition, which is one litre.
    """

    def __init__(self, initial_pin, max_spin=MAX_SPIN):
        self.max_spin = max_spin
        self.state = initial_pin
        self.spin = max_spin if initial_pin == PIN_ON else 0

    def update(self, pin):
        """Feed one sample. Returns the new state if it changed, else None."""
        if pin == PIN_ON:
            if self.spin < self.max_spin:
                self.spin += 1
            elif self.state != PIN_ON:
                self.state = PIN_ON
                return PIN_ON
        else:
            if self.spin > 0:
                self.spin -= 1
            elif self.state != PIN_OFF:
                self.state = PIN_OFF
                return PIN_OFF
        return None


# --------------------------------------------------------------------------
# Files
# --------------------------------------------------------------------------

def _fsync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class MeterStore:
    """All file handling, rooted at workdir (the readWM directory)."""

    def __init__(self, workdir=".", data_dir=DATA_DIR):
        self.workdir = workdir
        self.data_dir = os.path.join(workdir, data_dir)
        os.makedirs(self.data_dir, exist_ok=True)
        self.f = None
        self.filename = None
        self.first_pulse_time = None
        self.pulses = 0

    def path(self, name):
        return os.path.join(self.workdir, name)

    # -- startup ----------------------------------------------------------

    def data_files(self):
        """wmdata.<unixtime> files in workdir, oldest first, by number."""
        found = []
        for name in os.listdir(self.workdir):
            m = _DATA_FILE_RE.match(name)
            if m and name != CHECKPOINT_FILE:
                found.append((int(m.group(1)), name))
        return [name for _, name in sorted(found)]

    def last_valid(self, name, complete_lines_only=True):
        """Last valid (timestamp, litres) in a file, or None.

        A line without its newline was cut off mid-write, and "1268.4" from a
        torn "1268.465" still parses, so such a line is skipped. The old
        wmdata.0 format has no newline, hence complete_lines_only=False there.
        """
        result = None
        try:
            with open(self.path(name)) as fh:
                for n, line in enumerate(fh, 1):
                    if not line.strip():
                        continue
                    parsed = parse_line(line)
                    if complete_lines_only and not line.endswith("\n"):
                        parsed = None
                    if parsed is None:
                        log("Skipping bad line %d in %s: %r" % (n, name, line))
                    else:
                        result = parsed
        except OSError as e:
            log("Cannot read %s: %s" % (name, e))
        return result

    def recover(self):
        """Return the counter in litres to start from, and tidy up.

        Uses the newest data file holding a valid line, else wmdata.0.
        All leftover data files are moved to the data directory.
        """
        files = self.data_files()
        found = None
        for name in reversed(files):
            found = self.last_valid(name)
            if found:
                log("Start value from %s" % name)
                break
        if found is None:
            found = self.last_valid(CHECKPOINT_FILE, complete_lines_only=False)
            if found:
                log("Start value from %s" % CHECKPOINT_FILE)
        if found is None:
            raise RuntimeError(
                "No valid start value in any wmdata file or %s; "
                "write one with bin/correctMeter.sh" % CHECKPOINT_FILE)
        timestamp, litres = found
        # checkpoint first: if power fails while moving, wmdata.0 is current
        self.write_checkpoint(litres, timestamp)
        for name in files:
            self.move_to_data(name)
        return litres

    # -- checkpoint and correction ----------------------------------------

    def write_checkpoint(self, litres, timestamp=None):
        """Atomically replace wmdata.0 with "ts m3"."""
        if timestamp is None:
            timestamp = "%.3f" % time.time()
        tmp = self.path(CHECKPOINT_FILE + ".tmp")
        with open(tmp, "w") as fh:
            fh.write("%s %s\n" % (timestamp, litres_to_m3(litres)))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path(CHECKPOINT_FILE))
        _fsync_dir(self.workdir)

    def write_heartbeat(self, litres, now):
        """Replace the heartbeat file. Not fsync'ed: losing one is harmless."""
        tmp = self.path(HEARTBEAT_FILE + ".tmp")
        with open(tmp, "w") as fh:
            fh.write("%.3f %s\n" % (now, litres_to_m3(litres)))
        os.replace(tmp, self.path(HEARTBEAT_FILE))

    def read_correction(self):
        """Return litres from wmdata.correct, or None. A valid file is
        removed; an invalid one is renamed to wmdata.correct.bad."""
        path = self.path(CORRECTION_FILE)
        if not os.path.exists(path):
            return None
        try:
            with open(path) as fh:
                parsed = parse_line(fh.readline())
        except OSError as e:
            log("Cannot read %s: %s" % (CORRECTION_FILE, e))
            return None
        if parsed is None:
            log("Invalid %s, renamed to %s.bad" % (CORRECTION_FILE, CORRECTION_FILE))
            os.replace(path, path + ".bad")
            return None
        os.remove(path)
        return parsed[1]

    # -- measurement files --------------------------------------------------

    def open_new(self, now=None):
        now = time.time() if now is None else now
        name = DATA_PREFIX + str(int(now))
        # never reuse a name, even if rotation happens twice in one second
        while os.path.exists(self.path(name)) or os.path.exists(os.path.join(self.data_dir, name)):
            now += 1
            name = DATA_PREFIX + str(int(now))
        self.filename = name
        self.f = open(self.path(name), "w")
        self.first_pulse_time = None
        self.pulses = 0

    def write_pulse(self, litres, now=None):
        now = time.time() if now is None else now
        self.f.write("%.3f %s\n" % (now, litres_to_m3(litres)))
        self.f.flush()
        os.fsync(self.f.fileno())
        if self.first_pulse_time is None:
            self.first_pulse_time = now
        self.pulses += 1

    def due_for_rotation(self, now=None):
        if self.first_pulse_time is None:
            return False
        now = time.time() if now is None else now
        return now - self.first_pulse_time >= MAX_FILE_SECONDS

    def close_current(self):
        """Close the open file and hand it to the uploader."""
        if self.f is None:
            return
        self.f.close()
        self.f = None
        if self.pulses:
            self.move_to_data(self.filename)
        else:
            os.remove(self.path(self.filename))  # nothing measured: no empty files
        self.filename = None

    def move_to_data(self, name):
        os.replace(self.path(name), os.path.join(self.data_dir, name))
        _fsync_dir(self.data_dir)


# --------------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------------

class Meter:
    """One sample per step(). read_pin and clock are injectable for tests."""

    def __init__(self, store, litres, read_pin, clock=time.time):
        self.store = store
        self.litres = litres
        self.read_pin = read_pin
        self.clock = clock
        self.debouncer = Debouncer(read_pin())
        self.cycles = 0
        self.last_heartbeat = None
        self.store.open_new(self.clock())

    def step(self):
        self.cycles += 1
        changed = self.debouncer.update(self.read_pin())

        if changed is not None:
            log("pin %d count %d cycles %d" % (changed, self.store.pulses, self.cycles))
            if changed == PIN_ON:
                self.litres += 1
                self.store.write_pulse(self.litres, self.clock())
                log("Tick detected %s" % litres_to_m3(self.litres))
            self.cycles = 0

        now = self.clock()
        if self.last_heartbeat is None or now - self.last_heartbeat >= HEARTBEAT_SECONDS:
            self.store.write_heartbeat(self.litres, now)
            self.last_heartbeat = now

        if self.store.due_for_rotation(now):
            log("Rotating %s with %d pulses" % (self.store.filename, self.store.pulses))
            self.store.close_current()
            self.store.open_new(now)

        if self.cycles == CHECKPOINT_CYCLES:
            self.store.write_checkpoint(self.litres)

        if self.cycles % CORRECTION_PERIOD == CORRECTION_PERIOD - 1:
            corrected = self.store.read_correction()
            if corrected is not None:
                log("CORRECTION %s -> %s" % (litres_to_m3(self.litres), litres_to_m3(corrected)))
                self.litres = corrected
                self.store.write_checkpoint(self.litres)

    def stop(self):
        self.store.close_current()
        self.store.write_checkpoint(self.litres)


def acquire_lock(workdir="."):
    """Return an open, exclusively locked file, or None if another reader holds
    it. Two readers on the same files would corrupt the counter. The kernel
    drops the lock when the process ends, however it ends."""
    fh = open(os.path.join(workdir, LOCK_FILE), "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def main():
    lock = acquire_lock()
    if lock is None:
        log("Another readWaterMeter.py is already running here; exiting")
        sys.exit(1)

    import RPi.GPIO as GPIO  # only on the Pi, so the rest can be tested anywhere

    # a normal shutdown (SIGTERM) should save state like Ctrl-C does
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(0))
    GPIO.setmode(GPIO.BCM)
    GPIO.setup(PIN, GPIO.IN)
    meter = None
    try:
        store = MeterStore(".")
        litres = store.recover()
        log("readStartValue %s" % litres_to_m3(litres))
        meter = Meter(store, litres, lambda: GPIO.input(PIN))
        while True:
            time.sleep(SAMPLE_INTERVAL)
            meter.step()
    except KeyboardInterrupt:
        log("Control-C detected")
    except Exception:
        import traceback
        log("Error detected")
        traceback.print_exc(file=sys.stdout)
        sys.exit(1)
    finally:
        if meter is not None:
            try:
                meter.stop()
            except Exception as e:
                log("Could not save state on exit: %s" % e)
        GPIO.cleanup()
        log("...exiting")


if __name__ == "__main__":
    main()
