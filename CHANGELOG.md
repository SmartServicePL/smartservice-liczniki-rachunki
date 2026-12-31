# Lista zmian

## 1.0.7

- Orlen: miesięczne rachunki za gaz (rodzaj „PPG” w eBOK) są teraz rozpoznawane. Pojawia się ostatni rachunek, przelicznik kWh/m³ i koszt gazu w panelu Energia, także za minione miesiące, od razu po aktualizacji i bez nowego logowania.
- Diagnostyka podaje liczbę faktur według rodzaju, a nieznany rodzaj trafia raz do logu Home Assistant (sam kod, bez numerów i kwot).
- Mój Licznik: serwer Energa-Operator zrywa część połączeń bez odpowiedzi. Integracja próbuje wtedy jeszcze raz: pytanie do 3 razy, logowanie do 2 razy, z przerwami od 1 do 4 sekund. Odrzuconego hasła ani obrazka do przepisania (captcha) nie ponawia nigdy.
- Orlen, Energa24 i Mój Licznik: ostatnie wartości zostają, gdy dostawca nie odpowie, także po restarcie Home Assistant. Wcześniej jedno zerwane połączenie zmieniało wszystkie encje konta na „niedostępne”. Kolejne próby idą w tle z rosnącą przerwą. „Niedostępne” pojawia się dopiero, gdy trzeba zalogować się ponownie.
- Nowy atrybut `pobrano` przy sensorach: kiedy dane zostały pobrane od dostawcy.
- Energa24 i Mój Licznik: gdy logowanie zapisanym hasłem nie dostanie odpowiedzi, integracja próbuje znowu po godzinie. Wcześniej prosiła o ponowne logowanie, choć nikt hasła nie odrzucił.
- Zerwane połączenie zaraz po ponownym zalogowaniu nie kasuje już zapisanych danych.
- Kreator: po nieudanym logowaniu do Energa24 albo Mój Licznik okno wraca do wyboru z podanym powodem. Można spróbować ponownie albo pominąć ten krok, a konta dodane wcześniej zostają.

(EN) Orlen: the monthly gas bills (the kind "PPG" in eBOK) are now recognised: the last bill, the kWh/m³ factor and the gas cost in the Energy dashboard, also for past months, right after the update and without a new login; the diagnostics give the number of invoices by kind, and an unknown kind is named once in the Home Assistant log (its code only, without numbers or amounts). Mój Licznik: the Energa-Operator server cuts some connections without an answer; the integration now tries again (a question up to 3 times, the login up to 2 times, 1 to 4 seconds apart), never after a refused password or a captcha. Orlen, Energa24 and Mój Licznik: the last values stay when the supplier does not answer, also after a restart of Home Assistant (before, one cut connection made every entity of the account unavailable); the next tries go on in the background with a growing pause, and "unavailable" is shown only when you have to log in again; the new attribute `pobrano` of the sensors says when the data were downloaded; when a login with the saved password to Energa24 or Mój Licznik gets no answer, the integration tries again after an hour instead of asking you to log in; a connection cut right after a new login no longer loses the kept data. Wizard: after a failed login to Energa24 or Mój Licznik the window goes back to the choice with the reason, so you can try again or skip the step, and the accounts added before stay.

## 1.0.6

- Logowanie Orlen: gdy konto ORLEN ID nie jest połączone z myORLEN albo nie jest aktywne, okno mówi to wprost i podaje, co zrobić. Wcześniej pokazywało „Brak połączenia z Orlen”.
- Logowanie przez ORLEN ID wygląda dla Orlen tak jak w przeglądarce, a ciasteczka sesji wracają dokładnie takie, jakie wysłał serwer. Wcześniej część mogła zginąć albo wrócić zmieniona.
- Druga droga logowania do gazu: login i hasło eBOK, bez kodu SMS. Wybór jest w pierwszym kroku kreatora.
- Gdy Orlen przyjmie logowanie, ale nie otworzy konta, okno mówi to wprost zamiast „Brak połączenia z Orlen”.
- Usunięty stary adres sesji eBOK, którego Orlen już nie ma. Zasłaniał prawdziwą odpowiedź.
- W logu Home Assistant przy nieudanym logowaniu: kolejne kroki (adres bez parametrów, status, same nazwy parametrów i ciasteczek), bez wartości, hasła i kodu.

(EN) Orlen login: when the ORLEN ID account is not linked with myORLEN or not active, the window says so and what to do, instead of "No connection to Orlen"; the login through ORLEN ID looks to Orlen as in a browser and the session cookies go back exactly as the server set them (some could be lost or changed before); a second way to log in for the gas: the eBOK login and password, without an SMS code; when Orlen accepts the login but does not open the account, the window says so; the old eBOK session address that no longer exists is gone (it hid the real answer); the Home Assistant log of a failed login gets the steps (address without its query, status, names of parameters and cookies only), without values, the password or the code.

## 1.0.5

- Logowanie Orlen: po kodzie SMS integracja pobiera sesję eBOK tak jak przeglądarka: ze strony głównej eBOK, z ciasteczkami w niezmienionej postaci. Gdy eBOK odmówi, pyta jeszcze raz starszą drogą.
- W logu Home Assistant przy nieudanym logowaniu: status, rodzaj i długość odpowiedzi eBOK, bez jej treści, hasła i kodu.

(EN) Orlen login: after the SMS code the integration gets the eBOK session the way a browser does: from the eBOK home page, with cookies sent unchanged; when eBOK refuses, it asks once more the older way. The Home Assistant log of a failed login gets the status, kind and length of the eBOK answer, without its content, the password or the code.

## 1.0.4

- Logowanie Orlen i Energa24 (ORLEN ID): gdy po wpisaniu kodu SMS połączenie z dostawcą się nie uda, okno wraca do kroku hasła z powodem. Wcześniej zostawało pole kodu, którego nie dało się już wysłać.
- Etap i rodzaj błędu logowania zapisywane w logu Home Assistant (bez hasła i kodu).

(EN) Orlen and Energa24 (ORLEN ID) login: when the connection fails after the SMS code, the window goes back to the password step with the reason instead of leaving a code field that could no longer be sent; the step and kind of a login failure are written to the Home Assistant log (without the password or the code).

## 1.0.3

- Nowa nazwa integracji: „Liczniki dostawców (Orlen/Energa)”.

(EN) New name of the integration: "Liczniki dostawców (Orlen/Energa)".

## 1.0.2

- Logo Smart Service w integracji (ikona w Home Assistant i w HACS).
- Testy: symulowane serwisy Orlen, Energa24 i Mój Licznik działają tylko na 127.0.0.1, bez połączeń na zewnątrz.
- Adres repozytorium: smartservice-liczniki-rachunki; opis po polsku i angielsku.

(EN) Smart Service logo in the integration (icon in Home Assistant and HACS); tests: the simulated Orlen, Energa24 and Mój Licznik services listen only on 127.0.0.1; repository address smartservice-liczniki-rachunki; description in Polish and English.

## 1.0.1

- Mój Licznik: wybór „Nie mam konta Mój Licznik – jak je założyć?” pokazuje krótką instrukcję założenia konta, a potem logowanie albo pominięcie kroku.

## 1.0.0

- Gaz – Orlen (eBOK myORLEN): logowanie kontem ORLEN ID z kodem SMS, wszystkie odczyty i rachunki, statystyki zużycia i kosztu dla panelu Energia, encje stanu, kalendarz rachunków, akcje „historia” i „wyślij odczyt”, diagnostyka bez danych osobowych.
- Naprawy z ponownym logowaniem w środku (hasło, kod SMS): po captchy i po odrzuconym haśle; do tego czasu integracja sama się nie loguje, także po restarcie. Blokada 5 minut widoczna w Naprawach, znika sama.
- Sesja Orlen nie wygasa: jedno lekkie zapytanie co 5 minut, bez logowania w tle (nowe logowanie zawsze wymaga kodu SMS). Restart i aktualizacja nie zrywają sesji. Gdy sesja jednak wygaśnie, od razu naprawa „Zaloguj się ponownie”.
- Pełne pobranie odczytów i rachunków raz na dobę w nocy, zaraz po kreatorze i po ponownym zalogowaniu.
- Energa24 (rachunki za prąd): kwota do zapłaty, ostatni rachunek i kalendarz rachunków. Kreator sam sprawdza, czy konto Energa24 jest połączone z ORLEN ID; jeśli tak, nie pyta drugi raz, jeśli nie, mówi dlaczego i prosi o osobne logowanie.
- Mój Licznik (prąd): stan licznika, pobór i oddanie z wczoraj, statystyki godzinowe dla panelu Energia; hasło tylko w treści zapytania, nigdy w adresie; formularz portalu, gdy aplikacja nie przyjmie logowania.
- Jeden kreator: Orlen – Gaz, Energa24, Mój Licznik; każdy krok można pominąć.
- Sesje Energa24 i Mój Licznik podtrzymywane co 5 minut; zakończona sesja wraca sama (zapisane hasło najwyżej raz na godzinę albo sesja ORLEN ID), inaczej od razu naprawa „Zaloguj się ponownie” z powodem.
