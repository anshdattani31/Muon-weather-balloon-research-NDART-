"""
sensors/cosmicwatch.py
======================
Reads event lines from the CosmicWatch v3X (Raspberry Pi Pico-based) detector
over its USB-serial port.

CosmicWatch v3X event rows are tab-separated: event ID, timestamp, flag,
12-bit ADC value, and additional measurements. The original payload's
comma-separated event ID and ADC format is also supported.

This driver:
  - Reads all lines accumulated since the last call in a background thread
  - On `read_counts()` it atomically returns and resets the counter
  - Also tracks average ADC value (proxy for muon energy deposition)

Install:
    pip3 install pyserial
"""

import logging
import threading
import serial

log = logging.getLogger(__name__)


class CosmicWatchSensor:
    """
    Accumulates CosmicWatch event counts between calls to read_counts().
    Designed for the v3X USB-serial output format.
    """

    def __init__(self, port: str = "/dev/ttyACM0", baudrate: int = 115200,
                 read_timeout: float = 1.0):
        self.port    = port
        self.baudrate = baudrate

        self._lock       = threading.Lock()
        self._count      = 0
        self._adc_sum    = 0
        self._serial     = None
        self._running    = False
        self._thread     = None
        self._last_event_id = None

        self._start_reader(read_timeout)

    # ── Background thread ──────────────────────────────────────────────────────

    def _start_reader(self, timeout: float):
        try:
            self._serial = serial.Serial(
                self.port, self.baudrate, timeout=timeout
            )
            self._running = True
            self._thread  = threading.Thread(
                target=self._reader_loop, daemon=True, name="cw-reader"
            )
            self._thread.start()
            log.info(f"CosmicWatch reader started on {self.port}")
        except Exception as e:
            log.error(f"CosmicWatch UART open failed ({self.port}): {e}")
            self._running = False

    def _reader_loop(self):
        """
        Parse each line from the Pico.  Each valid event line increments the
        shared counter.  Non-event lines (headers, blank lines) are silently
        skipped.
        """
        pending = b""
        discard = False
        while self._running:
            try:
                raw = self._serial.readline(512)
                if not raw:
                    continue
                pending += raw
                discard = discard or len(pending) > 512
                if not raw.endswith(b"\n"):
                    if discard:
                        pending = b""
                    continue
                line = pending.decode("ascii", errors="replace").rstrip("\r\n")
                pending = b""
                if discard:
                    discard = False
                    continue
                if not line or line.startswith("#"):
                    continue  # header / comment lines

                try:
                    if "\t" in line:
                        event, timestamp, flag, adc, *_ = line.split("\t")
                        float(timestamp)
                        if flag.strip() not in {"0", "1"}:
                            continue
                    else:
                        event, adc, *_ = line.split(",")
                    event_id = int(event)
                    adc_val = int(adc)
                except ValueError:
                    log.debug(f"CW non-data line: {line}")
                    continue

                # Ignore consecutive duplicate events.
                if event_id == self._last_event_id:
                    continue
                self._last_event_id = event_id

                with self._lock:
                    self._count   += 1
                    self._adc_sum += adc_val

            except serial.SerialException as e:
                log.error(f"CosmicWatch serial error: {e}")
                self._running = False

    # ── Public API ─────────────────────────────────────────────────────────────

    def read_counts(self) -> dict:
        """
        Atomically return and reset the event counter.

        Returns:
            dict:
              count     – number of detector events since last call
              adc_avg   – mean ADC value of those events (proxy for energy)
              valid     – True if reading from real hardware
        """
        if self._running:
            with self._lock:
                count   = self._count
                adc_avg = round(self._adc_sum / count, 1) if count > 0 else 0.0
                # Reset accumulators
                self._count   = 0
                self._adc_sum = 0
            return {"count": count, "adc_avg": adc_avg, "valid": True}

        return {"count": None, "adc_avg": None, "valid": False}

    def close(self):
        self._running = False
        if self._serial and self._serial.is_open:
            self._serial.close()
        log.info("CosmicWatch reader closed")
