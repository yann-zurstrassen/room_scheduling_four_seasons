"""Command line entry point.

  hkplan plan --config config/hotel_des_bergues.toml \
              --status examples/status_2026-12-03.csv \
              --staff examples/staff_2026-12-03.csv --out out --open
  hkplan validate --config ... --status ... --staff ...
  hkplan standalone --config ... --out dist/planificateur.html   # one file to share
  hkplan ui --config ...        # web UI for the supervisor (opens the browser)
  hkplan serve --config ... [--port 8765]
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
import webbrowser
from pathlib import Path

from . import io as hio
from . import history
from .config import data_path, inventory_path, load_config
from .report import to_csv, to_html, to_json
from .solver import solve


def prepare(cfg: dict, status_rows, staff_rows, pin_rows=()):
    rooms = hio.load_inventory(hio.read_csv(inventory_path(cfg)))
    staff = hio.load_staff(staff_rows)
    tasks = hio.load_tasks(status_rows, rooms, staff, cfg)
    warnings = hio.apply_pins(pin_rows, rooms, staff, tasks)
    return rooms, staff, tasks, warnings


def run(cfg: dict, status_rows, staff_rows, pin_rows=(), balances=None):
    _, staff, tasks, warnings = prepare(cfg, status_rows, staff_rows, pin_rows)
    return solve(tasks, staff, cfg, warnings, balances)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="hkplan", description="Housekeeping allocation")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("plan", "validate"):
        sp = sub.add_parser(name)
        sp.add_argument("--config", required=True)
        sp.add_argument("--status", required=True, help="CSV: room,status[,night,vip,assign_to]")
        sp.add_argument("--staff", required=True, help="CSV: id,name[,capacity,skills,max_floors,floors]")
        sp.add_argument("--pins", help="CSV: attendant,rooms[,fixed]  e.g. HK01,601-605 F2,yes")
        if name == "plan":
            sp.add_argument("--date", default=dt.date.today().isoformat())
            sp.add_argument("--out", default="out")
            sp.add_argument("--time", type=float, help="solver time limit (s)")
            sp.add_argument("--open", action="store_true", help="open sheets in browser to print")
            sp.add_argument("--no-history", action="store_true",
                            help="ignore and don't update the rolling-fairness history (e.g. for tests)")
    sb = sub.add_parser("standalone", help="build a single offline HTML file to share")
    sb.add_argument("--config", required=True)
    sb.add_argument("--out", default="dist/planificateur.html")
    sb.add_argument("--hotel-name", help="override the hotel name (e.g. for a shareable demo)")
    sv = sub.add_parser("serve", aliases=["ui"], help="web UI + API")
    sv.add_argument("--config", required=True)
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8765)
    sv.add_argument("--open", action="store_true", help="open the UI in the browser")
    a = p.parse_args(argv)

    cfg = load_config(a.config)
    try:
        if a.cmd == "standalone":
            from .standalone import build

            out = build(a.config, a.out, a.hotel_name)
            print(f"Built {out} ({out.stat().st_size // 1024} KB) — send this one file; open it by double-click.")
            return 0
        if a.cmd in ("serve", "ui"):
            from .server import serve

            serve(cfg, a.host, a.port, open_browser=a.open or a.cmd == "ui")
            return 0
        status_rows, staff_rows = hio.read_csv(a.status), hio.read_csv(a.staff)
        pin_rows = hio.read_csv(a.pins) if a.pins else []
        if a.cmd == "validate":
            rooms, staff, tasks, warnings = prepare(cfg, status_rows, staff_rows, pin_rows)
            pinned = sum(1 for t in tasks if t.locked_to)
            print(f"OK: {len(rooms)} rooms in inventory, {len(tasks)} tasks "
                  f"({pinned} pinned), {len(staff)} attendants.")
            for w in warnings:
                print("WARNING:", w)
            return 0
        if a.time:
            cfg["solver"]["time_limit_s"] = a.time
        hist_path = data_path(cfg, "history")
        use_hist = not a.no_history
        bal = history.balances(history.load(hist_path), a.date, int(cfg["fairness"]["window_days"])) if use_hist else {}
        plan = run(cfg, status_rows, staff_rows, pin_rows, bal)
        if use_hist:
            history.record(hist_path, a.date, plan)
    except (hio.InputError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2

    out = Path(a.out) / a.date
    out.mkdir(parents=True, exist_ok=True)
    (out / "sheets.html").write_text(to_html(plan, cfg, a.date), encoding="utf-8")
    (out / "assignments.csv").write_text(to_csv(plan), encoding="utf-8")
    (out / "plan.json").write_text(to_json(plan, a.date), encoding="utf-8")

    print(f"{len(plan.tasks)} rooms -> {len(plan.staff)} attendants   (cost {plan.cost:.1f})")
    hdr = f"{'attendant':<18}{'bal7d':>6}{'adj':>6}{'cred':>6}{'fl':>3}{'rooms':>6}{'suite':>6}{'dep':>5}{'so':>4}{'lin':>5}{'vip':>5}{'min':>6}"
    print(hdr)
    for s in plan.staff:
        m = plan.metrics[s.id]
        print(f"{s.name[:17]:<18}{plan.balance[s.id].get('credits', 0):>+6.1f}"
              f"{plan.adjust[s.id].get('credits', 0):>+6.2f}{m['credits']:>6.2f}{int(m['floors']):>3}{m['rooms']:>6.0f}{m['suites']:>6.0f}"
              f"{m['full']:>5.0f}{m['stayover']:>4.0f}{m['linen']:>5.0f}{m['vip']:>5.0f}{m['minutes']:>6.0f}")
    for w in plan.warnings:
        print("WARNING:", w)
    print(f"Written: {out}/sheets.html, assignments.csv, plan.json")
    if a.open:
        webbrowser.open((out / "sheets.html").resolve().as_uri())
    return 0
