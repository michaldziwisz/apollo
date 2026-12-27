# -*- coding: UTF-8 -*-
from __future__ import annotations

_HEX_DIGITS = b"0123456789abcdefABCDEF"


def decode_swapped_hex_byte(two_ascii_hex_digits: bytes) -> int:
	"""
	Dolphin uses "low nibble first" ASCII hex in some responses, e.g. b"40" => 0x04.
	"""
	if len(two_ascii_hex_digits) != 2:
		raise ValueError("Expected 2 ASCII hex digits")
	normalized = bytes((two_ascii_hex_digits[1], two_ascii_hex_digits[0])).upper()
	return int(normalized.decode("ascii"), 16)


def decode_index_counter(two_ascii_hex_digits: bytes, pending_count: int) -> int:
	"""
	Apollo firmware variants disagree on hex digit order for the index counter.
	Try both and prefer a value that fits the number of pending marks.
	"""
	if len(two_ascii_hex_digits) != 2:
		raise ValueError("Expected 2 ASCII hex digits")
	try:
		normal = int(two_ascii_hex_digits.decode("ascii"), 16)
	except Exception:
		normal = 0
	try:
		swapped = decode_swapped_hex_byte(two_ascii_hex_digits)
	except Exception:
		swapped = normal

	candidates_in_range = [v for v in (normal, swapped) if 0 <= v <= pending_count]
	if candidates_in_range:
		# Prefer the larger value to avoid popping indexes too early.
		return max(candidates_in_range)
	return min(normal, swapped)


def is_index_counter(digits: bytes) -> bool:
	return len(digits) == 2 and all(digit in _HEX_DIGITS for digit in digits)


def remaining_marks(
	digits: bytes, status: bytes, pending: int, *, confirmed_idle: bool, trailing_marks: int
) -> int:
	"""Never infer an empty buffer from silence alone (Apollo manual, @I?).

	Some devices keep one mark after mute. Only release that mark after
	consecutive idle reports, never a larger nonzero count. A talking reply
	can advance intermediate marks but not marks following the last word.
	"""
	if not is_index_counter(digits) or status not in (b"T", b"t", b"M", b"m"):
		return pending
	count = decode_index_counter(digits, pending)
	if status.lower() == b"m" and confirmed_idle and count <= 1:
		return 0
	return min(pending, max(trailing_marks, count))
