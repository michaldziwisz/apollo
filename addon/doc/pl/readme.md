# Apollo 2 dla NVDA

Wersja 0.1.109 obsługuje syntezatory Dolphin Apollo 2, PC 2 Card i Juno podłączone do portu szeregowego. Powstała na podstawie wersji 0.1.106 i zmian Kamila Żaka z wersji 0.1.106.8. Kamil opracował między innymi obsługę przejściówek USB, test połączenia, odczyt listy języków, polskie tłumaczenie i symulator.

Poprawiono odmianę liczebników, np. «dwanaście tysięcy», oraz nazwy dużych liczb. Liczby dłuższe niż 60 cyfr są odczytywane cyfra po cyfrze. Zera na początku liczby są odczytywane osobno i nie wliczają się do limitu 60 cyfr. Autorem poprawki jest Kamil Żak.

Jeśli Apollo nie potwierdzi od razu, która kość językowa jest aktywna, sterownik zapyta ponownie. Po potwierdzeniu polskiej kości poprawna wymowa cyfr i włączone w ustawieniach odczytywanie liczb słowami wrócą bez restartu NVDA.

## Pierwsze połączenie

1. Zostaw włączony działający syntezator mowy. Podłącz i włącz Apollo.
2. Naciśnij NVDA+Shift+P. Jeśli masz też inne urządzenia szeregowe, wybierz port Apollo. W trybie „Automatycznie (wykryj)” dodatek sprawdza dostępne porty. Przy ręcznym wyborze sprawdza tylko wskazany port.
3. Naciśnij „Sprawdź połączenie”. Wynik usłyszysz po zakończeniu testu. Przycisk nie przełącza mowy. Zatwierdź ustawienia przyciskiem OK.
4. Naciśnij NVDA+Shift+A. Po udanym teście NVDA spróbuje przełączyć mowę na Apollo.

Dodatek korzysta z szybkości 9600 bodów. Sam dobiera sposób sterowania linią RTS, także dla przejściówek Prolific. Zapamiętuje ostatni działający port i tryb RTS. Jeśli Windows nada przejściówce inny numer, w trybie automatycznym dodatek poszuka jej również na innym porcie. Przy ręcznym wyborze trzeba zmienić numer w ustawieniach.

## Ustawienia mowy

- **Kość językowa (ROM).** Opcja „Automatycznie (język NVDA)” wybiera najpierw regionalną odmianę języka NVDA, a następnie inny wariant tego języka. Jeśli urządzenie nie poda listy lub nie ma odpowiedniego języka, dodatek nie zmieni kości. Możesz też wybrać ją ręcznie. Aby wrócić do automatycznego wyboru, wybierz tę opcję na liście.
- **Zmiana języka w tekście.** Po włączeniu automatycznej zmiany języka w NVDA dodatek używa kości pasującej do języka fragmentu, jeżeli Apollo ma taką kość i obie kości zgłaszają tę samą wersję silnika. Dodatek automatycznie wybiera i zgłasza do NVDA tylko języki z obsługiwanym kodowaniem. Pozostałe kości można wybrać ręcznie. Gdy brakuje odpowiedniej kości, fragment czyta kość podstawowa, która może pominąć nieobsługiwane znaki.
- **Liczby.** Dopiero gdy urządzenie potwierdzi wybór polskiej kości, dodatek poprawia wymowę pojedynczych cyfr 6 i 9 oraz może zamieniać liczby na polskie słowa. Ułamki ½ i 5½ trafiają do syntezatora jako 1/2 i 5 1/2. Sposób ich odczytania zależy od kości i ustawień interpunkcji.
- **Płynne czytanie ciągłe (eksperymentalne).** Domyślnie wyłączone. Po włączeniu sterownik częściej pyta urządzenie o postęp mowy. Nie zgłasza z wyprzedzeniem końca akapitu. W profilu z poprzednią wersją sprawdź stan tego pola, bo ustawienie mogło się zachować.
- **Hypermode.** Syntezator może pomijać niektóre słowa. Działanie zależy od kości językowej.
- **Pauza po zdaniu.** Wartość 0 oznacza najkrótszą przerwę.

## Jeśli nie słychać mowy

Naciśnij NVDA+Ctrl+S i wybierz działający syntezator programowy. Sprawdź przewód, zasilanie i wybrany port. Jeśli port jest zajęty, zamknij program, który z niego korzysta. Nie wyłączaj obsługi brajla, jeśli korzystasz z monitora brajlowskiego.

Po ponownym podłączeniu Apollo wydaj nowe polecenie odczytu. Dodatek nie powtarza automatycznie urwanej wypowiedzi. Jeśli trzeba, sprawdź połączenie przez NVDA+Shift+P i ponownie użyj NVDA+Shift+A.
