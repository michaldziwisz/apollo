# -*- coding: UTF-8 -*-
from __future__ import annotations

import re
import unicodedata

from . import numbers_pl


POLISH_TO_APOLLO_TRANSLATION = bytes.maketrans(
	bytes(
		[
			0xB9,  # ą
			0xE6,  # ć
			0xEA,  # ę
			0xB3,  # ł
			0xF1,  # ń
			0xF3,  # ó
			0x9C,  # ś
			0x9F,  # ź
			0xBF,  # ż
			0xA5,  # Ą
			0xC6,  # Ć
			0xCA,  # Ę
			0xA3,  # Ł
			0xD1,  # Ń
			0xD3,  # Ó
			0x8C,  # Ś
			0x8F,  # Ź
			0xAF,  # Ż
		],
	),
	bytes(
		[
			0x86,  # ą
			0x8D,  # ć
			0x91,  # ę
			0x92,  # ł
			0xA4,  # ń
			0xA2,  # ó
			0x9E,  # ś
			0xA6,  # ź
			0xA7,  # ż
			0x8F,  # Ą
			0x95,  # Ć
			0x90,  # Ę
			0x9C,  # Ł
			0xA5,  # Ń
			0xA3,  # Ó
			0x98,  # Ś
			0xA0,  # Ź
			0xA1,  # Ż
		],
	),
)


_POLISH_LETTERS = frozenset("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ")

# Insert the space before decomposition makes the numerator look like another
# digit of the whole part (5½ or 5¹⁄₂). A bare slash in 15⁄16 needs no space.
_FRACTION_START = r"[¼½¾⅐-⅟↉]|[⁰¹²³⁴⁵⁶⁷⁸⁹]+⁄"
_FRACTION_BOUNDARY = re.compile(
	rf"(?<=\d)(?={_FRACTION_START})|(?<=[¼½¾⅐-⅞↉])(?=\d|{_FRACTION_START})"
)
# Protect Unicode fractions from integer expansion, without changing how
# ordinary ASCII text (including dates with slashes) is read.
_INTEGER = re.compile(r"[0-9]+")
_FRACTION_FOLLOWS = re.compile(rf"⁄| [0-9]+⁄| ?(?:{_FRACTION_START})")

# The Windows codes of these characters mean something else to Apollo. The code of a right single
# quote is the one used for "ł", and an en dash was heard as an extra sound.
_TYPOGRAPHY = str.maketrans(
	{
		"–": "-",
		"—": "-",
		"‑": "-",
		"−": "-",
		"×": "x",
		"€": " EUR",
		"„": '"',
		"“": '"',
		"”": '"',
		"«": '"',
		"»": '"',
		"‚": "'",
		"‘": "'",
		"’": "'",
		"…": "...",
		"•": " ",
		"·": " ",
		"\u00ad": None,
		"ß": "ss",
		"æ": "ae",
		"Æ": "AE",
		"ø": "o",
		"Ø": "O",
		"đ": "d",
		"Đ": "D",
	}
)


def replace_unsupported(text: str) -> str:
	"""Keep ASCII and Polish letters; turn anything else into the closest readable text."""
	if text.isascii():
		return text
	text = _FRACTION_BOUNDARY.sub(" ", text)
	result = []
	for char in text.translate(_TYPOGRAPHY):
		if char.isascii() or char in _POLISH_LETTERS:
			result.append(char)
			continue
		# NFKD uses U+2044 in fractions. Dropping it would turn ½ into 12.
		decomposed = unicodedata.normalize("NFKD", char).replace("⁄", "/")
		plain = decomposed.encode("ascii", "ignore").decode("ascii")
		result.append(plain or ("" if unicodedata.combining(char) else " "))
	return "".join(result)


_ISOLATED_DIGIT_FIXES_PL: dict[str, str] = {
	"6": "sześć",
	"9": "dziewięć",
}

_ISOLATED_DIGIT_PATTERN = re.compile(r"^\s*([69])\s*$")


_UNSAFE_TEXT = re.compile(r"[\s\x00-\x1f\x7f-\x9f@＠﹫]")
# On the wire, bytes in the C1 range represent letters such as ą and ł.
_UNSAFE_BYTES = re.compile(rb"[\x00-\x1f\x7f@]")


def sanitize_text(text: str) -> str:
	"""Keep word boundaries when removing controls and command characters."""
	return _UNSAFE_TEXT.sub(" ", text) if text else ""


def _expand_number(match: re.Match[str]) -> str:
	if match.start() and match.string[match.start() - 1] in "⁄⅟":
		return match.group()  # denominator
	if _FRACTION_FOLLOWS.match(match.string, match.end()):
		return match.group()  # numerator or whole part
	return numbers_pl.dajNapisZLiczbamiWPostaciSlownej(match.group())


def encode_text(
	text: str,
	*,
	expand_numbers: bool = True,
	apply_polish_digit_fixes: bool = False,
	command_char: str = "@",
) -> bytes:
	# Workaround: some Apollo ROMs mispronounce isolated digits "6" and "9" (e.g. "szeszcz", "dziewęć").
	# Only fix the digit-in-isolation case to avoid changing numbers in context (e.g. "66" or "Za 6 dni").
	if apply_polish_digit_fixes:
		match = _ISOLATED_DIGIT_PATTERN.match(text)
		if match:
			digit = match.group(1)
			replacement = _ISOLATED_DIGIT_FIXES_PL.get(digit)
			if replacement:
				start, end = match.span(1)
				text = text[:start] + replacement + text[end:]

	if expand_numbers:
		text = _INTEGER.sub(_expand_number, text)
	text = replace_unsupported(unicodedata.normalize("NFC", text))
	cp1250 = sanitize_text(text).encode("cp1250", "replace")
	# Filter speech only, after the last translation. Never filter a protocol frame.
	payload = _UNSAFE_BYTES.sub(b" ", cp1250.translate(POLISH_TO_APOLLO_TRANSLATION))
	if command_char != "@":
		# Older ROMs allow @+c to select a different command character.
		if len(command_char) != 1 or not "!" <= command_char <= "~":
			raise ValueError("Expected a single non-space printable ASCII command character")
		payload = payload.replace(command_char.encode("ascii"), b" ")
	return payload
