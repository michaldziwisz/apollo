# -*- coding: UTF-8 -*-
"""Symulowany Apollo i podpórki NVDA. Nie dotyka prawdziwych portów.

Autor symulatora: Kamil Żak. Wariant do testów repozytorium i paczki.

Zachowanie urządzenia odtwarza zapis z prawdziwego egzemplarza z 15 listopada 2026: cyfry licznika
w odwrotnej kolejności, status T (mówi) i M (milczy). Pomiar z 27 grudnia 2026: znacznik bez tekstu czeka
w buforze ze statusem T, a po Control+X licznik pokazuje 1 do następnego znacznika. Wybór kości go zeruje.
"""
import builtins
import logging
from pathlib import Path
import queue
import re
import sys
import threading
import time
from types import ModuleType

DODATEK = Path(__file__).resolve().parents[1] / "addon"
LISTA_Z_URZADZENIA = (
    b"L70E0" + b"00044002020505" + b"00048002020103" + b"00049002020407" + b"00044002020505" * 4 + b"\r"
)


class Apollo:
    """Urządzenie za przejściówką."""

    def __init__(self, tryby=("native", "software"), jezyki=LISTA_Z_URZADZENIA, odwrotnie=True, zalegly=0,
                 separator=False, znaki_na_sekunde=60.0, opoznienie=0.0, rozruch=0.0):
        self.tryby, self.jezyki, self.odwrotnie = tryby, jezyki, odwrotnie
        self.zalegly, self.separator, self.tempo = zalegly, separator, znaki_na_sekunde
        self.opoznienie, self.rozruch = opoznienie, rozruch
        self.wlaczony = True
        self.blokada = threading.RLock()
        self.wejscie = bytearray()
        self.mowa = []  # (koniec, znacznik czy tekst)
        self.koniec_mowy = 0.0
        self.po_wyciszeniu = False
        self.czekajace = 0  # znaczniki, po których nie było jeszcze tekstu ani CR
        self.znaczniki = []  # chwile, w których znacznik zostaje minięty
        self.wypowiedziane = []  # (początek, koniec, tekst)
        self.odrzuc_slot = None
        self.rom_tekstu = []
        self.otwarty_wiersz = False
        self.odebrane = bytearray()
        self.rom = None
        self.odpowiedz_rom = True
        self.wariant = b"I"
        self.wyciszenia = 0

    def odbierz(self, dane):
        """Zwraca listę (kiedy, odpowiedź)."""
        with self.blokada:
            self.odebrane += dane
            self.wejscie += dane
            if b"\x18" in dane:
                # Control+X działa natychmiast i opróżnia bufor, także urwane polecenie.
                del self.wejscie[: self.wejscie.rindex(b"\x18")]
            odpowiedzi = []
            while self._krok(odpowiedzi):
                pass
            return odpowiedzi

    def _licznik(self):
        teraz = time.monotonic()
        self.znaczniki = [z for z in self.znaczniki if z > teraz]
        ile = len(self.znaczniki) + self.czekajace + self.zalegly + self.po_wyciszeniu
        cyfry = f"{ile:02X}"
        return ((cyfry[::-1] if self.odwrotnie else cyfry) + ("T" if teraz < self.koniec_mowy or self.czekajace else "M")).encode()

    def _przepusc(self, teraz):
        self.znaczniki += [max(self.koniec_mowy, teraz)] * self.czekajace
        self.czekajace = 0

    def _krok(self, odpowiedzi):
        b = self.wejscie
        if not b:
            return False
        teraz = time.monotonic() + self.opoznienie
        if b[0] == 0x18:
            self.otwarty_wiersz = False
            self.wyciszenia += 1
            self.koniec_mowy, self.znaczniki, self.czekajace, self.po_wyciszeniu = 0.0, [], 0, True
            if self.wypowiedziane and self.wypowiedziane[-1][1] > teraz:
                self.wypowiedziane[-1] = (*self.wypowiedziane[-1][:1], teraz, self.wypowiedziane[-1][2])
            del b[0]
            return True
        if b[0] != 0x40:
            koniec = min([i for i in (b.find(b"@"), b.find(b"\x18"), b.find(b"\r")) if i >= 0] or [-1])
            if koniec < 0:
                return False
            tekst = bytes(b[:koniec]).strip()
            del b[: max(koniec, 0)]
            if tekst:
                self._przepusc(teraz)
                poczatek = max(teraz + (self.rozruch if self.koniec_mowy < teraz else 0), self.koniec_mowy)
                self.koniec_mowy = poczatek + len(tekst) / self.tempo
                self.wypowiedziane.append((poczatek, self.koniec_mowy, tekst))
                self.rom_tekstu.append((self.rom, tekst))
                self.otwarty_wiersz = True
            if b and b[0] == 0x0D:
                self._przepusc(teraz)
                self.otwarty_wiersz = False
                del b[0]
            return True
        if b[:3] in (b"@I?", b"@1?") and b[1:2] != self.wariant:
            del b[:3]
            return True
        if b[:3] == b"@" + self.wariant + b"?":
            if self.separator and len(b) < 4:
                return False
            del b[: 4 if self.separator else 3]
            odpowiedzi.append((teraz, b"I" + self._licznik()))
            return True
        if len(b) >= 4 and b[:3] == b"@" + self.wariant + b"+":
            del b[:4]
            self.czekajace += 1
            self.po_wyciszeniu = False
            return True
        if b[:2] == b"@L":
            if len(b) < 3:
                return False
            enter = b[2] == 0x0D
            del b[:3]
            if not enter:
                odpowiedzi.append((teraz, b"\x15"))
            elif self.jezyki:
                odpowiedzi.append((teraz + 0.03, self.jezyki))
            return True
        if b[:3] == b"@=?":
            del b[:3]
            if self.odpowiedz_rom:
                odpowiedzi.append((teraz, f"={self.rom or '1'}0".encode()))
            return True
        m = re.match(rb"@=(\d), ", b)
        if m:
            if self.otwarty_wiersz:
                raise AssertionError("ROM switch before end of line")
            if self.odrzuc_slot == m[1].decode():
                self.odrzuc_slot = None
                odpowiedzi.append((teraz, b"\x15"))
                del b[: m.end()]
                return True
            self.rom = m[1].decode()
            if self.koniec_mowy <= teraz:
                self.czekajace, self.po_wyciszeniu, self.znaczniki = 0, False, []
            del b[: m.end()]
            return True
        m = re.match(rb"@[^I=L][^@\x18\r ]*[ ]", b)
        if m:
            del b[: m.end()]
            return True
        return False


class Port:
    """Zastępuje serial.Serial."""

    urzadzenia = {}
    zajete_do = {}
    otwierane = []
    zawieszone = set()
    odlaczone = set()

    def __init__(self, port=None, **opcje):
        self.port, self.baudrate = port, opcje["baudrate"]
        self.timeout, self.write_timeout = opcje["timeout"], opcje["write_timeout"]
        self.is_open, self.rts, self.dtr, self._rs485 = False, True, False, None
        self.bufor, self.zapisane, self.out_waiting = [], [], 0

    @property
    def rs485_mode(self):
        return self._rs485

    @rs485_mode.setter
    def rs485_mode(self, wartosc):
        self._rs485 = wartosc

    def open(self):
        if self.port in Port.zawieszone:
            time.sleep(6)
        if self.port in Port.odlaczone or self.port not in Port.urzadzenia:
            raise OSError(f"could not open port '{self.port}': FileNotFoundError(2, 'Nie można odnaleźć pliku.')")
        if time.monotonic() < Port.zajete_do.get(self.port, 0) or any(p.port == self.port and p.is_open for p in Port.otwierane):
            raise OSError(f"could not open port '{self.port}': PermissionError(13, 'Odmowa dostępu.', None, 5)")
        self.is_open = True
        Port.otwierane.append(self)

    def _sprawdz(self):
        if self.port in Port.odlaczone:
            raise OSError("ClearCommError failed")
        if not self.is_open:
            raise OSError("port zamknięty")

    def _tryb(self):
        return "native" if self._rs485 is not None else self.rts_mode

    def write(self, dane):
        self._sprawdz()
        self.zapisane.append((time.monotonic(), bytes(dane)))
        time.sleep(len(dane) * 10 / 9600)
        urzadzenie = Port.urzadzenia[self.port]
        if urzadzenie is not None and urzadzenie.wlaczony:
            slychac = self._tryb() in urzadzenie.tryby
            for kiedy, odpowiedz in urzadzenie.odbierz(dane):
                if slychac:
                    self.bufor += [(kiedy + (i + 1) * 0.00104, bytes([b])) for i, b in enumerate(odpowiedz)]
        return len(dane)

    def read(self, size=1):
        wynik, koniec = b"", time.monotonic() + (self.timeout or 0)
        while len(wynik) < size:
            self._sprawdz()
            if self.bufor and self.bufor[0][0] <= time.monotonic():
                wynik += self.bufor.pop(0)[1]
            elif time.monotonic() >= koniec:
                break
            else:
                time.sleep(0.001)
        return wynik

    def flush(self):
        pass

    def reset_input_buffer(self):
        self._sprawdz()
        self.bufor.clear()

    def reset_output_buffer(self):
        pass

    def close(self):
        self.is_open = False


def _modul(nazwa, **pola):
    modul = ModuleType(nazwa)
    vars(modul).update(pola)
    sys.modules[nazwa] = modul
    return modul


class SynthDriver:
    @staticmethod
    def VoiceSetting(*args, **kwargs):
        return object()

    RateSetting = PitchSetting = VolumeSetting = InflectionSetting = VoiceSetting

    def initSettings(self):
        if "apollo2" in KONFIG["speech"]:
            self.loadSettings()
        else:
            KONFIG["speech"]["apollo2"] = {}

    def loadSettings(self, onlyChanged=False):
        for nazwa, wartosc in ustawienia().items():
            if hasattr(type(self), f"_set_{nazwa}"):
                getattr(self, f"_set_{nazwa}")(wartosc)

    def terminate(self):
        pass

    def __getattr__(self, nazwa):
        # NVDA tworzy właściwości z metod _get_*.
        metoda = getattr(type(self), "_get_" + nazwa, None)
        if metoda is None:
            raise AttributeError(nazwa)
        return metoda(self)

    @staticmethod
    def _percentToParam(p, a, b):
        return int(round(p / 100 * (b - a) + a))

    @staticmethod
    def _paramToPercent(v, a, b):
        return int(round((v - a) / (b - a) * 100))


class Powiadomienie:
    def __init__(self):
        self.zdarzenia = queue.Queue()
        self.odbiorca = None

    def notify(self, **pola):
        self.zdarzenia.put((time.monotonic(), pola.get("index")))
        if self.odbiorca:
            self.odbiorca(pola.get("index"))


class Konfiguracja(dict):
    zapisy = 0

    def save(self):
        self.zapisy += 1


class IndexCommand:
    def __init__(self, index):
        self.index = index


class PitchCommand:
    def __init__(self, offset=0):
        self.offset, self.multiplier = offset, None

class LangChangeCommand:
    def __init__(self, lang):
        self.lang = lang


builtins._ = str
KONFIG = Konfiguracja(speech={})
JEZYK = ["pl_PL"]
PORTY = []
indeks, koniec = Powiadomienie(), Powiadomienie()
dziennik = logging.getLogger("apollo")
dziennik.debugWarning = dziennik.debug


def ustawienia():
    return KONFIG["speech"].setdefault("apollo2", {})


_modul("addonHandler", initTranslation=lambda: None)
_modul("autoSettingsUtils", __path__=[])
_modul("autoSettingsUtils.driverSetting", BooleanDriverSetting=SynthDriver.VoiceSetting, DriverSetting=SynthDriver.VoiceSetting)
_modul("autoSettingsUtils.utils", StringParameterInfo=lambda id, displayName: (id, displayName))
_modul("logHandler", log=dziennik)
_modul("config", conf=KONFIG)
_modul("languageHandler", getLanguage=lambda: JEZYK[0], getLanguageDescription=lambda j: j)
_modul("speech", __path__=[])
_modul("speech.commands", IndexCommand=IndexCommand, PitchCommand=PitchCommand, LangChangeCommand=LangChangeCommand,
       **{n: type(n, (), {}) for n in ("BreakCommand", "CharacterModeCommand", "EndUtteranceCommand")})
_modul("synthDriverHandler", SynthDriver=SynthDriver, VoiceInfo=lambda *a: a, synthDoneSpeaking=koniec,
       synthIndexReached=indeks, getSynth=lambda: None)
# Bez przełącznika sprzętowego: nawet zmienna środowiskowa nie otwiera portu.
PRAWDZIWY = False
_modul("serial", Serial=Port, SerialTimeoutException=TimeoutError)
sys.path.insert(0, str(DODATEK))
_modul("synthDrivers", __path__=[str(DODATEK / "synthDrivers")])
_modul("synthDrivers.apollo2.cserial", __path__=[])
_modul("synthDrivers.apollo2.cserial.rs485", RS485Settings=object)

from synthDrivers.apollo2 import driver as modul_sterownika  # noqa: E402

if (not Path(modul_sterownika.__file__).resolve().is_relative_to(DODATEK)
        or sys.modules["serial"].Serial is not Port):
    raise RuntimeError("Nieprawidłowa ścieżka sterownika lub atrap portów")
modul_sterownika._enumerateSerialPortsBounded = lambda: (tuple(PORTY), "symulacja")


def ustaw(porty, konfiguracja=None, jezyk="pl_PL"):
    """porty: {nazwa: (urządzenie albo None, opis)}"""
    Port.urzadzenia = {nazwa: u for nazwa, (u, _opis) in porty.items()}
    Port.zajete_do, Port.otwierane, Port.zawieszone, Port.odlaczone = {}, [], set(), set()
    PORTY[:] = [(nazwa, opis) for nazwa, (_u, opis) in porty.items()]
    KONFIG["speech"]["apollo2"] = dict({"driverConfigVersion": "3", "announceNvdaStartup": False}, **(konfiguracja or {}))
    JEZYK[0] = jezyk
    for p in (indeks, koniec):
        p.zdarzenia, p.odbiorca = queue.Queue(), None


def uruchom():
    sterownik = modul_sterownika.SynthDriver()
    sterownik.initSettings()
    czekaj(lambda: not sterownik._needsSettingsSync, 3, "ustawienia nie zostały wysłane")
    return sterownik


def czekaj(warunek, sekundy, opis):
    do = time.monotonic() + sekundy
    while time.monotonic() < do:
        if warunek():
            return
        time.sleep(0.005)
    raise AssertionError(opis)


def czytaj_wszystko(sterownik, fragmenty, limit=20, nastepny=None):
    """Podaje następny fragment dopiero po ostatnim znaczniku poprzedniego, tak jak NVDA."""
    zgloszone, gotowe = [], threading.Event()
    kolejka = queue.Queue()

    def wyslij(n):
        sterownik.speak([IndexCommand(n * 2 + 1), fragmenty[n], IndexCommand(n * 2 + 2)])

    indeks.odbiorca = lambda i: kolejka.put((time.monotonic(), i))
    wyslij(0)
    do = time.monotonic() + limit
    while time.monotonic() < do:
        try:
            kiedy, i = kolejka.get(timeout=0.1)
        except queue.Empty:
            continue
        zgloszone.append((kiedy, i))
        if i % 2 == 0:
            if i // 2 == len(fragmenty):
                gotowe.set()
                break
            time.sleep(0.01)  # główny wątek NVDA
            wyslij(i // 2)
    assert gotowe.is_set(), f"czytanie utknęło po znacznikach {[i for _, i in zgloszone]}"
    return zgloszone


def przerwy(urzadzenie):
    w = urzadzenie.wypowiedziane
    return [max(0.0, b[0] - a[1]) for a, b in zip(w, w[1:])]
