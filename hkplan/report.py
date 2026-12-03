"""Outputs: printable HTML (one A4 page per attendant + supervisor summary), CSV, JSON."""
from __future__ import annotations

import csv
import html
import io
import json

from .solver import METRICS, Plan

LABELS = {
    "en": {
        "sheet": "Daily room assignment",
        "summary": "Supervisor summary",
        "attendant": "Attendant",
        "floors": "Floors",
        "rooms": "Rooms",
        "suites": "Suites",
        "full": "Departures",
        "stayover": "Stayovers",
        "linen": "Linen",
        "vip": "VIP pts",
        "minutes": "Est. min",
        "credits": "Credits",
        "order": "#",
        "room": "Room",
        "floor": "Fl.",
        "type": "Type",
        "task": "Task",
        "flags": "Notes",
        "start": "Start",
        "end": "End",
        "ok": "Done",
        "suite": "Suite",
        "room_t": "Room",
        "t_full": "Departure",
        "t_stayover": "Stayover",
        "t_check": "Check",
        "night": "night",
        "warnings": "Warnings",
        "fair": "fair share",
        "total": "Total",
        "signature": "Supervisor check",
        "nowarn": "No warnings — all rules met.",
        "remarks": "Remarks (maintenance, lost & found, minibar…)",
        "pinned": "Pinned",
        "fixed": "fixed shift",
        "balance": "7-day balance",
    },
    "fr": {
        "sheet": "Attribution des chambres du jour",
        "summary": "Récapitulatif gouvernante",
        "attendant": "Femme/valet de chambre",
        "floors": "Étages",
        "rooms": "Chambres",
        "suites": "Suites",
        "full": "Départs",
        "stayover": "Recouches",
        "linen": "Linge",
        "vip": "Pts VIP",
        "minutes": "Min. est.",
        "credits": "Crédits",
        "order": "#",
        "room": "Ch.",
        "floor": "Ét.",
        "type": "Type",
        "task": "Tâche",
        "flags": "Notes",
        "start": "Début",
        "end": "Fin",
        "ok": "Fait",
        "suite": "Suite",
        "room_t": "Chambre",
        "t_full": "Départ",
        "t_stayover": "Recouche",
        "t_check": "Contrôle",
        "night": "nuit",
        "warnings": "Alertes",
        "fair": "part équitable",
        "total": "Total",
        "signature": "Contrôle gouvernante",
        "nowarn": "Aucune alerte — toutes les règles respectées.",
        "remarks": "Remarques (technique, objets trouvés, minibar…)",
        "pinned": "Attribuée",
        "fixed": "planning fixe",
        "balance": "Solde 7 j",
    },
}

FLAG_TXT = {
    "en": {"rush": "RUSH", "early_checkin": "Early arrival", "late_checkout": "Late c/o",
           "dnd": "DND – retry", "arrival": "Arrival today", "no_linen": "Green: no linen"},
    "fr": {"rush": "URGENT", "early_checkin": "Arrivée tôt", "late_checkout": "Départ tardif",
           "dnd": "DND – repasser", "arrival": "Arrivée ce jour", "no_linen": "Green : pas de linge"},
}

CSS = """
@page { size: A4; margin: 12mm; }
* { box-sizing: border-box; }
body { font: 11pt/1.35 -apple-system, "Helvetica Neue", Arial, sans-serif; color: #111; margin: 0; }
.page { page-break-after: always; padding: 4mm 0; }
.page:last-child { page-break-after: auto; }
header { display: flex; justify-content: space-between; align-items: flex-end;
         border-bottom: 2px solid #111; padding-bottom: 3mm; margin-bottom: 4mm; }
h1 { font-size: 18pt; margin: 0; }
h2 { font-size: 12pt; margin: 0; font-weight: normal; color: #444; }
.meta { text-align: right; font-size: 10pt; color: #444; }
.kpis { display: flex; gap: 3mm; margin-bottom: 4mm; flex-wrap: wrap; }
.kpi { border: 1px solid #999; border-radius: 2mm; padding: 1.5mm 3mm; min-width: 22mm; }
.kpi b { display: block; font-size: 14pt; }
.kpi span { font-size: 8pt; color: #555; text-transform: uppercase; letter-spacing: .03em; }
table { width: 100%; border-collapse: collapse; }
th, td { border: 1px solid #999; padding: 1.6mm 2mm; text-align: left; vertical-align: middle; }
th { background: #eee; font-size: 9pt; text-transform: uppercase; letter-spacing: .03em; }
td.num, th.num { text-align: right; }
td.box { width: 14mm; }
tr.prio td { font-weight: bold; }
.vip { letter-spacing: -1px; }
.floorbreak td { border-top: 2px solid #111; }
.remarks { margin-top: 5mm; border: 1px solid #999; height: 28mm; padding: 2mm; font-size: 9pt; color: #555; }
.sign { margin-top: 4mm; font-size: 9pt; color: #555; }
.warn { background: #fff4d6; border: 1px solid #e0b040; padding: 3mm; margin-top: 4mm; }
.ok { background: #e8f6ea; border: 1px solid #6aae74; padding: 3mm; margin-top: 4mm; }
.small { font-size: 8.5pt; color: #555; }
@media screen { body { background: #ddd; } .page { background: #fff; width: 210mm; min-height: 297mm;
  margin: 8mm auto; padding: 12mm; box-shadow: 0 1px 6px rgba(0,0,0,.25); } }
"""


def _e(x) -> str:
    return html.escape(str(x))


def _fmt(v: float) -> str:
    return f"{round(v, 2):g}"


def to_html(plan: Plan, cfg: dict, date: str) -> str:
    lang = cfg["hotel"].get("language", "en")
    L, F = LABELS.get(lang, LABELS["en"]), FLAG_TXT.get(lang, FLAG_TXT["en"])
    hotel = _e(cfg["hotel"]["name"])
    pages = [_summary_page(plan, L, hotel, date)]
    for s in plan.staff:
        route = plan.assignment[s.id]
        m = plan.metrics[s.id]
        floors = sorted({t.room.floor for t in route})
        kpis = "".join(
            f'<div class="kpi"><b>{_fmt(m[k])}</b><span>{L[k]}</span></div>'
            for k in ("credits", "rooms", "suites", "full", "stayover", "linen", "minutes")
        )
        rows, prev_floor = [], None
        for n, t in enumerate(route, 1):
            flags = [F[f] for f in ("rush", "early_checkin", "arrival", "late_checkout", "dnd", "no_linen")
                     if f in t.flags]
            if t.locked_to:
                flags.append(L["pinned"])
            if t.clean == "stayover" and t.night:
                flags.insert(0, f"{t.night}ᵉ {L['night']}" if lang == "fr" else f"{L['night']} {t.night}")
            cls = []
            if t.route_key[0] == 0:
                cls.append("prio")
            if prev_floor is not None and t.room.floor != prev_floor:
                cls.append("floorbreak")
            prev_floor = t.room.floor
            rows.append(
                f'<tr class="{" ".join(cls)}"><td class="num">{n}</td><td><b>{_e(t.room.number)}</b></td>'
                f'<td class="num">{t.room.floor}</td>'
                f'<td>{L["suite"] if t.room.category == "suite" else L["room_t"]}</td>'
                f'<td>{L["t_" + t.clean]}</td><td>{"✔" if t.linen else ""}</td>'
                f'<td class="vip">{"★" * t.vip}</td><td>{_e(", ".join(flags))}</td>'
                f'<td class="num">{t.credits:g}</td><td class="num">{_fmt(t.minutes)}</td>'
                f'<td class="box"></td><td class="box"></td><td class="box"></td></tr>'
            )
        pages.append(f"""
<section class="page">
  <header>
    <div><h1>{_e(s.name)}</h1><h2>{L['sheet']} · {hotel}</h2></div>
    <div class="meta">{_e(date)}<br>{L['floors']}: <b>{', '.join(map(str, floors)) or '—'}</b></div>
  </header>
  <div class="kpis">{kpis}</div>
  <table>
    <thead><tr><th class="num">{L['order']}</th><th>{L['room']}</th><th class="num">{L['floor']}</th>
    <th>{L['type']}</th><th>{L['task']}</th><th>{L['linen']}</th><th>VIP</th><th>{L['flags']}</th>
    <th class="num">{L['credits']}</th><th class="num">{L['minutes']}</th><th>{L['start']}</th><th>{L['end']}</th><th>{L['ok']}</th></tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table>
  <div class="remarks">{L['remarks']}</div>
  <div class="sign">{L['signature']}: ____________________</div>
</section>""")
    return (
        f'<!DOCTYPE html><html lang="{lang}"><head><meta charset="utf-8">'
        f"<title>{hotel} — {_e(date)}</title><style>{CSS}</style></head><body>"
        + "".join(pages)
        + "</body></html>"
    )


def _summary_page(plan: Plan, L: dict, hotel: str, date: str) -> str:
    cols = ("floors", "credits", "rooms", "suites", "full", "stayover", "linen", "vip", "minutes")
    show_bal = any(abs(v) > 1e-9 for b in plan.balance.values() for v in b.values())
    head = "".join(f'<th class="num">{L[c]}</th>' for c in cols)
    if show_bal:
        head += f'<th class="num">{L["balance"]}</th>'
    body = []
    for s in plan.staff:
        m, tg = plan.metrics[s.id], plan.targets[s.id]
        cells = []
        for c in cols:
            v = m[c]
            if c == "floors":
                cells.append(f'<td class="num">{int(v)}</td>')
            else:
                cells.append(f'<td class="num">{_fmt(v)} <span class="small">({_fmt(round(tg[c], 1))})</span></td>')
        if show_bal:
            b = plan.balance.get(s.id, {}).get("credits")
            cells.append(f'<td class="num">{"—" if b is None else f"{b:+.1f}"}</td>')
        tag = f" · {L['fixed']}" if s.fixed else ""
        body.append(f"<tr><td>{_e(s.name)} <span class='small'>{_e(s.id)}{tag}</span></td>{''.join(cells)}</tr>")
    tot = {c: sum(plan.metrics[s.id][c] for s in plan.staff) for c in cols if c != "floors"}
    body.append(
        f"<tr><td><b>{L['total']}</b></td><td></td>"
        + "".join(f'<td class="num"><b>{_fmt(tot[c])}</b></td>' for c in cols if c != "floors")
        + ("<td></td>" if show_bal else "")
        + "</tr>"
    )
    if plan.warnings:
        warn = f'<div class="warn"><b>{L["warnings"]}</b><ul>' + "".join(
            f"<li>{_e(w)}</li>" for w in plan.warnings) + "</ul></div>"
    else:
        warn = f'<div class="ok">{L["nowarn"]}</div>'
    return f"""
<section class="page">
  <header><div><h1>{L['summary']}</h1><h2>{hotel}</h2></div><div class="meta">{_e(date)}</div></header>
  <table><thead><tr><th>{L['attendant']}</th>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>
  <p class="small">( ) = {L['fair']}</p>
  {warn}
</section>"""


def to_csv(plan: Plan) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["attendant_id", "attendant", "order", "room", "floor", "category", "task",
                "linen", "vip", "flags", "credits", "minutes", "pinned", "status"])
    for s in plan.staff:
        for n, t in enumerate(plan.assignment[s.id], 1):
            w.writerow([s.id, s.name, n, t.room.number, t.room.floor, t.room.category, t.clean,
                        int(t.linen), t.vip, " ".join(sorted(t.flags)), t.credits, t.minutes, int(bool(t.locked_to)), t.raw_status])
    return buf.getvalue()


def to_dict(plan: Plan, date: str) -> dict:
    return {
        "date": date,
        "cost": round(plan.cost, 3),
        "warnings": plan.warnings,
        "attendants": [
            {
                "id": s.id,
                "name": s.name,
                "fixed_shift": s.fixed,
                "metrics": {k: round(v, 1) for k, v in plan.metrics[s.id].items()},
                "fair_share": {k: round(plan.targets[s.id][k], 2) for k in METRICS},
                "balance": {k: round(v, 2) for k, v in plan.balance.get(s.id, {}).items()},
                "adjust": {k: round(v, 2) for k, v in plan.adjust.get(s.id, {}).items()},
                "rooms": [
                    {
                        "order": n,
                        "room": t.room.number,
                        "floor": t.room.floor,
                        "category": t.room.category,
                        "task": t.clean,
                        "linen": t.linen,
                        "vip": t.vip,
                        "flags": sorted(t.flags),
                        "credits": t.credits,
                        "pinned": bool(t.locked_to),
                        "minutes": t.minutes,
                    }
                    for n, t in enumerate(plan.assignment[s.id], 1)
                ],
            }
            for s in plan.staff
        ],
    }


def to_json(plan: Plan, date: str) -> str:
    return json.dumps(to_dict(plan, date), ensure_ascii=False, indent=2)
