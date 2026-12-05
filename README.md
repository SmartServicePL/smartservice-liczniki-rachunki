# Liczniki dostawców (Smart Service)

Meter readings and bills of energy suppliers in Home Assistant.

Version 0.1.0: **gas – Orlen (eBOK myORLEN)**. The Energa module (Mój Licznik and ENERGA24 bills) is in preparation.

Polish description: [README_PL.md](README_PL.md).

## Features

- **All gas meter readings** from eBOK (the whole history, page after page) and **all bills**.
- **Energy dashboard with correct dates**: the gas of each period between two readings is spread evenly over the hours of that period (statistics `smartservice_liczniki:gaz_…`); the cost of settlement bills over their periods (`smartservice_liczniki:gaz_koszt_…`). Every full download writes the history again, so corrections of the supplier land in place.
- **Small entities**: meter reading, reading date, amount to pay, payment deadline, last bill, kWh/m³ conversion factor.
- **Bills calendar**: the payment deadline of every bill with its amount and state.
- **Action `smartservice_liczniki.historia`**: returns all readings and bills.
- **Action `smartservice_liczniki.wyslij_odczyt`**: sends a gas meter reading; a reading lower than the last one or more than 500 m³ above it needs the confirmation flag; refusals of Orlen have their own messages.
- **Diagnostics without personal data**: counts, date ranges and the session measurement.

## Login

The wizard: supplier → e-mail and password of the ORLEN ID account → the SMS code when Orlen sends one. The password stays only in your Home Assistant. A fixed device id lets Orlen remember the device. One light call every 45 minutes keeps the session; the full download runs every 6 hours. When Orlen asks for a new SMS code, refuses the saved password or shows a captcha, a repair appears in **Settings → Repairs**: you log in again right there (password, then the SMS code); until then the integration does not log in by itself, also after a restart, and a captcha is never bypassed. A lockout after too many attempts (5 minutes) is shown in **Repairs** and goes away by itself. A changed login page is reported in **Repairs** too.

## Installation

1. HACS → Custom repositories → the address of this repository, category "Integration".
2. Install "Liczniki dostawców (Smart Service)" and restart Home Assistant.
3. **Settings → Devices & services → Add integration → Liczniki dostawców (Smart Service)**.
4. **Energy dashboard → Gas → Add gas source**: choose the "Gaz Orlen …" statistic and remove any other gas sensor there, so the gas is not counted twice.

Requires Home Assistant 2026.7 or newer.

## License

MIT – see [LICENSE](LICENSE).
