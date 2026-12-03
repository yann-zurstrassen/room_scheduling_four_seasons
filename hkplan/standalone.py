"""Build a single self-contained HTML file: UI + JS engine + this hotel's config,
room list, team and pins. Open it by double-click; works offline in any modern
browser (Edge, Chrome, Safari, Firefox). Nothing is sent anywhere: the day's
statuses, team and pins edits are kept in that browser's local storage.

    python3 -m hkplan standalone --config config/hotel_des_bergues.toml --out dist/planificateur.html
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
from pathlib import Path

from . import __version__
from . import io as hio
from .config import data_path, inventory_path, load_config
from .report import CSS, FLAG_TXT, LABELS

HERE = Path(__file__).parent
MARKER = '<script>\n"use strict";'


def embed_data(cfg: dict) -> dict:
    rooms = hio.load_inventory(hio.read_csv(inventory_path(cfg)))
    roster_p, pins_p = data_path(cfg, "roster"), data_path(cfg, "pins")
    roster = hio.read_csv(roster_p) if roster_p.exists() else []
    pins = hio.read_csv(pins_p) if pins_p.exists() else []
    if roster:
        staff = hio.load_staff(roster)  # validate before shipping
        hio.apply_pins(pins, rooms, staff, [])
    return {
        "version": __version__,
        "built": dt.date.today().isoformat(),
        # file paths stay out of the shipped file: the browser only needs name + language
        "config": {**{k: v for k, v in cfg.items() if not k.startswith("_")},
                   "hotel": {k: cfg["hotel"][k] for k in ("name", "language") if k in cfg["hotel"]}},
        "inventory": [dataclasses.asdict(r) for r in sorted(rooms.values(), key=lambda r: r.sort_key)],
        "roster": roster,
        "pins": pins,
        "report": {"labels": LABELS, "flags": FLAG_TXT, "css": CSS},
    }


def build(config_path: str | Path, out: str | Path, hotel_name: str | None = None) -> Path:
    cfg = load_config(config_path)
    if hotel_name:
        cfg["hotel"]["name"] = hotel_name
    ui = (HERE / "ui.html").read_text(encoding="utf-8")
    engine = (HERE / "engine.js").read_text(encoding="utf-8")
    if ui.count(MARKER) != 1:
        raise RuntimeError("ui.html: main <script> marker not found")
    payload = json.dumps(embed_data(cfg), ensure_ascii=False).replace("</", "<\\/")
    inject = f"<script>window.HKPLAN_EMBED = {payload};</script>\n<script>\n{engine}\n</script>\n"
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(ui.replace(MARKER, inject + MARKER, 1), encoding="utf-8")
    return out
