from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Room:
    number: str
    floor: int
    category: str  # "room" | "suite"
    size_factor: float = 1.0
    section: str = ""  # wing / corridor, optional
    credits: float | None = None  # departure-clean credits for this room (overrides category default)

    @property
    def sort_key(self):
        m = re.search(r"\d+", self.number)
        return (self.floor, int(m.group()) if m else 0, self.number)


@dataclass
class Task:
    room: Room
    clean: str  # "full" | "stayover" | "check"
    linen: bool
    vip: int
    flags: frozenset[str]
    minutes: float
    credits: float = 0.0
    night: int | None = None
    locked_to: str | None = None
    raw_status: str = ""

    @property
    def route_key(self):
        if self.flags & {"rush", "early_checkin"}:
            prio = 0
        elif self.flags & {"late_checkout", "dnd"}:
            prio = 2
        else:
            prio = 1
        return (prio, *self.room.sort_key)


@dataclass
class Attendant:
    id: str
    name: str
    capacity: float = 1.0  # 1.0 = full shift, 0.5 = half shift
    skills: frozenset[str] = field(default_factory=frozenset)
    max_floors: int | None = None
    floors: tuple[int, ...] = ()  # optional: restrict to these floors
    fixed: bool = False  # hardcoded shift: gets ONLY its pinned rooms, excluded from balancing
