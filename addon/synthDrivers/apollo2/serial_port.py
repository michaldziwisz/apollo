# -*- coding: UTF-8 -*-
from __future__ import annotations

import threading
import time
from collections.abc import Callable

import serial

# NVDA ships pySerial without its rs485 module, so that one comes with the add-on.
from .cserial.rs485 import RS485Settings
from .protocol import INDEX_QUERY_COMMAND

# Apollo answers only while RTS is low. How to get there depends on the serial hardware:
# the Windows driver toggles RTS itself. Works on motherboard ports and some USB adapters.
RTS_NATIVE = "native"
# This add-on toggles RTS around each write. Needed for Prolific, among others.
RTS_SOFTWARE = "software"
# RTS stays on. For cables and adapters which do not pass RTS through as a direction line.
RTS_HIGH = "high"
RTS_MODES = (RTS_NATIVE, RTS_SOFTWARE, RTS_HIGH)

# USB adapters report an empty buffer slightly before the last bits have left the wire.
_WIRE_GUARD_SECONDS = 0.002


class ApolloSerial(serial.Serial):
	"""A serial port with the RTS direction control Apollo needs."""

	# Only set during discovery. A driver call changing RTS may itself have blocked
	# while another port won the scan. Check again before putting bytes on the wire.
	probe_stopped: Callable[[], bool] | None = None

	def _check_probe(self) -> None:
		if self.probe_stopped is not None and self.probe_stopped():
			raise InterruptedError("Apollo probe cancelled")

	def __init__(self, port: str, baudrate: int, *, write_timeout: float):
		self._read_lock = threading.Lock()
		self.rts_mode = ""
		self.index_query = INDEX_QUERY_COMMAND
		super().__init__(
			port=None,
			baudrate=baudrate,
			timeout=0.05,
			write_timeout=write_timeout,
			rtscts=False,
			dsrdtr=False,
			xonxoff=False,
		)
		self.port = port
		self.open()
		try:
			self.dtr = True
			self.reset_input_buffer()
			self.reset_output_buffer()
		except Exception:
			self.close()
			raise

	def set_rts_mode(self, mode: str) -> None:
		self._check_probe()
		if mode not in RTS_MODES:
			raise ValueError(f"Unknown RTS mode: {mode}")
		if mode == RTS_NATIVE:
			self.rs485_mode = RS485Settings()
		else:
			self.rs485_mode = None
			self._check_probe()
			self.rts = mode == RTS_HIGH
		self.rts_mode = mode

	def read(self, size: int = 1) -> bytes:
		with self._read_lock:
			return super().read(size) if self.is_open else b""

	def close(self) -> None:
		# The reader may still be unwinding an overlapped Windows read after cancel_read().
		# Keep its handle valid until it returns.
		with self._read_lock:
			super().close()

	def write(self, data: bytes) -> int:
		self._check_probe()
		if self.rts_mode != RTS_SOFTWARE or not data:
			return super().write(data)

		self.rts = True
		try:
			self._check_probe()
			started = time.monotonic()
			count = super().write(data)
			wire_end = started + count * 10 / self.baudrate + _WIRE_GUARD_SECONDS  # 8N1.
			deadline = time.monotonic() + (self.write_timeout or 0.35)
			while self.out_waiting or time.monotonic() < wire_end:
				if time.monotonic() >= deadline:
					raise serial.SerialTimeoutException("Apollo transmit buffer did not drain")
				time.sleep(0.001)
			return count
		finally:
			self.rts = False
