"""Status LED helpers.

The yellow import LED (BCM GPIO17) is owned by the importer; the red network
LED (GPIO27) is owned by the network monitor. Each process opens only its own
line. Without the system gpiod binding (development, tests) every LED
operation is a silent no-op so the services keep working.
"""
from __future__ import annotations

import glob
import logging
import threading

LOG = logging.getLogger(__name__)
YELLOW_LINE_NAME = "GPIO17"
CONSUMER = "garmin-node-importer"


class NullLed:
    def on(self) -> None: pass
    def off(self) -> None: pass
    def blink(self, on_time: float, off_time: float) -> None: pass
    def sequence(self, steps) -> None: pass
    def close(self) -> None: pass


class BlinkingLed:
    """Drives one output line from a background thread.

    ``write`` is any callable taking a bool, which keeps the timing logic
    testable without hardware.
    """

    def __init__(self, write, release=None, name: str = "status-led") -> None:
        self._write, self._release, self._name = write, release, name
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _halt(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def on(self) -> None:
        self._halt(); self._write(True)

    def off(self) -> None:
        self._halt(); self._write(False)

    def blink(self, on_time: float, off_time: float) -> None:
        self.sequence(((True, on_time), (False, off_time)))

    def sequence(self, steps) -> None:
        """Repeat ``(state, seconds)`` steps until the next call."""
        steps = tuple((bool(state), float(seconds)) for state, seconds in steps)
        if not steps or any(seconds <= 0 for _state, seconds in steps):
            raise ValueError("LED sequence needs positive durations")
        self._halt()
        self._stop.clear()

        def worker() -> None:
            while not self._stop.is_set():
                for state, seconds in steps:
                    self._write(state)
                    if self._stop.wait(seconds):
                        self._write(False)
                        return
            self._write(False)

        self._thread = threading.Thread(target=worker, name=self._name, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.off()
        if self._release is not None:
            self._release()


def find_line(name: str, chips=None):
    """Return (chip_path, offset) for an exact line name, or None."""
    import gpiod
    for path in sorted(chips if chips is not None else glob.glob("/dev/gpiochip*")):
        try:
            chip = gpiod.Chip(path)
        except OSError:
            continue
        try:
            return path, chip.line_offset_from_id(name)
        except (OSError, ValueError):
            continue
        finally:
            chip.close()
    return None


def open_led(line_name: str, consumer: str):
    """Open one named line for output, falling back to NullLed when unavailable."""
    try:
        import gpiod
        from gpiod.line import Direction, Value
    except ImportError:
        LOG.warning("gpiod binding unavailable; %s LED disabled", line_name)
        return NullLed()
    try:
        located = find_line(line_name)
        if located is None:
            LOG.warning("line %s not found; LED disabled", line_name)
            return NullLed()
        chip_path, offset = located
        request = gpiod.request_lines(
            chip_path,
            consumer=consumer,
            config={offset: gpiod.LineSettings(direction=Direction.OUTPUT, output_value=Value.INACTIVE)},
        )
    except OSError as exc:
        LOG.warning("cannot open %s LED: %s", line_name, exc)
        return NullLed()

    def write(state: bool) -> None:
        request.set_value(offset, Value.ACTIVE if state else Value.INACTIVE)

    return BlinkingLed(write, request.release, name=f"led-{line_name}")


def open_yellow_led():
    """Open the importer's GPIO17 LED."""
    return open_led(YELLOW_LINE_NAME, CONSUMER)
