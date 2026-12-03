"""Loading inputs from CSV or plain dicts (API), with a strict privacy whitelist."""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Iterable

from .models import Attendant, Room, Task
from .status import StatusError, build_task

INVENTORY_COLUMNS = {"room", "floor", "category", "size_factor", "section", "credits"}
# The ONLY columns accepted in the daily status feed. Anything else (guest name,
# reservation id, remarks...) is refused, not silently dropped, so an export
# that leaks guest data fails loudly instead of being processed.
STATUS_COLUMNS = {"room", "status", "night", "vip", "assign_to"}
STAFF_COLUMNS = {"id", "name", "capacity", "skills", "max_floors", "floors"}


class InputError(ValueError):
    pass


def _check_columns(rows: list[dict], allowed: set[str], required: set[str], what: str):
    cols = set()
    for r in rows:
        cols |= set(r)
    cols.discard(None)
    extra = cols - allowed
    if extra:
        raise InputError(
            f"{what}: column(s) not allowed: {sorted(extra)}. "
            f"Allowed: {sorted(allowed)}. (Guest data must never be imported.)"
        )
    missing = required - cols
    if rows and missing:
        raise InputError(f"{what}: missing column(s) {sorted(missing)}")


def read_csv(path: str | Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = [
            {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
            for r in csv.DictReader(f)
        ]
    return [r for r in rows if any(r.values())]


def _int(v, default=None):
    v = str(v).strip() if v is not None else ""
    return int(v) if v else default


def _float(v, default):
    v = str(v).strip() if v is not None else ""
    return float(v) if v else default


def load_inventory(rows: Iterable[dict]) -> dict[str, Room]:
    rows = list(rows)
    _check_columns(rows, INVENTORY_COLUMNS, {"room", "floor", "category"}, "inventory")
    rooms: dict[str, Room] = {}
    for r in rows:
        cat = r["category"].lower()
        if cat not in ("room", "suite"):
            raise InputError(f"inventory: room {r['room']}: category must be room|suite")
        rooms[str(r["room"])] = Room(
            number=str(r["room"]),
            floor=int(r["floor"]),
            category=cat,
            size_factor=_float(r.get("size_factor"), 1.0),
            section=r.get("section", "") or "",
            credits=_float(r.get("credits"), None),
        )
    return rooms


def load_staff(rows: Iterable[dict]) -> list[Attendant]:
    rows = list(rows)
    _check_columns(rows, STAFF_COLUMNS, {"id", "name"}, "staff")
    staff = []
    seen = set()
    for r in rows:
        sid = str(r["id"])
        if sid in seen:
            raise InputError(f"staff: duplicate id {sid}")
        seen.add(sid)
        skills = r.get("skills") or ""
        floors = r.get("floors") or ""
        if isinstance(skills, str):
            skills = [s for s in skills.replace(";", " ").replace(",", " ").split() if s]
        if isinstance(floors, str):
            floors = [f for f in floors.replace(";", " ").replace(",", " ").split() if f]
        staff.append(
            Attendant(
                id=sid,
                name=str(r["name"]),
                capacity=_float(r.get("capacity"), 1.0),
                skills=frozenset(s.lower() for s in skills),
                max_floors=_int(r.get("max_floors")),
                floors=tuple(int(f) for f in floors),
            )
        )
    if not staff:
        raise InputError("staff: at least one attendant required")
    return staff


def load_tasks(
    rows: Iterable[dict], rooms: dict[str, Room], staff: list[Attendant], cfg: dict
) -> list[Task]:
    rows = list(rows)
    _check_columns(rows, STATUS_COLUMNS, {"room", "status"}, "status")
    staff_ids = {s.id for s in staff}
    tasks, errors, seen = [], [], set()
    for i, r in enumerate(rows, start=2):
        num = str(r["room"])
        if num not in rooms:
            errors.append(f"line {i}: unknown room {num!r}")
            continue
        if num in seen:
            errors.append(f"line {i}: room {num} listed twice")
            continue
        seen.add(num)
        lock = str(r.get("assign_to") or "").strip() or None
        if lock and lock not in staff_ids:
            errors.append(f"line {i}: assign_to {lock!r} is not on today's staff list")
            continue
        try:
            t = build_task(
                rooms[num],
                str(r.get("status", "")),
                cfg,
                night=_int(r.get("night")),
                vip=_int(r.get("vip")),
                locked_to=lock,
            )
        except (StatusError, ValueError) as e:
            errors.append(f"line {i}: room {num}: {e}")
            continue
        if t:
            tasks.append(t)
    if errors:
        raise InputError("status file errors:\n  " + "\n  ".join(errors))
    return tasks


# ---- pins: hardcoded rooms / shifts ------------------------------------------
PIN_COLUMNS = {"attendant", "rooms", "fixed"}
_TRUE = {"1", "true", "yes", "y", "oui", "x"}


def expand_rooms(spec: str, rooms: dict[str, Room]) -> list[str]:
    """'601 603-605 F2' -> room numbers. Fn = every room on floor n; a-b = numeric range."""
    out: list[str] = []
    for tok in spec.replace(",", " ").replace(";", " ").split():
        up = tok.upper()
        if up.startswith("F") and up[1:].isdigit():
            f = int(up[1:])
            hit = sorted((r for r in rooms.values() if r.floor == f), key=lambda r: r.sort_key)
            if not hit:
                raise InputError(f"pins: no rooms on floor {f}")
            out += [r.number for r in hit]
        elif "-" in tok:
            a, b = tok.split("-", 1)
            if not (a.isdigit() and b.isdigit()) or int(a) > int(b):
                raise InputError(f"pins: bad range {tok!r}")
            hit = [n for n in rooms if n.isdigit() and int(a) <= int(n) <= int(b)]
            if not hit:
                raise InputError(f"pins: range {tok!r} matches no room")
            out += sorted(hit, key=int)
        elif tok in rooms:
            out.append(tok)
        else:
            raise InputError(f"pins: unknown room {tok!r}")
    return out


def apply_pins(
    rows: Iterable[dict], rooms: dict[str, Room], staff: list[Attendant], tasks: list[Task]
) -> list[str]:
    """Pin rooms to attendants and mark fixed shifts. Mutates staff/tasks, returns warnings.

    A room's `assign_to` in today's status file wins over the standing pins file.
    Pins for attendants not working today are skipped with a warning, so one
    pins file can be reused every day.
    """
    rows = list(rows)
    _check_columns(rows, PIN_COLUMNS, {"attendant", "rooms"}, "pins")
    by_id = {s.id: s for s in staff}
    warnings: list[str] = []
    owner: dict[str, str] = {}
    for i, r in enumerate(rows, start=2):
        sid = str(r["attendant"]).strip()
        nums = expand_rooms(str(r.get("rooms") or ""), rooms)
        if sid not in by_id:
            warnings.append(f"Pins for {sid} skipped: not on today's staff list.")
            continue
        if str(r.get("fixed") or "").strip().lower() in _TRUE:
            by_id[sid].fixed = True
        for n in nums:
            if owner.get(n, sid) != sid:
                raise InputError(f"pins line {i}: room {n} already pinned to {owner[n]}")
            owner[n] = sid
    pinned_today = {s.id: 0 for s in staff}
    for t in tasks:
        if t.locked_to:  # today's assign_to wins
            pinned_today[t.locked_to] += 1
            continue
        if t.room.number in owner:
            t.locked_to = owner[t.room.number]
            pinned_today[t.locked_to] += 1
    for s in staff:
        if s.fixed and not pinned_today[s.id]:
            warnings.append(f"{s.name}: fixed shift but none of the pinned rooms need cleaning today.")
    return warnings
