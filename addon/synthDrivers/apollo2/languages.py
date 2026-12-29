# -*- coding: UTF-8 -*-
"""The language ROMs of Dolphin Series 2 synthesizers.

The codes, languages and character sets come from the files of Dolphin's own SAM driver for Apollo 2, Juno and
Gemini (dsdNNNNN.ini, 2003). A code ends with the telephone code of a country. The first digit tells apart
languages of one country and the second one versions of a ROM.
"""
from __future__ import annotations

from typing import Optional

#: The language for NVDA, and Dolphin's number of the character set, if a file for this language was found.
_LANGUAGES: dict[str, tuple[str, Optional[str]]] = {
	"00001": ("en_US", "437"),
	"00007": ("ru_RU", "855"),
	"01007": ("ru_RU", "855"),
	"07095": ("ru_RU", "855"),
	"00020": ("ar_EG", None),
	"00030": ("el_GR", "737"),
	"00031": ("nl_NL", "437"),
	"00033": ("fr_FR", "437"),
	"00034": ("es_ES", None),
	"10034": ("ca_ES", "437"),
	"00036": ("hu_HU", None),
	# Dolphin: "Serbo-Croat (codepage 852)" and "Croatian (codepage 437)".
	"00038": ("hr_HR", "852"),
	"10038": ("hr_HR", "437"),
	"00039": ("it_IT", "437"),
	"00040": ("ro_RO", None),
	"00042": ("cs_CZ", None),
	"01042": ("cs_CZ", None),
	"10042": ("sk_SK", "895"),
	"11042": ("sk_SK", "895"),
	"00044": ("en_GB", "437"),
	"10044": ("cy_GB", None),
	"00045": ("da_DK", None),
	"00046": ("sv_SE", "850"),
	"00047": ("nb_NO", None),
	"00048": ("pl_PL", "123"),
	"00049": ("de_DE", "850"),
	# Latin American Spanish.
	"00052": ("es_419", "850"),
	"00055": ("pt_BR", None),
	"00060": ("ms_MY", None),
	"00062": ("id_ID", None),
	"00064": ("mi_NZ", None),
	"00081": ("ja_JP", None),
	"00090": ("tr_TR", None),
	"00091": ("hi_IN", None),
	"00245": ("sw_KE", None),
	"00351": ("pt_PT", "860"),
	"00353": ("ga_IE", None),
	"00354": ("is_IS", None),
	"00356": ("mt_MT", None),
	# Dolphin calls this set 358. Its letters have the same codes in the usual set.
	"00358": ("fi_FI", "437"),
	"00359": ("bg_BG", None),
	"00370": ("lt_LT", None),
	"00386": ("sl_SI", None),
	"00972": ("he_IL", None),
	# Not in Dolphin's list, but unambiguous.
	"00041": ("de_CH", "850"),
	"00043": ("de_AT", "850"),
	"00380": ("uk_UA", None),
	"00420": ("cs_CZ", None),
	"00421": ("sk_SK", None),
}


def _find(code: Optional[str]) -> tuple[Optional[str], Optional[str]]:
	if not code or len(code) != 5 or not code.isdigit():
		return None, None
	# An unknown version of a known language is still the same language.
	return _LANGUAGES.get(code) or _LANGUAGES.get(f"{code[0]}0{code[2:]}") or (None, None)


def get_language(code: Optional[str]) -> Optional[str]:
	"""The language of a ROM with its regional variant, as NVDA writes it."""
	return _find(code)[0]


def get_charset(code: Optional[str]) -> Optional[str]:
	"""The character set of a ROM. Without it, only basic Latin letters are safe."""
	return _find(code)[1]
