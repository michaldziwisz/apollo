# -*- coding: UTF-8 -*-
from __future__ import annotations

import unittest

from apollo2.languages import _LANGUAGES, get_charset, get_language
from apollo2.text import encode_text


class LanguagesTests(unittest.TestCase):
	def test_codes(self) -> None:
		for code, expected in {
			"00048": "pl_PL", "00044": "en_GB", "00001": "en_US", "00049": "de_DE", "10044": "cy_GB",
			"00353": "ga_IE", "10042": "sk_SK", "11042": "sk_SK", "01042": "cs_CZ", "00052": "es_419", "07095": "ru_RU",
			# Another version of a known language, an unknown country and damaged codes.
			"02048": "pl_PL", "00999": None, "0048": None, "0004x": None, "": None, None: None,
		}.items():
			with self.subTest(code=code):
				self.assertEqual(get_language(code), expected)

	def test_every_charset_keeps_ascii_and_never_adds_commands(self) -> None:
		for code in _LANGUAGES:
			with self.subTest(code=code):
				charset = get_charset(code)
				self.assertEqual(encode_text("Test 12, a@I+ b!", expand_numbers=False, charset=charset), b"Test 12, a I+ b!")
				data = encode_text("".join(map(chr, range(0xA0, 0x500))), expand_numbers=False, charset=charset)
				self.assertFalse(set(data) & {0x40, 0x7F, *range(0x20)})

	def test_letters(self) -> None:
		for text, code, expected in (
			("Käse, Öl, süß", "00049", b"K\x84se, \x99l, s\x81\xe1"),
			("Käse, süß", "00044", b"K\x84se, s\x81ss"),
			("smörgås", "00046", b"sm\x94rg\x86s"),
			("Äiti", "00358", b"\x8eiti"),
			("čaj", "10042", b"\x87aj"),
			("não", "00351", b"n\x84o"),
			("да", "00007", "да".encode("cp855")),
			("και", "00030", "και".encode("cp737")),
			# Without a known set, the basic letter is the closest one.
			("čaj", "00042", b"caj"),
			("źle", "00044", b"zle"),
		):
			with self.subTest(text=text, code=code):
				self.assertEqual(encode_text(text, expand_numbers=False, charset=get_charset(code)), expected)


if __name__ == "__main__":
	unittest.main()
