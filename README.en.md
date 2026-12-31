# Liczniki dostawców (Orlen/Energa)

Meter readings and bills of energy suppliers in Home Assistant.

Version 1.0.7. One integration, one wizard, every supplier can be skipped:

- **Orlen – Gas** (eBOK myORLEN): gas meter readings and gas bills;
- **Energa24** (ENERGA-OBRÓT): electricity bills;
- **Mój Licznik** (ENERGA-OPERATOR): electricity hour by hour, taken from and given to the grid.

Polish description: [README.md](README.md).

## Features

- **All gas meter readings** from eBOK (the whole history, page after page) and **all bills**.
- **Energy dashboard with correct dates**: the gas of each period between two readings is spread evenly over the hours of that period (statistics `smartservice_liczniki:gaz_…`); the cost of settlement bills over their periods (`smartservice_liczniki:gaz_koszt_…`). Every full download writes the history again, so corrections of the supplier land in place.
- **Small entities**: meter reading, reading date, amount to pay, payment deadline, last bill, kWh/m³ conversion factor.
- **Bills calendar**: the payment deadline of every bill with its amount and state.
- **Action `smartservice_liczniki.historia`**: returns all readings and bills.
- **Action `smartservice_liczniki.wyslij_odczyt`**: sends a gas meter reading; a reading lower than the last one or more than 500 m³ above it needs the confirmation flag; refusals of Orlen have their own messages.
- **Diagnostics without personal data**: counts, date ranges and the session measurement.

## Energa24 and Mój Licznik

- **Energa24**: the amount to pay, the last bill (amount, issue date, state) and a calendar of electricity bills for every billing account.
- **Mój Licznik**: the meter reading (from the grid, and to the grid for a home that gives energy back), yesterday's energy both ways, the days of the last two months in the `dni` attribute, and hourly statistics for the Energy dashboard (`smartservice_liczniki:prad_pobor_…`, `smartservice_liczniki:prad_oddanie_…`). Data come for finished days; the last days are read again because Energa corrects them. The first download takes the last week, every next one adds older days in small packs (back to about 13 months), at most one call a second.
- **Energa24 login**: after the Orlen login the wizard checks by itself whether the Energa24 account is linked with the same ORLEN ID. Linked: no second login. Not linked: it says why and asks for a separate login (Energa24 account or ORLEN ID). The page of linking accounts is never filled in.
- **Mój Licznik login**: always its own. The password goes only in the body of a request, never in an address. When the Mój Licznik application does not take the login, the portal's form is used. No account yet? The choice "No Mój Licznik account – how to create one?" shows a short guide to creating the account, then the login or skipping the step.
- **Sessions**: kept every 5 minutes as for the gas (Energa24: a token refresh; Mój Licznik: a session check, no data). An Energa24 account with its own password and Mój Licznik have no SMS code, so a session that ended is opened again with the saved password, at most once an hour. Energa24 with ORLEN ID comes back through the ORLEN ID session, without a password or SMS. When that fails, a repair "Log in again" appears at once with the reason. When that login gets no answer, the integration tries again after an hour, without a repair. A service break, a missing meter and changed pages are shown in **Repairs** by name.

## Login to Orlen

The wizard: Orlen – Gas (the ORLEN ID account: e-mail, password and the SMS code when Orlen sends one; or the eBOK login and password, without a code) → Energa24 → Mój Licznik. The password stays only in your Home Assistant. A fixed device id lets Orlen remember the device. A new login through ORLEN ID needs an SMS code. The integration never logs in to Orlen by itself, also with the eBOK login: one light call every 5 minutes keeps the session (no data, 12 small calls an hour); after 3 failed calls in a row the pause grows to 30 minutes, but the next try always comes before the token expires. A restart or an update keeps the session: the token, the cookies and the data are saved when Home Assistant stops and the session is renewed right after the start. When a supplier does not answer, the last values stay (also after a restart) and the attribute `pobrano` says when they were downloaded; "unavailable" means that you have to log in again. The full download runs once a day, at a minute between 1:00 and 5:00 fixed for each home, and right after the wizard and a new login; a failed download is tried again after an hour, at most 3 times that day. When the session ends anyway (a long internet break), a repair "Log in again" appears at once (in Smart Service HA → Integracje and in **Settings → Repairs**): you log in again right there (password, then the SMS code with ORLEN ID); until then the integration does not log in by itself, also after a restart, and a captcha is never bypassed. A lockout after too many attempts (5 minutes) is shown in **Repairs** and goes away by itself. A changed login page is reported in **Repairs** too.

## Installation

1. Smart Service HA → **Integracje Smart Service** → "Liczniki dostawców" → **Install**.
2. Go through the wizard: Orlen – Gas, Energa24, Mój Licznik (every step can be skipped).
3. **Energy dashboard → Gas → Add gas source**: choose the "Gaz Orlen …" statistic and remove any other gas sensor there, so the gas is not counted twice.
4. **Energy dashboard → Electricity grid**: grid consumption "Prąd … – pobór z sieci", return to grid "Prąd … – oddanie do sieci". Remove any other source of the same data.

Requires Home Assistant 2026.7 or newer.

## Changes

See [CHANGELOG.md](CHANGELOG.md) (in Polish).

## License

MIT – see [LICENSE](LICENSE).
