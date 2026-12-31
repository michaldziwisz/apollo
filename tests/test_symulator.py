# -*- coding: UTF-8 -*-
"""Testy dodatku na symulowanym Apollo. Każdy test działa w osobnym procesie, kilka naraz.

Autor pierwotnych prób: Kamil Żak. Uruchomienie z katalogu projektu:
python tests/test_symulator.py
python tests/test_symulator.py nazwa
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import time
import threading
import unittest
from statistics import median


def polacz(porty, konfiguracja=None, jezyk="pl_PL"):
    s.ustaw(porty, konfiguracja, jezyk)
    start = time.monotonic()
    sterownik = s.uruchom()
    return sterownik, time.monotonic() - start


def port_na_plycie():
    a = s.Apollo(tryby=("native", "software"))
    d, _ = polacz({"COM1": (a, "Port komunikacyjny (COM1)")})
    assert d._getSerial().rts_mode == "native" and a.rom == "2", a.rom
    d.terminate()


def prolific_na_innym_porcie():
    a = s.Apollo(tryby=("software",))
    d, czas = polacz({"COM1": (None, "Port komunikacyjny"), "COM7": (a, "Prolific USB-to-Serial Comm Port (COM7)")})
    assert (d._getSerial().port, d._getSerial().rts_mode) == ("COM7", "software")
    assert s.ustawienia()["lastDetectedPort"] == "COM7" and s.ustawienia()["lastRtsMode"] == "software"
    d.terminate()
    d2 = s.uruchom()
    d2.terminate()
    assert czas < 4


def kabel_bez_rts():
    a = s.Apollo(tryby=("high",))
    d, _ = polacz({"COM4": (a, "USB-SERIAL CH340 (COM4)")})
    assert d._getSerial().rts_mode == "high"
    d.terminate()


def wiele_portow_i_zawieszony():
    a = s.Apollo(tryby=("software",), opoznienie=0.02)
    porty = {f"COM{n}": (None, "USB Serial Port") for n in range(1, 9)}
    porty["COM12"] = (a, "USB Serial Port (COM12)")
    porty["COM3"] = (None, "Standardowy port szeregowy przez łącze Bluetooth (COM3)")
    s.ustaw(porty)
    s.Port.zawieszone = {"COM2", "COM3"}
    start = time.monotonic()
    d = s.uruchom()
    assert d._getSerial().port == "COM12" and time.monotonic() - start < 3
    assert not any(p.port == "COM3" for p in s.Port.otwierane), "Bluetooth bez potrzeby"
    s.czekaj(lambda: sum(p.is_open for p in s.Port.otwierane) == 1, 2, "inne porty zostały otwarte")
    d.terminate()


def port_chwilowo_zajety():
    a = s.Apollo()
    s.ustaw({"COM3": (a, "")}, {"port": "COM3"})
    s.Port.zajete_do["COM3"] = time.monotonic() + 0.6
    s.uruchom().terminate()


def zmieniony_numer_portu():
    a = s.Apollo(tryby=("software",))
    d, _ = polacz({"COM9": (a, "Prolific")}, {"port": "auto", "lastDetectedPort": "COM3"})
    assert d._getSerial().port == "COM9" and s.ustawienia()["port"] == "auto"
    d.terminate()


def brak_urzadzenia():
    s.ustaw({"COM1": (None, ""), "COM5": (None, "")})
    start = time.monotonic()
    try:
        s.uruchom()
    except RuntimeError as e:
        assert "COM5: silent" in str(e), e
    else:
        raise AssertionError("połączono bez urządzenia")
    assert time.monotonic() - start < 4.5
    s.czekaj(lambda: not any(p.is_open for p in s.Port.otwierane), 1, "port został otwarty")


def echo_i_zaklocenia():
    """Kabel zwracający własne znaki albo inne urządzenie nie może udawać Apollo."""
    for falszywy in (lambda dane: dane, lambda dane: b"I0?", lambda dane: b"\x15\xff\x00"):
        a = s.Apollo(tryby=("native", "software", "high"))
        a.odbierz = lambda dane, f=falszywy: [(time.monotonic(), f(dane))]
        s.ustaw({"COM2": (a, "")})
        try:
            s.uruchom()
        except RuntimeError:
            continue
        raise AssertionError("fałszywe wykrycie")

def inne_kosci_rom():
    pl_pierwszy = b"L20E0" + b"00048002020103" + b"00044002020505\r"
    a = s.Apollo(jezyki=pl_pierwszy)
    d, _ = polacz({"COM1": (a, "")}, {"rom": "auto"})
    assert a.rom == "1" and d._shouldApplyPolishDigitFixes()
    d.terminate()
    tylko_ang = s.Apollo(jezyki=b"L10E0" + b"00044002020505\r")
    d, _ = polacz({"COM1": (tylko_ang, "")})
    assert tylko_ang.rom is None, "nie wolno wybierać kości, której nie ma"
    assert not d._shouldApplyPolishDigitFixes()
    d.terminate()
    # Ręczny wybór kości, której nie ma w tym egzemplarzu.
    d, _ = polacz({"COM1": (s.Apollo(jezyki=pl_pierwszy), "")}, {"rom": "4"})
    assert d._getEffectiveRom() is None and d.rom == "4"
    d.terminate()


def rom_z_prawdziwej_listy():
    a = s.Apollo()
    d, _ = polacz({"COM1": (a, "")}, jezyk="de")
    assert a.rom == "3"
    assert [k for k in d._get_availableRoms()] == ["auto", "1", "2", "3"], d._get_availableRoms()
    d.terminate()


def urzadzenie_bez_listy_rom():
    a = s.Apollo(jezyki=None)
    d, _ = polacz({"COM1": (a, "")})
    assert a.rom is None and not d._shouldApplyPolishDigitFixes()
    assert not a.wypowiedziane, a.wypowiedziane
    s.czytaj_wszystko(d, ["Ala ma kota i psa."])
    d.terminate()


def migracja_ustawien():
    a = s.Apollo()
    d, _ = polacz({"COM1": (a, "")}, {"rom": "1", "driverConfigVersion": "2"})
    assert a.rom == "1" and s.ustawienia()["rom"] == "1"
    d.terminate()
    a = s.Apollo()
    d, _ = polacz({"COM1": (a, "")}, {"rom": "1"})
    assert a.rom == "1", "ręczny wybór angielskiego musi zostać"
    d.terminate()


AKAPITY = [
    "Pierwszy akapit jest dosyć długi, żeby sterownik zdążył kilka razy odczytać licznik.",
    "Drugi, krótszy.",
    "Trzeci akapit ma kwotę 12 000 złotych oraz datę, a potem kończy się zwyczajnie, jak każdy inny.",
    "Koniec.",
]


def _czytanie(plynnie):
    """Sprawdza oba końce każdego akapitu i tempo odpytywania."""
    a = s.Apollo(tryby=("software",), rozruch=0.05)
    d, _ = polacz({"COM3": (a, "")}, {"fluentReading": plynnie, "rate": 75})
    a.wypowiedziane.clear()
    a.wyciszenia = 0
    zgloszone = s.czytaj_wszystko(d, AKAPITY)
    s.czekaj(lambda: not d._isSpeaking, 5, "brak końca mowy")
    assert [i for _, i in zgloszone] == list(range(1, 9)), zgloszone
    assert a.wyciszenia == 0, "zbędne wyciszenie"
    # Początek każdego akapitu zgłaszany dopiero, gdy słychać ten akapit.
    poczatki = {}
    reszta = list(AKAPITY)
    for start, _k, tekst in a.wypowiedziane:
        if reszta and tekst[:6] == s.modul_sterownika.encode_text(reszta[0], expand_numbers=False)[:6]:
            poczatki[len(AKAPITY) - len(reszta)] = start
            reszta.pop(0)
    for kiedy, i in zgloszone:
        if i % 2:
            roznica = kiedy - poczatki[i // 2]
            assert -0.02 <= roznica < 0.35, (plynnie, i, roznica)
        else:
            koniec = a.wypowiedziane[i // 2 - 1][1]
            assert kiedy >= koniec, (plynnie, i, kiedy - koniec)
    sondy = [t for t, dane in d._getSerial().zapisane if dane.strip() == b"@I?"]
    odstep = median(b - a for a, b in zip(sondy, sondy[1:]))
    d.terminate()
    najdluzsza = max(s.przerwy(a))
    print(f"najdłuższa przerwa {najdluzsza * 1000:.0f} ms, mediana odstępów sond {odstep * 1000:.0f} ms")
    return odstep


def czytanie_bez_wyprzedzania():
    assert _czytanie(False) >= 0.06


def czytanie_plynne():
    assert _czytanie(True) < 0.06

def _licznik(**opcje):
    a = s.Apollo(**opcje)
    d, _ = polacz({"COM1": (a, "")}, {"rate": 75})
    zgloszone = s.czytaj_wszystko(d, AKAPITY[:3])
    s.czekaj(lambda: not d._isSpeaking, 5, "brak końca mowy")
    assert [i for _, i in zgloszone] == list(range(1, 7)), (opcje, zgloszone)
    d.terminate()


def licznik_zwykla_kolejnosc():
    _licznik(odwrotnie=False)


def licznik_z_zaleglym_znacznikiem():
    """Zapis z 15 listopada: licznik stale o jeden za duży."""
    _licznik(zalegly=1)


def licznik_z_separatorem():
    _licznik(separator=True)


def licznik_wolna_przejsciowka():
    _licznik(opoznienie=0.03)

def puste_i_krotkie():
    a = s.Apollo()
    d, _ = polacz({"COM1": (a, "")})
    zgloszone = s.czytaj_wszystko(d, [" ", "a", " ", "Tak."], limit=5)
    assert [i for _, i in zgloszone] == list(range(1, 9))
    d.terminate()


def przerwanie_mowy():
    a = s.Apollo(tryby=("software",))
    d, _ = polacz({"COM3": (a, "")}, {"rate": 75})
    d.speak([s.IndexCommand(1), AKAPITY[0] * 3, s.IndexCommand(2)])
    s.czekaj(lambda: a.wypowiedziane, 2, "nie mówi")
    przed = a.wyciszenia
    start = time.monotonic()
    d.cancel()
    s.czekaj(lambda: a.wyciszenia > przed, 0.3, "brak wyciszenia")
    czas = time.monotonic() - start
    s.czekaj(lambda: s.koniec.zdarzenia.qsize(), 1, "brak końca mowy")
    assert all(i != 2 for _, i in s.indeks.zdarzenia.queue), "zgłoszono koniec przerwanej mowy"
    assert [i for _, i in s.czytaj_wszystko(d, AKAPITY[1:3])] == [1, 2, 3, 4]
    print(f"wyciszenie po {czas * 1000:.0f} ms")
    d.terminate()


def odlaczenie_usb():
    a = s.Apollo(tryby=("software",))
    d, _ = polacz({"COM3": (a, "")})
    s.Port.odlaczone = {"COM3"}
    PORTY = list(s.PORTY)
    s.PORTY.clear()
    s.czekaj(lambda: d._getSerial() is None, 2, "nie zauważono odłączenia")
    s.Port.odlaczone = set()
    s.Port.urzadzenia["COM8"] = a
    s.PORTY[:] = [("COM8", PORTY[0][1])]
    a.wypowiedziane.clear()
    d.speak([s.IndexCommand(1), "Wróciłem po podłączeniu.", s.IndexCommand(2)])
    s.czekaj(lambda: a.wypowiedziane, 8, "nie wznowiono mowy")
    assert d._getSerial().port == "COM8"
    d.terminate()


def wylaczenie_w_trakcie():
    a = s.Apollo()
    d, _ = polacz({"COM1": (a, "")})
    d.speak([s.IndexCommand(1), AKAPITY[0] * 5, s.IndexCommand(2)])
    s.czekaj(lambda: a.wypowiedziane, 2, "nie mówi")
    a.wlaczony = False
    s.czekaj(lambda: s.koniec.zdarzenia.qsize(), 6, "NVDA czeka bez końca")
    a.wlaczony, a.rom, a.koniec_mowy, a.znaczniki = True, None, 0.0, []
    s.czekaj(lambda: d._getSerial() is not None and a.rom == "2", 8, "nie połączono ponownie z polską kością")
    d.terminate()


def przelaczanie_tam_i_z_powrotem():
    a = s.Apollo(tryby=("software",))
    s.ustaw({"COM1": (None, ""), "COM3": (a, "")})
    for _ in range(4):
        d = s.uruchom()
        s.czytaj_wszystko(d, ["Dzień dobry."])
        d.terminate()
        assert not any(p.is_open for p in s.Port.otwierane)


def znaki_i_liczby():
    from synthDrivers.apollo2.text import encode_text

    def k(t):
        return encode_text(t, expand_numbers=False)
    assert k("Zażółć") == b"Za\xa7\xa2\x92\x8d"
    assert k("łąka") == b"\x92\x86ka"
    assert k("„Tak” – rzekł…") == b'"Tak" - rzek\x92...'
    assert k("it’s café, Müller, Straße") == b"it's cafe, Muller, Strasse"
    assert k("o\u0301sma") == b"\xa2sma", "litera złożona z dwóch znaków"
    assert k("ok 😀!") == b"ok  !"
    assert k("½ kg, 5½, ¾") == b"1/2 kg, 5 1/2, 3/4"
    assert b"@" not in k("＠I? ﹫J @V2")


def okno_polaczenia():
    import globalPlugins.apollo2 as okno

    okno.config = sys.modules["config"]
    okno.synthDriverHandler = sys.modules["synthDriverHandler"]
    a = s.Apollo(tryby=("software",))
    s.ustaw({"COM1": (None, ""), "COM6": (a, "")})
    okno._getComPorts = lambda: [("auto", "")] + list(s.PORTY)
    port, komunikat = okno._testApolloConnection(port="auto", baud=9600)
    assert port == "COM6" and "COM6" in komunikat, komunikat
    d = s.uruchom()
    okno.synthDriverHandler.getSynth = lambda: d
    assert okno._testApolloConnection(port="auto", baud=9600)[0] == "COM6", "test przy działającym Apollo"
    okno.synthDriverHandler.getSynth = lambda: None
    port, komunikat = okno._testApolloConnection(port="COM6", baud=9600)
    assert port is None and "another program" in komunikat, komunikat
    d.terminate()
    port, komunikat = okno._testApolloConnection(port="COM1", baud=9600)
    assert port is None and "switched on" in komunikat, komunikat
    s.ustaw({})
    assert "No serial port" in okno._testApolloConnection(port="auto", baud=9600)[1]


def zgloszenia_stylow():
    """Zmiana wysokości w środku i tekst bez końcowego znacznika nie mogą zgubić znaczników."""
    a = s.Apollo()
    d, _ = polacz({"COM1": (a, "")})
    d.speak([s.IndexCommand(1), "Zwykły tekst ", s.PitchCommand(20), "Wyższy tekst na końcu", s.IndexCommand(2)])
    s.czekaj(lambda: s.koniec.zdarzenia.qsize(), 5, "brak końca")
    d.speak(["Tekst bez znacznika NVDA."])
    s.czekaj(lambda: s.koniec.zdarzenia.qsize() == 2, 5, "brak drugiego końca")
    assert [i for _, i in list(s.indeks.zdarzenia.queue)] == [1, 2]
    d.terminate()


def zapowiedz_przy_starcie():
    """Zapowiedź idzie przez tłumaczenie: bez tłumaczenia jest po angielsku."""
    a = s.Apollo()
    d, _ = polacz({"COM1": (a, "")}, {"announceNvdaStartup": True})
    s.modul_sterownika._nvdaStartupAnnounced = False
    d.speak([s.IndexCommand(1), "NVDA", s.IndexCommand(2)])
    s.czekaj(lambda: s.koniec.zdarzenia.qsize(), 5, "brak końca")
    assert b"Loading NVDA" in a.odebrane and "Ładowanie".encode("cp1250")[1:] not in a.odebrane
    d.terminate()


def port_reczny_nie_przechodzi_na_auto():
    a = s.Apollo()
    s.ustaw({"COM9": (a, "")}, {"port": "COM3", "lastDetectedPort": "COM9"})
    try:
        s.uruchom()
    except RuntimeError:
        assert not a.odebrane and s.ustawienia()["port"] == "COM3"
    else:
        raise AssertionError("ręcznie wybrano inny port")


def obce_urzadzenie():
    obce, apollo = s.Apollo(tryby=("native", "software", "high")), s.Apollo(opoznienie=0.05)
    def odpowiedz(dane):
        obce.odebrane.extend(dane)
        return [(time.monotonic(), b"DEVICE READY")]
    obce.odbierz = odpowiedz
    d, _ = polacz({"COM1": (obce, ""), "COM4": (apollo, "")})
    assert not d.fluentReading
    s.czytaj_wszystko(d, ["TEST"])
    assert b"TEST" in apollo.odebrane and b"TEST" not in obce.odebrane
    assert b"\x18" not in obce.odebrane and b"@I+" not in obce.odebrane
    d.terminate()


def stary_protokol():
    a = s.Apollo()
    a.wariant = b"1"
    d, _ = polacz({"COM1": (a, "")})
    assert a.odebrane.index(b"@I?") < a.odebrane.index(b"@1?")
    assert b"@1+" in a.odebrane
    a.odebrane.clear()
    s.czytaj_wszystko(d, ["Pierwszy.", "Drugi."], limit=5)
    assert b"@1+" in a.odebrane and b"@1?" in a.odebrane and b"@I" not in a.odebrane
    d.terminate()


def potwierdzenie_rom():
    a = s.Apollo()
    a.odpowiedz_rom = False
    d, _ = polacz({"COM1": (a, "")}, {"expandNumbers": True})
    assert not d._shouldApplyPolishDigitFixes()
    s.czytaj_wszystko(d, ["6"])
    assert a.wypowiedziane[-1][2] == b"6"
    d.terminate()


_POLSKA_LISTA = b"L70E0" + b"00048002020103" * 7 + b"\r"


def _odpowiedzi(a, polecenie, *proby):
    """Zastąp tylko wskazane odpowiedzi. Każda próba to pary (opóźnienie, bajty) lub cisza."""
    odbierz = a.odbierz
    pozostale = iter(proby)

    def odpowiedz(dane):
        zwykle = odbierz(dane)
        if dane == polecenie:
            fragmenty = next(pozostale, None)
            if fragmenty is not None:
                teraz = time.monotonic()
                return [(teraz + opoznienie, bajty) for opoznienie, bajty in fragmenty]
        return zwykle

    a.odbierz = odpowiedz


def _sprawdz_liczby(d, a, polski):
    # Osobne wypowiedzi NVDA. Wzorzec to bajty Apollo, nie wynik badanego kodera.
    przed = len(a.wypowiedziane)
    oczekiwane = []
    for rozwijaj in (True, False):
        d._set_expandNumbers(rozwijaj)
        liczba = b"sto dwadzie\x9ecia trzy" if rozwijaj else b"123"
        bajty = (b"sze\x9e\x8d", b"dziewi\x91\x8d", liczba) if polski else (b"6", b"9", b"123")
        for tekst, wynik in zip(("6", "9", "123"), bajty):
            d.speak([tekst, s.IndexCommand(len(oczekiwane) + 1)])
            oczekiwane.append(wynik)
    s.koniec.zdarzenia.get(timeout=4)
    teksty = [t for _, _, t in a.wypowiedziane[przed:]]
    assert teksty == oczekiwane, (teksty, oczekiwane)
    assert [s.indeks.zdarzenia.get_nowait()[1] for _ in oczekiwane] == list(range(1, 7))
    assert s.indeks.zdarzenia.empty()


def rom_pierwsza_odpowiedz_i_restart():
    a = s.Apollo(tryby=("software",), jezyki=_POLSKA_LISTA)
    s.ustaw({"COM3": (a, "Prolific")}, {"rom": "auto", "expandNumbers": True, "lastRtsMode": "software"})
    # Cisza, ślad B80 przed opóźnionym =10, podział dłuższy niż timeout portu, urwana ramka.
    for proby, ile in (([[]], 2), ([[(0, b"B80")], [(0, b"=1"), (0.075, b"0")]], 2),
                       ([[(0, b"=1"), (0.075, b"0")]], 1), ([[(0, b"=1")]], 2)):
        a.odebrane.clear()
        _odpowiedzi(a, b"@=? ", *proby)
        d = s.modul_sterownika.SynthDriver()
        d.initSettings()
        _sprawdz_liczby(d, a, True)
        assert a.odebrane.count(b"@=? ") == ile, a.odebrane
        assert a.odebrane.count(b"@L\r") == a.odebrane.count(b"@=1,") == a.odebrane.count(b"@J ") == 1
        d.terminate()


def rom_awaria_slotu_i_powrot():
    s.modul_sterownika._ROM_INFO_REQUEST_MIN_INTERVAL_SECONDS = 0.4
    a = s.Apollo(jezyki=b"L10E000048002020103\r")
    # Nieprawidłowa odpowiedź, slot spoza listy, brak odpowiedzi w bezczynności.
    _odpowiedzi(a, b"@=? ", [(0, b"=X0")], [(0, b"=70")], [])
    with unittest.TestCase().assertLogs(s.dziennik, level="INFO") as log:
        d, _ = polacz({"COM3": (a, "")})
        assert not d._shouldApplyPolishDigitFixes()
        _sprawdz_liczby(d, a, False)
        assert a.odebrane.count(b"@=? ") == 2, a.odebrane
        s.czekaj(d._shouldApplyPolishDigitFixes, 3, "nie ponowiono pytania o aktywną kość")
        _sprawdz_liczby(d, a, True)
        assert a.odebrane.count(b"@=? ") == 4
        assert a.odebrane.count(b"@L\r") == a.odebrane.count(b"@=1,") == a.odebrane.count(b"@J ") == 1
        assert a.wyciszenia == 1
        d.terminate()
    assert sum("ROM target: 1" in wpis for wpis in log.output) == 1, log.output
    assert sum("ROM not confirmed" in wpis for wpis in log.output) == 1, log.output
    assert sum("confirmed ROM 1" in wpis for wpis in log.output) == 1, log.output


def rom_opoznienie_przed_pierwsza_fraza():
    a = s.Apollo(tryby=("software",), jezyki=_POLSKA_LISTA)
    # Odpowiedź dopiero pod koniec czasu przewidzianego na ponowienie.
    _odpowiedzi(a, b"@=? ", [], [(0.22, b"=10")])
    s.ustaw({"COM3": (a, "")}, {"expandNumbers": True, "lastRtsMode": "software"})
    d = s.modul_sterownika.SynthDriver()
    try:
        d.initSettings()
        _sprawdz_liczby(d, a, True)
        assert a.odebrane.count(b"@=? ") == 2 and a.odebrane.count(b"@=1,") == 1
    finally:
        d.terminate()


def rom_spoznione_potwierdzenie():
    a = s.Apollo()
    # Po obu oknach odpowiedzi i po wysłaniu ustawień, nie na granicy ich czasu.
    _odpowiedzi(a, b"@=? ", [(0.8, b"=20")], [])
    d, _ = polacz({"COM1": (a, "")})
    assert not d._shouldApplyPolishDigitFixes()
    s.czekaj(d._shouldApplyPolishDigitFixes, 2, "spóźnione potwierdzenie z bieżącego portu")
    _sprawdz_liczby(d, a, True)
    assert a.odebrane.count(b"@=? ") == 2 and a.odebrane.count(b"@=2,") == 1
    d.terminate()


def rom_brak_i_obcy_slot():
    for odpowiedz in (b"", b"=00", b"=10=20"):
        a = s.Apollo()
        _odpowiedzi(a, b"@=? ", [(0, odpowiedz)], [(0, odpowiedz)])
        d, _ = polacz({"COM1": (a, "")}, {"rom": "2"})
        assert a.rom == "2"
        _sprawdz_liczby(d, a, False)
        assert d._activeRom == ("1" if odpowiedz == b"=10=20" else None)
        d.terminate()


def rom_utrata_pierwszej_listy():
    for rom in ("auto", "2", "1"):
        a = s.Apollo()
        _odpowiedzi(a, b"@L\r", [])
        d, _ = polacz({"COM3": (a, "")}, {"rom": rom})
        _sprawdz_liczby(d, a, rom != "1")
        assert a.odebrane.count(b"@L\r") == 2 and a.odebrane.count(b"@=? ") == 1, a.odebrane
        assert a.odebrane.count(b"@=") == 2 and a.odebrane.count(b"@J ") == 1, a.odebrane
        assert a.rom == ("2" if rom == "auto" else rom)
        d.terminate()


def rom_awaria_listy_i_powrot():
    s.modul_sterownika._ROM_INFO_REQUEST_MIN_INTERVAL_SECONDS = 0.45
    a = s.Apollo()
    lista = s.LISTA_Z_URZADZENIA
    _odpowiedzi(a, b"@L\r", [(0, b"L10E0000X8002020103\r")], [(0, b"L70E000048")], [],
                [(0, lista[:2]), (0.08, lista[2:22]), (0.17, lista[22:])])
    d, _ = polacz({"COM3": (a, "")})
    _sprawdz_liczby(d, a, False)
    assert a.rom is None and b"@=?" not in a.odebrane and a.odebrane.count(b"@L\r") == 2
    s.czekaj(d._shouldApplyPolishDigitFixes, 3, "brak powrotu po utracie kolejnej listy")
    _sprawdz_liczby(d, a, True)
    assert a.odebrane.count(b"@L\r") == 4 and a.odebrane.count(b"@=? ") == 1
    assert a.odebrane.count(b"@=2,") == a.odebrane.count(b"@J ") == 1
    d.terminate()


def rom_lista_w_trakcie_mowy():
    a = s.Apollo(znaki_na_sekunde=20)
    _odpowiedzi(a, b"@L\r", [], [(0.4, s.LISTA_Z_URZADZENIA * 2)])
    d, _ = polacz({"COM1": (a, "")})
    d.speak(["Jeszcze trwa pierwsza wypowiedź", s.IndexCommand(41)])
    s.czekaj(lambda: bool(d._romInfoBySlot), 2, "brak spóźnionej listy")
    assert a.rom is None and d._isSpeaking
    kiedy, nr = s.indeks.zdarzenia.get(timeout=3)
    assert nr == 41 and kiedy >= a.wypowiedziane[-1][1]
    s.czekaj(d._shouldApplyPolishDigitFixes, 2, "nie zastosowano listy po wypowiedzi")
    assert a.odebrane.count(b"@=2,") == a.odebrane.count(b"@=? ") == 1
    d.terminate()


def rom_powrot_miedzy_fragmentami():
    # Czytaj wszystko nie zostawia 100 ms ciszy dla wątku zapisu. Sprawdzamy
    # rzeczywiste bajty kolejnych fraz, nie stan już po zakończeniu lektury.
    s.modul_sterownika._ROM_INFO_REQUEST_MIN_INTERVAL_SECONDS = 0.65
    for pytanie in (b"@=? ", b"@L\r"):
        a = s.Apollo(tryby=("software",), jezyki=_POLSKA_LISTA)
        _odpowiedzi(a, pytanie, [], [])
        d, _ = polacz({"COM3": (a, "")}, {"expandNumbers": True, "lastRtsMode": "software"})
        try:
            indeksy = s.czytaj_wszystko(d, ["123"] * 7, limit=8)
            teksty = [t for _, _, t in a.wypowiedziane]
            slowa = b"sto dwadzie\x9ecia trzy"
            assert len(teksty) == 7 and teksty[0] == b"123" and teksty[-1] == slowa, teksty
            pierwszy = teksty.index(slowa)
            assert teksty == [b"123"] * pierwszy + [slowa] * (7 - pierwszy)
            assert [i for _, i in indeksy] == list(range(1, 15))
            assert a.odebrane.count(pytanie) == 3
            assert a.odebrane.count(b"@=1,") == a.odebrane.count(b"@J ") == 1
        finally:
            d.terminate()


def rom_zmiana_portu_i_literowanie():
    a, b = s.Apollo(), s.Apollo(jezyki=_POLSKA_LISTA)
    b.odpowiedz_rom = False
    d, _ = polacz({"COM3": (a, ""), "COM4": (b, "")}, {"port": "COM3", "expandNumbers": True})
    znak = s.modul_sterownika.CharacterModeCommand()
    znak.state = True
    d.speak([znak, "123", s.IndexCommand(1)])
    s.koniec.zdarzenia.get(timeout=2)
    assert a.wypowiedziane[-1][2] == b"123" and s.indeks.zdarzenia.get_nowait()[1] == 1
    d._set_spellMode(True)
    d.speak(["123", s.IndexCommand(2)])
    s.koniec.zdarzenia.get(timeout=2)
    assert a.wypowiedziane[-1][2] == b"123" and s.indeks.zdarzenia.get_nowait()[1] == 2
    d._set_spellMode(False)
    d._set_port("COM4")
    s.czekaj(lambda: not d._needsSettingsSync, 3, "nie zmieniono portu")
    _sprawdz_liczby(d, b, False)
    assert b.rom == "1" and d._activeRom is None
    d.terminate()


def wariant_regionalny():
    a = s.Apollo(jezyki=b"L20E0" + b"00044002020505" + b"00001002020103\r")
    d, _ = polacz({"COM1": (a, "")}, jezyk="en_US")
    assert a.rom == "2" and d._activeRom == "2"
    d.terminate()


def wymiana_urzadzenia():
    a, b = s.Apollo(), s.Apollo(jezyki=b"L10E000044002020505\r")
    d, _ = polacz({"COM1": (a, "")}, {"expandNumbers": True})
    assert d._shouldApplyPolishDigitFixes()
    s.Port.odlaczone.add("COM1")
    s.czekaj(lambda: d._getSerial() is None, 2, "nie zauważono wymiany")
    s.Port.urzadzenia["COM1"] = b
    s.Port.odlaczone.clear()
    s.czytaj_wszystko(d, ["6"], limit=5)
    assert not d._shouldApplyPolishDigitFixes() and b.wypowiedziane[-1][2] == b"6"
    assert list(d._get_availableRoms()) == ["auto", "1"]
    d.terminate()


def spozniona_odpowiedz():
    a = s.Apollo(znaki_na_sekunde=12)
    d, _ = polacz({"COM1": (a, "")}, {"fluentReading": True})
    d.speak(["Stara fraza", s.IndexCommand(41)])
    s.czekaj(lambda: d._isSpeaking, 2, "brak pierwszej frazy")
    d.cancel()
    pierwotny = a.odbierz
    def opoznij(dane):
        if dane.strip() == b"@I?":
            a.odbierz = pierwotny
            return [(time.monotonic(), b"I00M")] + pierwotny(dane)
        return pierwotny(dane)
    a.odbierz = opoznij
    d.speak(["Nowa fraza", s.IndexCommand(42)])
    kiedy, nr = s.indeks.zdarzenia.get(timeout=3)
    assert nr == 42 and kiedy >= a.wypowiedziane[-1][1], (nr, kiedy, a.wypowiedziane)
    d.terminate()


def brak_postepu():
    a = s.Apollo()
    d, _ = polacz({"COM1": (a, "")})
    a._licznik = lambda: b"00T"
    d.speak(["Test", s.IndexCommand(66)])
    s.czekaj(lambda: d._isSpeaking, 2, "nie rozpoczęto")
    with d._indexLock:
        d._progressDeadline = time.monotonic() + 0.45
    s.koniec.zdarzenia.get(timeout=3)
    assert s.indeks.zdarzenia.empty(), "awaria nie może generować indeksów"
    d.terminate()


def krotki_zapis():
    a = s.Apollo()
    d, _ = polacz({"COM1": (a, "")})
    port = d._getSerial()
    zapis = port.write
    port.write = lambda b: zapis(b[:8]) if b"TEST" in b else zapis(b)
    d.speak(["TEST", s.IndexCommand(77)])
    s.koniec.zdarzenia.get(timeout=3)
    assert s.indeks.zdarzenia.empty()
    s.czytaj_wszystko(d, ["Po awarii"], limit=5)
    assert [t for _, _, t in a.wypowiedziane] == [b"Po awarii"]
    d.terminate()


def ustawienia_pierwszy_start_i_zmiana_profilu():
    a = s.Apollo()
    s.ustaw({"COM3": (a, "")})
    s.KONFIG["speech"].clear()
    d = s.uruchom()
    assert d._getSerial().port == "COM3" and not d.fluentReading
    s.ustawienia()["rom"] = "1"
    d.loadSettings(onlyChanged=True)
    s.czekaj(lambda: a.rom == "1" and not d._needsSettingsSync, 4, "nie zastosowano profilu")
    assert not d._shouldApplyPolishDigitFixes()
    d.terminate()


def pierwszy_start_bez_urzadzenia():
    s.ustaw({})
    s.KONFIG["speech"].clear()
    d = s.modul_sterownika.SynthDriver()
    try:
        d.initSettings()
    except RuntimeError:
        for watek in (d._writeThread, d._readThread, d._indexPollThread):
            watek.join(1)
            assert not watek.is_alive()
    else:
        raise AssertionError("brak urządzenia powinien pozwolić NVDA wrócić do innego syntezatora")


def zmiana_portu_w_trakcie_skanu():
    a, b = s.Apollo(), s.Apollo()
    s.ustaw({"COM3": (a, ""), "COM9": (b, "")}, {"port": "COM3"})
    d = s.modul_sterownika.SynthDriver()
    d._port = "COM3"
    czeka, zwolnij = threading.Event(), threading.Event()
    stary = s.modul_sterownika.find_apollo
    def opozniona_sonda(porty, **opcje):
        wynik = stary(porty, **opcje)
        if porty[0][0] == "COM3":
            czeka.set()
            assert zwolnij.wait(2)
        return wynik
    s.modul_sterownika.find_apollo = opozniona_sonda
    d._queueSettingsSync()
    assert czeka.wait(2)
    s.ustawienia()["port"] = "COM9"
    d._set_port("COM9")
    zwolnij.set()
    s.czekaj(lambda: d._getSerial() and not d._needsSettingsSync, 4, "brak nowego połączenia")
    assert d._getSerial().port == d.port == s.ustawienia()["lastDetectedPort"] == "COM9"
    assert s.ustawienia()["port"] == "COM9" and b"\x18" not in a.odebrane
    d.terminate()


def ponowienie_listy_w_bezczynnosci():
    a = s.Apollo(jezyki=None)
    d, _ = polacz({"COM1": (a, "")})
    assert not d._shouldApplyPolishDigitFixes()
    a.jezyki = s.LISTA_Z_URZADZENIA
    d._romInfoLastRequest = 0.0
    s.czekaj(lambda: a.rom == "2" and d._shouldApplyPolishDigitFixes(), 3, "nie odświeżono języka")
    assert a.odebrane.count(b"@L\r") == 2
    d.terminate()


def _powiedz(d, numer, *tekst):
    d.speak([*tekst, s.IndexCommand(numer)])
    s.czekaj(lambda: numer in [i for _, i in s.indeks.zdarzenia.queue], 5, "brak indeksu")


def odrzucony_powrot_do_polskiego():
    a = s.Apollo()
    d, _ = polacz({"COM1": (a, "")})
    try:
        _powiedz(d, 1, s.LangChangeCommand("en"), "Hello")
        a.odrzuc_slot = "2"
        _powiedz(d, 2, "Powrot")
        _powiedz(d, 3, "6")
        _powiedz(d, 4, "9")
        assert a.rom_tekstu == [
            ("1", b"Hello"), ("1", b"Powrot"), ("2", b"sze\x9e\x8d"), ("2", b"dziewi\x91\x8d"),
        ], a.rom_tekstu
    finally:
        d.terminate()


def jezyki_bez_kodowania():
    lista = b"L40E0" + b"".join(kod + b"002020103" for kod in (b"00048", b"00380", b"00020", b"00081")) + b"\r"
    a = s.Apollo(jezyki=lista)
    d, _ = polacz({"COM1": (a, "")})
    try:
        assert d._get_availableLanguages() == {"pl_PL"}
        for numer, (lang, tekst) in enumerate((("uk_UA", "Привіт"), ("ar_EG", "مرحبا"), ("ja_JP", "日本語")), 1):
            assert d._getRomForNvdaLanguage(lang) is None
            _powiedz(d, numer, "A", s.LangChangeCommand(lang), tekst, s.LangChangeCommand(None), "B")
        assert [(slot, data.split()) for slot, data in a.rom_tekstu] == [("1", [b"A", b"B"])] * 3, a.rom_tekstu
        assert [i for _, i in s.indeks.zdarzenia.queue] == [1, 2, 3]
    finally:
        d.terminate()


def wariant_polskiego_romu():
    for kod in (b"00048", b"02048"):
        a = s.Apollo(jezyki=s.LISTA_Z_URZADZENIA.replace(b"00048", kod))
        d, _ = polacz({"COM1": (a, "")}, {"expandNumbers": True})
        try:
            _powiedz(d, 1, "12000")
            d._set_expandNumbers(False)
            _powiedz(d, 2, "6")
            _powiedz(d, 3, "9")
            assert a.rom_tekstu == [
                ("2", s.modul_sterownika.encode_text("dwanaście tysięcy")),
                ("2", b"sze\x9e\x8d"), ("2", b"dziewi\x91\x8d"),
            ], a.rom_tekstu
        finally:
            d.terminate()


def kolejnosc_jezykow():
    a = s.Apollo()
    d, _ = polacz({"COM1": (a, "")})
    lang, index = s.LangChangeCommand, s.IndexCommand
    try:
        assert d._get_language() == "pl_PL"
        assert d._get_availableLanguages() == {"pl_PL", "en_GB", "de_DE"}
        d.speak([index(1), "Po polsku ", lang("en_US"), "then in English ", lang("de_AT"),
                 "Käse ", lang(None), "i znów.", index(2)])
        s.czekaj(lambda: not d._writeQueue.qsize() and len(a.rom_tekstu) >= 4, 5, "brak tekstu")
        assert a.rom_tekstu == [
            ("2", b"Po polsku"), ("1", b"then in English"), ("3", b"K\x84se"),
            ("2", s.modul_sterownika.encode_text("i znów.")),
        ], a.rom_tekstu
        s.czekaj(lambda: 2 in [i for _, i in s.indeks.zdarzenia.queue], 5, "utracono indeks")
        assert [i for _, i in s.indeks.zdarzenia.queue] == [1, 2]
        d.speak([lang("en"), "A long sentence " * 7, index(3)])
        s.czekaj(lambda: a.rom == "1", 3, "brak zmiany na angielski")
        d.cancel()
        d.speak(["Koniec.", index(4)])
        s.czekaj(lambda: a.rom_tekstu[-1] == ("2", b"Koniec."), 4, "brak powrotu do polskiego")
        s.czekaj(lambda: 4 in [i for _, i in s.indeks.zdarzenia.queue], 5, "utracono indeks po przerwaniu")
    finally:
        d.terminate()


def nieznana_lub_rozna_wersja_silnika():
    rom_lists = (
        b"L2050" + b"0004800044\r",  # Two five-byte records with no engine information.
        b"L20E0" + b"00048002020103" + b"00044002010505\r",
    )
    for roms in rom_lists:
        a = s.Apollo(jezyki=roms)
        d, _ = polacz({"COM1": (a, "")}, {"rom": "1"})
        try:
            assert d._get_availableLanguages() == {"pl_PL"}
            a.odebrane.clear()
            d.speak([s.LangChangeCommand("en"), "Hello.", s.IndexCommand(1)])
            s.czekaj(lambda: a.rom_tekstu, 3, "brak tekstu")
            assert a.rom_tekstu == [("1", b"Hello.")] and b"@=2," not in a.odebrane
        finally:
            d.terminate()


TESTY = [n for n, f in list(globals().items()) if callable(f) and getattr(f, "__module__", "") == __name__
         and not n.startswith("_") and n != "polacz"]


def _jeden(nazwa):
    start = time.monotonic()
    try:
        p = subprocess.run([sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()), nazwa],
                           capture_output=True, text=True, encoding="utf-8", timeout=60, cwd=Path(__file__).parent,
                           env={**os.environ, "APOLLO_PRAWDZIWY": "0", "PYTHONOPTIMIZE": "0"})
        kod, wyjscie = p.returncode, p.stdout.strip() if p.returncode == 0 else (p.stdout + p.stderr)[-1800:]
    except subprocess.TimeoutExpired:
        kod, wyjscie = 1, "przekroczono 60 s"
    return kod, wyjscie, time.monotonic() - start


def _uruchom():
    with ThreadPoolExecutor(max(2, min(6, (os.cpu_count() or 4) // 2))) as pula:
        return dict(zip(TESTY, pula.map(_jeden, TESTY)))


class ProbySymulatora(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Atrapy podmieniają moduły NVDA. Nie wolno ich importować w procesie odkrywania testów.
        cls.wyniki = _uruchom()


def _test(nazwa):
    def sprawdz(self):
        kod, wyjscie, _ = self.wyniki[nazwa]
        self.assertEqual(kod, 0, wyjscie)
    return sprawdz


for _nazwa in TESTY:
    setattr(ProbySymulatora, "test_" + _nazwa, _test(_nazwa))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        if not __debug__ or sys.argv[1] not in TESTY:
            raise SystemExit("Wymagany znany test i aktywne asercje")
        import symulator as s
        globals()[sys.argv[1]]()
    else:
        wyniki = _uruchom()
        for nazwa, (kod, wyjscie, czas) in wyniki.items():
            print(f"{'OK  ' if kod == 0 else 'BŁĄD'} {nazwa} ({czas:.1f} s) {wyjscie}")
        zle = sum(kod != 0 for kod, _, _ in wyniki.values())
        print(f"Razem {len(wyniki)}, błędów {zle}")
        raise SystemExit(bool(zle))
