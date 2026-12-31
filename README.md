# Liczniki dostawców (Orlen/Energa)

Odczyty liczników i rachunki dostawców energii w Home Assistant.

Wersja 1.0.7. Jedna integracja, jeden kreator, każdego dostawcę można pominąć:

- **Orlen – Gaz** (eBOK myORLEN): odczyty gazomierza i rachunki za gaz;
- **Energa24** (ENERGA-OBRÓT): rachunki za prąd;
- **Mój Licznik** (ENERGA-OPERATOR): zużycie prądu godzina po godzinie, pobór i oddanie do sieci.

English description: [README.en.md](README.en.md).

## Co daje

- **Wszystkie odczyty gazomierza** z eBOK (cała historia, strona po stronie) i **wszystkie rachunki**.
- **Panel Energia z poprawnymi datami**: gaz z każdego okresu między odczytami rozłożony równo na godziny tego okresu (statystyki `smartservice_liczniki:gaz_…`), koszt z rachunków rozliczeniowych na ich okres (`smartservice_liczniki:gaz_koszt_…`). Każde pełne pobranie zapisuje historię od nowa, więc korekty dostawcy trafiają na swoje miejsce.
- **Małe encje**: stan licznika, data odczytu, do zapłaty, termin płatności, ostatni rachunek, współczynnik konwersji kWh/m³.
- **Kalendarz rachunków**: termin płatności każdego rachunku z kwotą i stanem („do zapłaty” / „opłacona”).
- **Akcja `smartservice_liczniki.historia`**: zwraca wszystkie odczyty i rachunki (do kart i automatyzacji).
- **Akcja `smartservice_liczniki.wyslij_odczyt`**: wysyła odczyt gazomierza; odczyt niższy od ostatniego albo wyższy o ponad 500 m³ wymaga zaznaczenia „Potwierdzam”; odmowy Orlen mają własne komunikaty.
- **Diagnostyka bez danych osobowych**: liczby odczytów i rachunków, zakresy dat i pomiar sesji (jak długo żyje token).

## Energa24 i Mój Licznik

- **Energa24**: kwota do zapłaty, ostatni rachunek (kwota, data wystawienia, stan „do zapłaty” / „opłacona”) i kalendarz rachunków za prąd dla każdego konta rozliczeniowego.
- **Mój Licznik**: stan licznika (pobór, a przy instalacji oddającej prąd także oddanie), pobór i oddanie z wczoraj, dni z ostatnich dwóch miesięcy w atrybucie `dni` oraz statystyki godzinowe dla panelu Energia (`smartservice_liczniki:prad_pobor_…`, `smartservice_liczniki:prad_oddanie_…`). Dane przychodzą za zakończone doby; ostatnie dni są czytane ponownie, bo Energa je poprawia. Pierwsze pobranie bierze ostatni tydzień, każde kolejne dokłada starsze dni małymi paczkami (do ok. 13 miesięcy wstecz), najwyżej jedno zapytanie na sekundę.
- **Logowanie Energa24**: po zalogowaniu do Orlen kreator sam sprawdza, czy konto Energa24 jest połączone z tym samym ORLEN ID. Jeśli tak, nie pyta drugi raz. Jeśli nie, mówi dlaczego i prosi o osobne logowanie (kontem Energa24 albo ORLEN ID). Strony łączenia kont integracja nigdy nie wypełnia.
- **Logowanie Mój Licznik**: zawsze osobne. Hasło idzie tylko w treści zapytania, nigdy w adresie. Gdy aplikacja Mój Licznik nie przyjmie logowania, integracja używa formularza portalu. Nie masz konta? Wybór „Nie mam konta Mój Licznik – jak je założyć?” pokazuje krótką instrukcję założenia konta, a potem logowanie albo pominięcie kroku.
- **Sesje**: podtrzymanie co 5 minut jak przy gazie (Energa24: odnowienie tokenu; Mój Licznik: sprawdzenie sesji, bez danych). Konto Energa24 z własnym hasłem i Mój Licznik nie mają kodu SMS, więc zakończoną sesję integracja otwiera ponownie zapisanym hasłem, najwyżej raz na godzinę. Energa24 przez ORLEN ID wraca przez sesję ORLEN ID, bez hasła i bez SMS-a. Gdy to się nie uda, od razu pojawia się naprawa „Zaloguj się ponownie” z powodem (np. „Mój Licznik nie przyjął zapisanego hasła”). Gdy to logowanie nie dostanie odpowiedzi, integracja próbuje znowu po godzinie, bez naprawy. Przerwa serwisowa, brak licznika i zmiana stron są widoczne w **Naprawach** z nazwą przyczyny.

## Logowanie do Orlen

Kreator prowadzi krok po kroku: Orlen – Gaz (konto ORLEN ID: e-mail, hasło i kod SMS, jeśli Orlen go wyśle; albo login i hasło eBOK, bez kodu) → Energa24 → Mój Licznik.

- Hasło zostaje tylko w Twoim Home Assistant.
- Integracja ma stały identyfikator urządzenia, więc Orlen pamięta je i nie prosi o SMS przy każdym logowaniu.
- Nowe logowanie przez ORLEN ID wymaga kodu SMS. Integracja nigdy nie loguje się do Orlen sama, także loginem eBOK. Sesję podtrzymuje jedno lekkie zapytanie co 5 minut (bez pobierania danych, 12 małych zapytań na godzinę). Po 3 kolejnych błędach przerwa rośnie do 30 minut, ale następna próba zawsze przychodzi przed wygaśnięciem tokenu.
- Restart Home Assistant i aktualizacja nie zrywają sesji: token, ciasteczka i dane są zapisywane przy zatrzymaniu, a po starcie sesja jest odnawiana od razu.
- Gdy dostawca nie odpowiada, ostatnie wartości zostają (także po restarcie), a atrybut `pobrano` mówi, kiedy zostały pobrane. „Niedostępne” oznacza, że trzeba zalogować się ponownie.
- Pełne pobranie odczytów i rachunków raz na dobę, o stałej dla domu minucie między 1:00 a 5:00, oraz zaraz po kreatorze i po ponownym zalogowaniu. Nieudane pobranie jest ponawiane po godzinie, najwyżej 3 razy tej doby.
- Gdy sesja jednak wygaśnie (np. długa przerwa internetu), od razu pojawia się naprawa „Zaloguj się ponownie” (w Smart Service HA → Integracje i w **Ustawienia → Naprawy**): logujesz się w niej ponownie (hasło, a przy ORLEN ID potem kod SMS). Do tego czasu integracja sama się nie loguje, także po restarcie, a captchy nigdy nie obchodzi (eBOK blokuje konto po kilku nieudanych logowaniach).
- Blokada po zbyt wielu próbach (5 minut) jest widoczna w **Naprawach** i znika sama.
- Gdy Orlen zmieni stronę logowania, integracja zgłosi to w **Naprawach** zamiast cicho przestać działać.

## Instalacja

1. Smart Service HA → **Integracje Smart Service** → „Liczniki dostawców” → **Zainstaluj**.
2. Przejdź kreator: Orlen – Gaz, Energa24, Mój Licznik (każdy krok można pominąć).
3. **Panel Energia → Gaz → Dodaj źródło gazu**: wybierz statystykę „Gaz Orlen …”. Jeśli wcześniej był tam inny sensor gazu, usuń go z panelu, żeby gaz nie liczył się dwa razy.
4. **Panel Energia → Sieć elektryczna**: pobór z sieci „Prąd … – pobór z sieci”, oddanie do sieci „Prąd … – oddanie do sieci”. Inne źródło tych samych danych usuń z panelu.

Wymaga Home Assistant 2026.7 lub nowszego.

## Lista zmian

Zobacz [CHANGELOG.md](CHANGELOG.md).

## Licencja

MIT – zobacz [LICENSE](LICENSE).
