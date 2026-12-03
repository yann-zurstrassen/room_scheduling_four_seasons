"""Turn a room's status string into a cleaning task.

A status string is a list of tokens separated by spaces, '+', '|', ',' or ';':

    "DEP+ARR VIP2 RUSH"   departure with same-day arrival, service level 2, do first
    "SO N3"               stayover, 3rd night -> linen change (with linen_every_nights = 3)
    "SO N4 DND"           stayover, do-not-disturb (scheduled last)
    "VC ARR"              vacant clean, arrival today -> quick check
    "OOO"                 out of order -> no task

Every token must be known (config [status_codes], N<k> or VIP<k>); anything else
is rejected. That keeps free text — and therefore guest data — out of the system.
"""
from __future__ import annotations

import re

from .models import Room, Task

_SPLIT = re.compile(r"[\s+|,;]+")  # "/" kept: codes like C/O
_NIGHT = re.compile(r"^N(\d{1,3})$")
_VIP = re.compile(r"^VIP(\d)$")


class StatusError(ValueError):
    pass


def parse_status(text: str, cfg: dict) -> tuple[set[str], int | None, int]:
    codes = cfg["status_codes"]
    flags: set[str] = set()
    night: int | None = None
    vip = 0
    for tok in filter(None, _SPLIT.split(text.strip().upper())):
        if tok in codes:
            flags.add(codes[tok])
        elif m := _NIGHT.match(tok):
            night = int(m.group(1))
        elif m := _VIP.match(tok):
            vip = int(m.group(1))
        else:
            raise StatusError(f"unknown status token {tok!r}")
    return flags, night, vip


def build_task(
    room: Room,
    status: str,
    cfg: dict,
    night: int | None = None,
    vip: int | None = None,
    locked_to: str | None = None,
) -> Task | None:
    flags, s_night, s_vip = parse_status(status, cfg)
    night = night if night is not None else s_night
    vip = vip if vip is not None else s_vip

    if "out_of_order" in flags:
        return None
    if flags & {"departure", "vacant_dirty"}:
        clean = "full"
    elif "stayover" in flags:
        clean = "stayover"
    elif "arrival" in flags:
        clean = "check"
    else:
        return None  # vacant clean, nothing due

    rules, mins = cfg["rules"], cfg["minutes"]
    every = int(rules["linen_every_nights"])
    if clean == "full":
        linen = bool(rules["linen_on_departure"])
    elif clean == "stayover":
        linen = bool(night and every and night % every == 0)
    else:
        linen = False
    if "linen" in flags:
        linen = True
    if "no_linen" in flags and clean == "stayover":
        linen = False

    mult = mins["vip_multiplier"]
    vip = max(0, min(int(vip), len(mult) - 1))
    minutes = mins[clean][room.category] * room.size_factor
    if linen:
        minutes += mins["linen_extra"]
    minutes *= mult[vip]

    cr = cfg["credits"]
    base_full = cr["full"][room.category]
    factor = room.credits / base_full if room.credits and base_full else room.size_factor
    credits = cr[clean][room.category] * factor
    if linen:
        credits += cr["linen_extra"]
    vx = cr["vip_extra"]
    credits += vx[min(vip, len(vx) - 1)]

    return Task(
        room=room,
        clean=clean,
        linen=linen,
        vip=vip,
        flags=frozenset(flags),
        minutes=round(minutes, 1),
        credits=round(credits, 2),
        night=night,
        locked_to=locked_to or None,
        raw_status=status.strip(),
    )
