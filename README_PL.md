# Liczniki dostawców (Smart Service)

Odczyty liczników i rachunki dostawców energii w Home Assistant.

Wersja 0.1.0: **gaz – Orlen (eBOK myORLEN)**. Moduł Energa (Mój Licznik i rachunki ENERGA24) jest w przygotowaniu.

## Co daje

- **Wszystkie odczyty gazomierza** z eBOK (cała historia, strona po stronie) i **wszystkie rachunki**.
- **Panel Energia z poprawnymi datami**: gaz z każdego okresu między odczytami rozłożony równo na godziny tego okresu (statystyki `smartservice_liczniki:gaz_…`), koszt z rachunków rozliczeniowych na ich okres (`smartservice_liczniki:gaz_koszt_…`). Każde pełne pobranie zapisuje historię od nowa, więc korekty dostawcy trafiają na swoje miejsce.
- **Małe encje**: stan licznika, data odczytu, do zapłaty, termin płatności, ostatni rachunek, współczynnik konwersji kWh/m³.
- **Kalendarz rachunków**: termin płatności każdego rachunku z kwotą i stanem („do zapłaty” / „opłacona”).
- **Akcja `smartservice_liczniki.historia`**: zwraca wszystkie odczyty i rachunki (do kart i automatyzacji).
- **Akcja `smartservice_liczniki.wyslij_odczyt`**: wysyła odczyt gazomierza; odczyt niższy od ostatniego albo wyższy o ponad 500 m³ wymaga zaznaczenia „Potwierdzam”; odmowy Orlen mają własne komunikaty.
- **Diagnostyka bez danych osobowych**: liczby odczytów i rachunków, zakresy dat i pomiar sesji (jak długo żyje token).

## Logowanie

Kreator prowadzi krok po kroku: dostawca → e-mail i hasło konta ORLEN ID → kod SMS, jeśli Orlen go wyśle.

- Hasło zostaje tylko w Twoim Home Assistant.
- Integracja ma stały identyfikator urządzenia, więc Orlen pamięta je i nie prosi o SMS przy każdym logowaniu.
- Sesja jest utrzymywana jednym lekkim zapytaniem co 45 minut; pełne pobranie odczytów i rachunków co 6 godzin.
- Gdy Orlen poprosi o nowy kod SMS, nie przyjmie zapisanego hasła albo pokaże captchę, w **Ustawienia → Naprawy** pojawi się naprawa: logujesz się w niej ponownie (hasło, potem kod SMS). Do tego czasu integracja sama się nie loguje, także po restarcie, a captchy nigdy nie obchodzi (eBOK blokuje konto po kilku nieudanych logowaniach).
- Blokada po zbyt wielu próbach (5 minut) jest widoczna w **Naprawach** i znika sama.
- Gdy Orlen zmieni stronę logowania, integracja zgłosi to w **Naprawach** zamiast cicho przestać działać.

## Instalacja

1. HACS → Repozytoria niestandardowe → adres tego repozytorium, kategoria „Integracja”.
2. Zainstaluj „Liczniki dostawców (Smart Service)” i uruchom ponownie Home Assistant.
3. **Ustawienia → Urządzenia i usługi → Dodaj integrację → Liczniki dostawców (Smart Service)**.
4. **Panel Energia → Gaz → Dodaj źródło gazu**: wybierz statystykę „Gaz Orlen …”. Jeśli wcześniej był tam inny sensor gazu, usuń go z panelu, żeby gaz nie liczył się dwa razy.

Wymaga Home Assistant 2026.7 lub nowszego.

## Licencja

MIT – zobacz [LICENSE](LICENSE).
