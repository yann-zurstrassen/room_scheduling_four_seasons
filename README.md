# hkplan — housekeeping room allocation

Allocates the day's rooms to room attendants in seconds and prints one sheet
per attendant, plus a summary page for the supervisor.

- **No guest data, by design.** Inputs are room numbers, status codes, the
  night of the stay and a numeric service level (VIP0–3). Any other column,
  and any status token it doesn't recognise, is **rejected**, so a PMS export
  with names in it fails loudly and nothing from it is processed.
- **Zero dependencies.** Pure Python ≥ 3.11 standard library. It runs on any
  back-office PC, fully offline.
- **Configurable per hotel** in one TOML file: rules, minutes per task,
  weights, status-code mapping and sheet language.

## Rules implemented

| Rule | How |
|---|---|
| **Equal workload in credits** | main goal. Credit table in `[credits]` (e.g. departure room 1, suite 2, stayover 0.5 / 1); per-room override via the inventory `credits` column; `shift_credits` = quota per full shift |
| Max 2 floors per attendant | hard (per-attendant override possible) |
| Mix of suites / normal rooms | secondary: spread evenly once credits are equal |
| Equal departures / stayovers | balanced |
| Equal linen changes | linen on every departure + every 3rd night of a stay (`N3`, `N6`…); `GREEN` opts out |
| VIP / higher standard | `VIP1..3` adds time and is balanced; VIP2+ only to attendants with skill `vip` |
| Overload | warns when an attendant's credits exceed their quota (understaffed day) |
| Time estimate | minutes per task printed on the sheet (not used for balancing by default) |
| Part-time staff | `capacity` 0.5 → half the share |
| Hardcoded rooms / shifts | pins file (below) + `assign_to` in the daily status; the rest is planned around them |
| Floor restrictions | `floors` column on staff (e.g. `1 2`) |
| Route order | RUSH / early arrival first, then floor → room number, DND / late check-out last |

"Fair share" = total × attendant capacity ÷ total capacity. When the totals
don't divide evenly, counts differ by at most about 1.

## Share it: one file, nothing to install

```bash
python3 -m hkplan standalone --config config/hotel_des_bergues.toml --out dist/planificateur.html
```

This builds `dist/planificateur.html` (~95 KB). Send that single file by
email, USB or Teams.

- **To use it:** double-click the file. It opens in Edge, Chrome, Safari or
  Firefox and works offline, on Windows, Mac or a tablet.
- **What's inside:** the full UI, the planner (a JavaScript port of the Python
  engine, `hkplan/engine.js`) and this hotel's config, room list, team and
  fixed assignments.
- **Where data lives:** nothing is sent anywhere. The day's statuses and any
  team or fixed-assignment edits are saved in that browser on that computer.
- **Updating:** after changing the config, room list or credit table, rebuild
  and resend the file. Team edits already made in the browser are kept.
- **Keeping the engines in sync:** `tests/test_engine_parity.py` runs the JS
  engine under Node and checks it matches Python on every task, then checks
  its plans follow the rules. Run it after any change to the rules.

## The supervisor UI (start here)

```bash
python3 -m hkplan ui --config config/hotel_des_bergues.toml
```

This opens `http://localhost:8765` in the browser. Everything runs on this PC.

1. **Team.** Tick who is present today, and set each person's shift (full, ¾ or
   half), VIP training and allowed floors. Fixed assignments (pins) are edited
   here too. Both are saved to `config/staff_roster.csv` and `config/pins.csv`.
2. **Rooms.** A board of every room, floor by floor.
   - Pick a status ("Départ", "Recouche"…) and tap rooms to set it. Tap a floor
     number to set the whole floor.
   - "Détails" opens a room to set the night of stay, VIP level, notes and a
     manual assignment.
   - "Reprendre la veille" starts from yesterday: stayovers +1 night, arrivals
     become stayovers, departures become vacant.
   - "Importer CSV" loads a PMS export.
   - **"🎲 Exemple de test"** fills every room with a realistic random day
     (about 85 % occupancy, departures, arrivals, VIP levels, DND, green, early
     arrivals). It's for trying the tool. A striped banner marks it as test
     data, and the printed sheets say "TEST". Click again for a new scenario,
     or "Tout effacer" to clear it.
3. **Plan.**
   - "Générer" builds the plan: one card per attendant with their credits
     against their fair share, plus any warnings.
   - Tap a room to move it to someone else. Every other room stays where it is.
   - "Imprimer" prints the sheets, exactly as shown.

Room statuses are kept in the browser per date, so a refresh loses nothing.
The UI never asks for guest data and has nowhere to put it.

## Rolling fairness (multi-day)

The plan looks back over the last 7 planned days, so nobody carries more work
than the others for long.

- **The balance.** Each person's balance is what they actually did minus their
  fair share, summed over those days, in credits and in departures.
- **The correction.** Today's target moves against that balance by half
  (`carry = 0.5`). A full shift moves at most 1.5 credits and 1 departure a
  day.
- **Zero-sum.** The corrections cancel out, so the day's total work is
  unchanged.
- **Who is left out.** People on fixed shifts aren't corrected. VIP points
  aren't balanced either: only VIP-trained staff can take those rooms, so that
  imbalance comes from the skill rule.
- **Simulated results.** Over 10 random days, the gap between the most- and
  least-loaded person dropped from 8.2 to 1.5 credits. In the app over a week
  it dropped from 6.2 to 0.4. Without the correction, someone with standing
  pinned rooms drifted to +7 credits over 10 days without ever triggering a
  daily warning.
- **Where the history lives.** The UI rebuilds the balance from the plans
  saved in the browser, and each person's card shows it ("Solde 7 j"). The
  CLI keeps `config/history.json` (ids and numbers only). Use `--no-history`
  for test runs.
- **Test days count separately.** Days filled with "Exemple de test" only feed
  the balance of other test days.
- **Settings.** `[fairness]` in the config: `window_days`, `carry` (0 = off)
  and `max_daily`.

## Daily inputs (CSV / API)

`status.csv`: one line per room, from the PMS housekeeping report or typed in:

```
room,status,assign_to
101,SO N3 VIP1,
102,DEP ARR VIP2 RUSH,
103,SO N4 DND,
104,VC ARR,
105,OOO,
601,DEP,HK01
```

Optional columns: `night` and `vip`, if your export has them separately.
Codes such as `DEP CO ARR SO OCC VD VC OOO DND RUSH ECI LCO LIN NOLIN GREEN`
map to canonical flags in `[status_codes]`. Add the hotel's own codes there.

`staff.csv`: who is working today:

```
id,name,capacity,skills,max_floors,floors
HK01,Ana,1,vip,,
HK08,Hélène,0.5,,,1 2
```

`pins.csv` (optional, `--pins`): hardcoded rooms and shifts. It is reusable every day:

```
attendant,rooms,fixed
HK01,601-605,yes      # fixed shift: Ana gets exactly these rooms, nothing else
HK09,606 607,         # Inês always does these two; the planner adds more around them
HK05,F1,              # F1 = every room on floor 1
```

- `rooms` accepts single rooms, ranges (`601-605`) and whole floors (`F6`).
- Only pinned rooms that need cleaning today are assigned.
- `fixed = yes` makes the attendant's shift fully hardcoded. They are left out
  of the balancing, and everyone else shares the remaining work fairly.
- Without `fixed`, the attendant keeps the pinned rooms and gets more on top
  until they reach their fair share.
- For a one-day override, `assign_to` in the status file wins over the pins file.
- Pins for someone not working today are skipped, with a warning.
- A room pinned to two people is an error.
- Warnings also cover pinned rooms that exceed someone's fair share, or that
  break the floor / VIP rules. Pinned rooms are never moved.

The room inventory (`config/rooms_*.csv`: room, floor, category room|suite,
size_factor, section, optional credits) is set up once per hotel.
If `credits` is filled for a room, it is that room's departure-clean credit, and the stayover and check credits scale in proportion.

## Run

```bash
python3 -m hkplan plan --config config/hotel_des_bergues.toml \
  --status examples/status_2026-12-03.csv \
  --staff  examples/staff_2026-12-03.csv --pins examples/pins.csv \
  --date 2026-12-03 --open
# -> out/2026-12-03/sheets.html (print: Cmd+P, A4), assignments.csv, plan.json

python3 -m hkplan validate ...     # check a file without planning
python3 -m hkplan serve --config config/hotel_des_bergues.toml   # local HTTP API
python3 -m unittest discover tests
```

API: `POST /plan` with `{"date": "...", "statuses": [...], "staff": [...]}`.
Add an optional `"pins": [{"attendant": "HK01", "rooms": "601-605", "fixed": "yes"}]`.
Add `?format=html` or `?format=csv` for those formats.

## Status of this prototype

- `config/rooms_des_bergues.csv` is a **placeholder** (115 keys on floors
  1–6, ~43 suites, based on public totals). Replace it with the real room list.
- The credit table, the shift quota (14), minutes and weights are starting guesses. Tune them with the
  Executive Housekeeper.
