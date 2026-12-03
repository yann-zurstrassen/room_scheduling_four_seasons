"""Configuration: built-in defaults deep-merged with a per-hotel TOML file."""
from __future__ import annotations

import copy
import tomllib
from pathlib import Path

DEFAULTS: dict = {
    "hotel": {
        "name": "Hotel",
        "inventory": "rooms.csv",  # relative to the config file
        "roster": "staff_roster.csv",  # team list edited from the UI
        "pins": "pins.csv",  # standing pins edited from the UI
        "history": "history.json",  # past plans' per-attendant imbalance (CLI)
        "language": "en",  # en | fr
    },
    "rules": {
        "max_floors_per_attendant": 2,
        "linen_on_departure": True,  # linen always changed between guests
        "linen_every_nights": 3,  # stayover linen change every N nights
        "shift_minutes": 450,  # productive minutes for capacity 1.0
        "vip_skill_from_level": 2,  # level at which a "vip" skilled attendant is required
        "require_vip_skill": True,
        # Workload quota for a full shift (capacity 1.0), in credits.
        # 0 = no credit quota; fall back to shift_minutes for the overload warning.
        "shift_credits": 0,
    },
    "credits": {
        # Credits per clean type and room category, multiplied by the room's size factor
        # (or replaced by the inventory's per-room `credits` column, which is the
        # departure-clean credit of that room; other clean types scale proportionally).
        "full": {"room": 1.0, "suite": 2.0},
        "stayover": {"room": 0.5, "suite": 1.0},
        "check": {"room": 0.25, "suite": 0.25},
        "linen_extra": 0.0,  # most credit tables already include linen
        "vip_extra": [0.0, 0.0, 0.25, 0.5],  # added per service level 0..3
    },
    "minutes": {
        # base minutes per clean type and room category, multiplied by the room's size_factor
        "full": {"room": 40, "suite": 70},  # departure / vacant dirty
        "stayover": {"room": 25, "suite": 40},
        "check": {"room": 10, "suite": 15},  # vacant clean room with arrival: inspect / touch-up
        "linen_extra": 10,
        "vip_multiplier": [1.0, 1.15, 1.3, 1.5],  # index = service level
    },
    "weights": {
        # cost = weight * ((actual - fair_share) / unit)^2, summed over attendants.
        # Credits are THE workload measure; the other counts only spread the mix fairly.
        "credits": 30,
        "credits_unit": 0.25,
        "suites": 2,
        "rooms": 2,
        "full": 8,
        "stayover": 8,
        "linen": 6,
        "vip": 4,
        "minutes": 0,  # minutes are shown as an estimate only; set >0 to balance them too
        "minutes_unit": 15,  # a deviation of this many minutes costs `minutes` weight
        "extra_floor": 3,  # soft penalty per floor beyond the first
        "overload_per_minute": 0.5,  # beyond shift_minutes * capacity (if no credit quota)
        "overload_per_credit": 20,  # beyond shift_credits * capacity
        "hard": 1000000,  # hard-rule violation (must dwarf any balancing cost)
    },
    "solver": {"time_limit_s": 3.0, "seed": 42, "restarts": 4},
    # Rolling fairness: each attendant's surplus/deficit vs fair share over the last
    # `window_days` planned days is partly compensated today (zero-sum across the team).
    "fairness": {
        "window_days": 7,
        "carry": 0.5,  # share of the past imbalance to give back today (0 = off)
        # largest correction per day and per metric (scaled by capacity).
        # Not "vip": only VIP-trained staff can take VIP rooms, so that imbalance is
        # structural and correcting it would just fight the skill rule.
        "max_daily": {"credits": 1.5, "full": 1},
    },
    # PMS / handwritten code -> canonical flag. Tokens are case-insensitive.
    # Special tokens handled in code: N<k> (night of stay), VIP<k> (service level).
    "status_codes": {
        "DEP": "departure",
        "CO": "departure",
        "ARR": "arrival",
        "SO": "stayover",
        "OCC": "stayover",
        "VD": "vacant_dirty",
        "VC": "vacant_clean",
        "VAC": "vacant_clean",
        "OOO": "out_of_order",
        "OOS": "out_of_order",
        "DND": "dnd",
        "RUSH": "rush",
        "ECI": "early_checkin",
        "LCO": "late_checkout",
        "LIN": "linen",
        "NOLIN": "no_linen",
        "GREEN": "no_linen",
    },
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | Path | None) -> dict:
    if path is None:
        cfg = copy.deepcopy(DEFAULTS)
        cfg["_dir"] = str(Path.cwd())
        return cfg
    path = Path(path)
    with path.open("rb") as f:
        user = tomllib.load(f)
    cfg = _merge(DEFAULTS, user)
    cfg["status_codes"] = {k.upper(): v for k, v in cfg["status_codes"].items()}
    cfg["_dir"] = str(path.parent.resolve())
    return cfg


def data_path(cfg: dict, key: str) -> Path:
    p = Path(cfg["hotel"][key])
    return p if p.is_absolute() else Path(cfg["_dir"]) / p


def inventory_path(cfg: dict) -> Path:
    return data_path(cfg, "inventory")
