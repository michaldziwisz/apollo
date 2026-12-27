# -*- coding: UTF-8 -*-
"""Finding an Apollo without assuming a particular computer, port or USB adapter.

Used by both the synth driver and the connection test, so the two can never disagree.
"""
from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Optional

from .protocol import INDEX_QUERY_COMMAND, LEGACY_INDEX_QUERY_COMMAND, VOICE_QUERY_COMMAND
from .serial_port import RTS_HIGH, RTS_MODES, RTS_NATIVE, RTS_SOFTWARE, ApolloSerial

# Why a port did not give us an Apollo.
BUSY = "busy"
MISSING = "missing"
SILENT = "silent"
ERROR = "error"
TIMEOUT = "timeout"

# Allow a full quarter second for the first index answer, including slow adapters.
# Limit optional exchanges on silent ports (the serial read itself waits up to 50 ms).
_REPLY_TIMEOUT = 0.25
_SHORT_TIMEOUT = 0.045
_SPACED_TIMEOUT = 0.14
_BUSY_RETRY_SECONDS = 1.0
# The remembered port is tried alone for this long before other ports are touched.
_PREFERRED_HEAD_START = _BUSY_RETRY_SECONDS + 0.15
_MAX_PARALLEL = 8
# Windows may still be opening a port long after the caller has timed out.
_probing: set[str] = set()
_probe_lock = threading.Lock()
_INDEX_REPLY = re.compile(rb"I[0-9A-Fa-f]{2}[TM]")
_VOICE_REPLY = re.compile(rb"V[0-9A-Fa-f]{2}")


@dataclass
class ScanResult:
	serial: Optional[ApolloSerial] = None
	port: Optional[str] = None
	failures: dict[str, str] = field(default_factory=dict)

	def describe(self) -> str:
		return "; ".join(f"{port}: {reason}" for port, reason in self.failures.items()) or "no serial ports"


def port_sort_key(port: str) -> tuple[int, str]:
	match = re.fullmatch(r"COM(\d+)", (port or "").strip(), re.IGNORECASE)
	return (int(match.group(1)), "") if match else (10**9, (port or "").lower())


def is_bluetooth(description: str) -> bool:
	return "bluetooth" in (description or "").lower()


def _open_failure(error: Exception) -> str:
	# pySerial embeds the original error in the text, translated by Windows, so match class names only.
	message = str(error)
	if "PermissionError" in message or isinstance(error, PermissionError):
		return BUSY
	if "FileNotFoundError" in message or isinstance(error, FileNotFoundError):
		return MISSING
	return ERROR


def _exchange(ser: ApolloSerial, command: bytes, stopped: Callable[[], bool], timeout: float) -> bytes:
	"""Read one whole answer, including a check for data after a plausible four-byte prefix."""
	if stopped():
		return b""
	ser.reset_input_buffer()
	if stopped():
		return b""
	if ser.write(command) != len(command):
		raise OSError("Incomplete Apollo probe write")
	expires = time.monotonic() + timeout
	reply = bytearray()
	while not stopped():
		byte = ser.read(1)
		if byte:
			reply.extend(byte)
			if len(reply) > 4:
				return b""
		elif reply:
			# A read timeout delimits the reply. Never accept a substring or an echo.
			return bytes(reply)
		if time.monotonic() >= expires:
			return b""
	return b""


def _probe(ser: ApolloSerial, query: bytes, stopped: Callable[[], bool]) -> bytes | None:
	if _INDEX_REPLY.fullmatch(_exchange(ser, query, stopped, _REPLY_TIMEOUT)):
		return query
	# A ROM waiting for a separator would otherwise swallow the next command's '@'.
	# Even if the space triggers a reply, confirm the actual delimited query below.
	terminated = _exchange(ser, b" ", stopped, _SHORT_TIMEOUT)
	if query == INDEX_QUERY_COMMAND and not _INDEX_REPLY.fullmatch(terminated):
		# Some ROMs wake up after a voice query. Vhh is a hint, never proof of identity.
		hint = _exchange(ser, VOICE_QUERY_COMMAND, stopped, _SHORT_TIMEOUT)
		if _VOICE_REPLY.fullmatch(hint):
			if _INDEX_REPLY.fullmatch(_exchange(ser, query, stopped, _REPLY_TIMEOUT)):
				return query
			_exchange(ser, b" ", stopped, _SHORT_TIMEOUT)
	spaced = query + b" "
	timeout = _REPLY_TIMEOUT if _INDEX_REPLY.fullmatch(terminated) else _SPACED_TIMEOUT
	if _INDEX_REPLY.fullmatch(_exchange(ser, spaced, stopped, timeout)):
		return spaced
	return None


def identify(ser, modes: Iterable[str], *, stopped, log) -> bool:
	"""Find an RTS mode in which the device answers, and leave the port in that mode."""
	modes = tuple(modes)
	# Never mute, enable indexing or send text on an unidentified port. In particular,
	# exhaust all RTS modes before risking an audible '1' on an ordinary Apollo.
	for query in (INDEX_QUERY_COMMAND, LEGACY_INDEX_QUERY_COMMAND):
		for mode in modes:
			if stopped():
				return False
			try:
				ser.set_rts_mode(mode)
				answer = _probe(ser, query, stopped)
			except Exception as error:
				log.info("Apollo: %s in RTS mode %s: %s: %s", ser.port, mode, type(error).__name__, error)
				continue
			if answer and not stopped():
				ser.index_query = answer
				log.info("Apollo: answer on %s, RTS mode %s, query %r", ser.port, mode, answer)
				return True
	return False


def mode_order(first: Optional[str]) -> tuple[str, ...]:
	default = (RTS_NATIVE, RTS_SOFTWARE, RTS_HIGH)
	return (first,) + tuple(m for m in default if m != first) if first in RTS_MODES else default


def find_apollo(
	ports: Iterable[tuple[str, str]],
	*,
	baudrate: int,
	write_timeout: float,
	max_duration: float,
	log,
	preferred_port: Optional[str] = None,
	preferred_mode: Optional[str] = None,
	stop_event: Optional[threading.Event] = None,
	open_port=None,
) -> ScanResult:
	"""Look for an Apollo on (port, description) pairs.

	Probe a bounded number of independent ports in parallel. Do not wait for a blocked
	Windows open/write once a winner has been found or the caller has cancelled.
	"""
	open_port = open_port or ApolloSerial
	deadline = time.monotonic() + max_duration
	result = ScanResult()
	lock = threading.Lock()
	finished = threading.Event()
	changed = threading.Condition(lock)
	running: set[str] = set()

	def stopped() -> bool:
		return (
			finished.is_set()
			or time.monotonic() >= deadline
			or (stop_event is not None and stop_event.is_set())
		)

	def check(port: str) -> None:
		ser = None
		reason = SILENT
		key = port.casefold()
		claimed = False
		try:
			busy_until = min(deadline, time.monotonic() + _BUSY_RETRY_SECONDS)
			while ser is None:
				with _probe_lock:
					if key not in _probing:
						_probing.add(key)
						claimed = True
				if stopped():
					return
				try:
					if not claimed:
						raise PermissionError("another Apollo scan is still using the port")
					ser = open_port(port, baudrate, write_timeout=write_timeout)
				except Exception as error:
					reason = _open_failure(error)
					log.info("Apollo: could not open %s (%s): %s", port, reason, error)
					# Braille display detection and similar scans hold a port only briefly.
					if reason != BUSY or stopped() or time.monotonic() >= busy_until:
						return
					if finished.wait(min(0.1, max(0.0, busy_until - time.monotonic()))):
						return
			reason = SILENT
			modes = mode_order(preferred_mode if port == preferred_port else None)
			if hasattr(ser, "probe_stopped"):
				ser.probe_stopped = stopped
			if identify(ser, modes, stopped=stopped, log=log):
				if hasattr(ser, "probe_stopped"):
					ser.probe_stopped = None
				with lock:
					if not stopped():
						result.serial, result.port = ser, port
						finished.set()
						ser = None
		except Exception as error:
			reason = ERROR
			log.info("Apollo: checking %s failed: %s: %s", port, type(error).__name__, error)
		finally:
			if ser is not None:
				try:
					ser.close()
				except Exception:
					pass
			if claimed:
				with _probe_lock:
					_probing.discard(key)
			with lock:
				running.discard(port)
				# Deadline/cancellation is a timeout regardless of which thread wakes first.
				if not stopped():
					result.failures[port] = reason
				changed.notify_all()

	pending: list[str] = []

	def scan(names: list[str], until: float) -> None:
		pending.extend(names)
		with lock:
			while (running or pending) and not stopped():
				while pending and len(running) < _MAX_PARALLEL and not stopped():
					name = pending.pop(0)
					running.add(name)
					threading.Thread(target=check, args=(name,), name=f"apolloCheck-{name}", daemon=True).start()
				left = min(until, deadline) - time.monotonic()
				if left <= 0:
					return
				changed.wait(min(left, 0.1))

	unique: dict[str, tuple[str, str]] = {}
	for port, description in ports:
		unique.setdefault(port.casefold(), (port, description))
	entries = dict(unique.values())
	preferred_port = unique.get((preferred_port or "").casefold(), (None, ""))[0]
	first = [preferred_port] if preferred_port else []
	others = sorted((p for p in entries if p not in first), key=port_sort_key)
	# Opening an outgoing Bluetooth port can block and wake a remote device: only as a last resort.
	wired = [p for p in others if not is_bluetooth(entries[p])]
	wireless = [p for p in others if is_bluetooth(entries[p])]

	if first:
		scan(first, time.monotonic() + min(_PREFERRED_HEAD_START, max_duration * 0.3))
	# Leave a last chance for Bluetooth even if a wired open never returns.
	scan(wired, deadline - min(1.5, max_duration * 0.4) if wireless else deadline)
	if wireless:
		scan(wireless, deadline)

	with lock:
		if result.serial is None:
			# Anything still running must close its own port instead of handing it over late.
			finished.set()
			for port in entries:
				result.failures.setdefault(port, TIMEOUT)
		else:
			result.failures = {}
	return result
