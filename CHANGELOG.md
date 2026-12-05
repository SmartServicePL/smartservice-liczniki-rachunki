# Lista zmian

## 0.1.0

- Gaz – Orlen (eBOK myORLEN): logowanie kontem ORLEN ID z kodem SMS, wszystkie odczyty i rachunki, statystyki zużycia i kosztu dla panelu Energia, encje stanu, kalendarz rachunków, akcje „historia” i „wyślij odczyt”, diagnostyka bez danych osobowych.
- Naprawy z ponownym logowaniem w środku (hasło, kod SMS): po captchy i po odrzuconym haśle; do tego czasu integracja sama się nie loguje, także po restarcie. Blokada 5 minut widoczna w Naprawach, znika sama.
- Sesja Orlen nie wygasa: jedno lekkie zapytanie co 5 minut, bez logowania w tle (nowe logowanie zawsze wymaga kodu SMS). Restart i aktualizacja nie zrywają sesji. Gdy sesja jednak wygaśnie, od razu naprawa „Zaloguj się ponownie”.
- Pełne pobranie odczytów i rachunków raz na dobę w nocy, zaraz po kreatorze i po ponownym zalogowaniu.
