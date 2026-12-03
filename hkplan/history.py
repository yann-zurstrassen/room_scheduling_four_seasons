"""Rolling-fairness ledger for the CLI: per date, each attendant's surplus (+) or
deficit (-) versus their fair share. Only ids and numbers, no names, no guest data.
(The UI keeps the same information in the browser, from the plans it saved.)"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from .solver import METRICS, Plan


def load(path: Path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def balances(history: dict, date: str, window: int) -> dict[str, dict[str, float]]:
    """Sum of deltas over the `window` days strictly before `date`."""
    try:
        today = dt.date.fromisoformat(date)
    except ValueError:
        return {}
    out: dict[str, dict[str, float]] = {}
    for d, per in history.items():
        try:
            age = (today - dt.date.fromisoformat(d)).days
        except ValueError:
            continue
        if 1 <= age <= window:
            for sid, deltas in per.items():
                acc = out.setdefault(sid, {})
                for m, v in deltas.items():
                    acc[m] = acc.get(m, 0.0) + float(v)
    return out


def record(path: Path, date: str, plan: Plan) -> None:
    """Store (overwrite) this date's deltas: re-planning a day replaces it."""
    try:
        dt.date.fromisoformat(date)
    except ValueError:
        return
    hist = load(path)
    hist[date] = {
        s.id: {m: round(plan.metrics[s.id][m] - plan.targets[s.id][m], 3) for m in METRICS}
        for s in plan.staff
        if not s.fixed
    }
    tmp = Path(path).with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(sorted(hist.items())), indent=1), encoding="utf-8")
    tmp.replace(path)
