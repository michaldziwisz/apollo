# -*- coding: UTF-8 -*-
from __future__ import annotations

import unittest
from unittest.mock import patch

from apollo2.text import encode_text, sanitize_text


class TextTests(unittest.TestCase):
	def test_sanitize_text_removes_apollo_commands(self) -> None:
		self.assertEqual(sanitize_text("a@b"), "a b")

	def test_sanitize_text_normalizes_whitespace_and_controls(self) -> None:
		self.assertEqual(sanitize_text("a\tb\nc"), "a b c")
		self.assertEqual(sanitize_text("a\u00A0b"), "a b")
		self.assertEqual(sanitize_text("a\x00b\x7f"), "a b ")

	def test_commands_are_removed_with_or_without_initial_sanitizing(self) -> None:
		source = "A＠I+ B﹫I+ C@I+ D＠+# E﹫J"
		for expand in (False, True):
			for value in (source, sanitize_text(source)):
				with self.subTest(expand=expand, value=value):
					self.assertEqual(encode_text(value, expand_numbers=expand), b"A I+ B I+ C I+ D +# E J")

	def test_controls_are_spaces_not_commands_or_word_joins(self) -> None:
		for code in (*range(0x20), *range(0x7F, 0xA0)):
			with self.subTest(code=code):
				source = f"A{chr(code)}B"
				self.assertEqual(sanitize_text(source), "A B")
				self.assertEqual(encode_text(source), b"A B")

	def test_final_filter_covers_bytes_introduced_by_translation(self) -> None:
		table = bytes.maketrans(b"abcd", b"@\x18\r\x7f")
		with patch("apollo2.text.POLISH_TO_APOLLO_TRANSLATION", table):
			self.assertEqual(encode_text("XabcdY"), b"X    Y")

	def test_alternate_command_character_after_normalization_and_expansion(self) -> None:
		self.assertEqual(encode_text("#I+ ＃J ＠I?", command_char="#"), b" I+  J  I?")
		self.assertEqual(encode_text("1", command_char="j"), b" eden")
		for invalid in ("", " ", "##", "＠"):
			with self.subTest(invalid=invalid), self.assertRaises(ValueError):
				encode_text("abc", command_char=invalid)

	def test_polish_alphabet_and_decomposed_letters(self) -> None:
		self.assertEqual(
			encode_text("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ"),
			bytes.fromhex("86 8d 91 92 a4 a2 9e a6 a7 8f 95 90 9c a5 a3 98 a0 a1"),
		)
		self.assertEqual(encode_text("o\u0301sma, A\u0328"), b"\xa2sma, \x8f")

	def test_typography_and_transliteration(self) -> None:
		self.assertEqual(encode_text("„Tak” – rzekł…"), b'"Tak" - rzek\x92...')
		self.assertEqual(encode_text("it’s café, Müller, Straße"), b"it's cafe, Muller, Strasse")
		self.assertEqual(encode_text("3×4, 10€", expand_numbers=False), b"3x4, 10 EUR")

	def test_fractions_keep_their_value(self) -> None:
		for source, expected in (
			("½ kg", b"1/2 kg"),
			("5½", b"5 1/2"),
			("¾", b"3/4"),
			("12⅝", b"12 5/8"),
			("1⁄2", b"1/2"),
			("15⁄16", b"15/16"),
			("5 1⁄2", b"5 1/2"),
			("¼½", b"1/4 1/2"),
			("¹⁄₂", b"1/2"),
			("5¹⁄₂", b"5 1/2"),
			("⅟8", b"1/8"),
		):
			for expand in (False, True):
				with self.subTest(source=source, expand=expand):
					self.assertEqual(encode_text(source, expand_numbers=expand), expected)
		self.assertEqual(encode_text("2 szt. i ½ kg"), b"dwa szt. i 1/2 kg")

	def test_encode_text_expands_numbers(self) -> None:
		self.assertEqual(encode_text("1"), b"jeden")
		self.assertEqual(encode_text("1/2/3"), b"jeden/dwa/trzy")
		expanded = encode_text("Za 2 dni")
		self.assertFalse(any(0x30 <= b <= 0x39 for b in expanded))

	def test_polish_forms_of_large_numbers(self) -> None:
		for number, expected in {
			"1000": "tysiąc",
			"2000": "dwa tysiące",
			"5000": "pięć tysięcy",
			"11000": "jedenaście tysięcy",
			"12000": "dwanaście tysięcy",
			"14000": "czternaście tysięcy",
			"22000": "dwadzieścia dwa tysiące",
			"112000": "sto dwanaście tysięcy",
			"122000": "sto dwadzieścia dwa tysiące",
			"1500352": "milion pięćset tysięcy trzysta pięćdziesiąt dwa",
			"12332276": "dwanaście milionów trzysta trzydzieści dwa tysiące dwieście siedemdziesiąt sześć",
			"13000000": "trzynaście milionów",
			"23014000": "dwadzieścia trzy miliony czternaście tysięcy",
			"213000000000": "dwieście trzynaście miliardów",
			"2" + "0" * 36: "dwa sekstyliony",
			"2" + "0" * 39: "dwa sekstyliardy",
			"1" + "0" * 45: "septyliard",
			"3" + "0" * 51: "trzy oktyliardy",
			"5" + "0" * 57: "pięć nonyliardów",
			"1" + "0" * 59: "sto nonyliardów",
		}.items():
			with self.subTest(number=number):
				self.assertEqual(encode_text(number), encode_text(expected, expand_numbers=False))

	def test_numbers_beyond_the_last_supported_group(self) -> None:
		number = "12" + "0" * 59
		self.assertEqual(encode_text(number), b"jeden dwa" + b" zero" * 59)
		self.assertEqual(encode_text(number, expand_numbers=False), number.encode("ascii"))
		# Leading zeros are spoken separately and do not count towards the limit.
		self.assertEqual(encode_text("01" + "0" * 59).strip(), encode_text("zero sto nonyliardów"))

	def test_encode_text_can_skip_number_expansion(self) -> None:
		self.assertEqual(encode_text("1", expand_numbers=False), b"1")

	def test_encode_text_translates_polish_characters(self) -> None:
		# cp1250 "ą" (0xB9) is translated to Apollo encoding 0x86.
		self.assertEqual(encode_text("ą", expand_numbers=False), bytes([0x86]))

	def test_encode_text_fixes_isolated_digits_6_and_9(self) -> None:
		self.assertEqual(
			encode_text("6", expand_numbers=False, apply_polish_digit_fixes=True),
			encode_text("sześć", expand_numbers=False),
		)
		self.assertEqual(
			encode_text("9", expand_numbers=False, apply_polish_digit_fixes=True),
			encode_text("dziewięć", expand_numbers=False),
		)

	def test_encode_text_leaves_isolated_digits_when_polish_fix_is_disabled(self) -> None:
		self.assertEqual(encode_text("6", expand_numbers=False), b"6")
		self.assertEqual(encode_text("9", expand_numbers=False), b"9")

	def test_encode_text_does_not_fix_non_isolated_digits(self) -> None:
		self.assertEqual(encode_text("66", expand_numbers=False, apply_polish_digit_fixes=True), b"66")
		self.assertIn(b"6", encode_text("Za 6 dni", expand_numbers=False, apply_polish_digit_fixes=True))


if __name__ == "__main__":
	unittest.main()
