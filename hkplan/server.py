"""Local web UI + HTTP API (stdlib only). Binds to localhost by default; keep it
on the hotel network. Nothing is sent anywhere else.

GET  /                  supervisor UI
GET  /api/setup         hotel name, room inventory, status codes, team roster, standing pins
PUT  /api/roster        save the team roster       {"rows": [{id, name, capacity, skills, max_floors, floors}]}
PUT  /api/pins          save the standing pins     {"rows": [{attendant, rooms, fixed}]}
POST /plan              JSON in -> JSON plan
POST /plan?format=html  JSON in -> printable sheets
POST /plan?format=csv   JSON in -> assignments CSV
POST /plan?format=bundle JSON in -> {"plan": ..., "html": ..., "csv": ...} (one plan, all formats)

/plan body (balances optional: rolling fairness, {attendant_id: {metric: past surplus}}):
{
  "date": "2026-12-03",
  "statuses": [{"room": "101", "status": "DEP ARR VIP2"}, ...],
  "staff":    [{"id": "HK01", "name": "Ana", "skills": "vip"}, ...],
  "pins":     [{"attendant": "HK01", "rooms": "601-605", "fixed": "yes"}, ...]   (optional)
}

All POST/PUT requests must be Content-Type: application/json. Browsers can't
send that cross-site without a CORS preflight (which is never answered), so
other web pages can't drive this server through the user's browser.
"""
from __future__ import annotations

import copy
import csv
import datetime as dt
import json
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import io as hio
from .config import data_path, inventory_path
from .report import to_csv, to_dict, to_html, to_json

MAX_BODY = 2_000_000
UI_FILE = Path(__file__).with_name("ui.html")
STAFF_ORDER = ["id", "name", "capacity", "skills", "max_floors", "floors"]
PIN_ORDER = ["attendant", "rooms", "fixed"]


def _write_csv(path: Path, rows: list[dict], cols: list[str]):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({c: ("" if r.get(c) is None else str(r.get(c))) for c in cols})
    tmp.replace(path)


def _read_optional(path: Path) -> list[dict]:
    return hio.read_csv(path) if path.exists() else []


def serve(cfg: dict, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = False):
    from .cli import run

    rooms = hio.load_inventory(hio.read_csv(inventory_path(cfg)))

    class H(BaseHTTPRequestHandler):
        def _send(self, code, body: str, ctype="application/json"):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", f"{ctype}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _err(self, code, msg):
            self._send(code, json.dumps({"error": msg}, ensure_ascii=False))

        def _body(self):
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                raise PermissionError("Content-Type must be application/json")
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise OverflowError("body too large")
            return json.loads(self.rfile.read(n) or b"{}")

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                return self._send(200, UI_FILE.read_text(encoding="utf-8"), "text/html")
            if path == "/health":
                return self._send(200, '{"ok": true}')
            if path == "/api/setup":
                setup = {
                    "hotel": cfg["hotel"]["name"],
                    "language": cfg["hotel"].get("language", "en"),
                    "rooms": [
                        {"room": r.number, "floor": r.floor, "category": r.category}
                        for r in sorted(rooms.values(), key=lambda r: r.sort_key)
                    ],
                    "status_codes": cfg["status_codes"],
                    "linen_every_nights": cfg["rules"]["linen_every_nights"],
                    "fairness": cfg["fairness"],
                    "roster": _read_optional(data_path(cfg, "roster")),
                    "pins": _read_optional(data_path(cfg, "pins")),
                }
                return self._send(200, json.dumps(setup, ensure_ascii=False))
            self._err(404, "not found")

        def do_PUT(self):
            path = urlparse(self.path).path
            try:
                body = self._body()
                rows = [{k: v for k, v in r.items()} for r in body.get("rows", [])]
                if path == "/api/roster":
                    hio.load_staff(rows)  # validates columns, ids, numbers
                    _write_csv(data_path(cfg, "roster"), rows, STAFF_ORDER)
                elif path == "/api/pins":
                    rows = [r for r in rows if str(r.get("rooms") or "").strip()]
                    hio._check_columns(rows, hio.PIN_COLUMNS, {"attendant", "rooms"}, "pins")
                    for r in rows:
                        hio.expand_rooms(str(r["rooms"]), rooms)
                    _write_csv(data_path(cfg, "pins"), rows, PIN_ORDER)
                else:
                    return self._err(404, "not found")
            except PermissionError as e:
                return self._err(415, str(e))
            except (hio.InputError, ValueError, KeyError, TypeError, AttributeError) as e:
                return self._err(400, str(e))
            self._send(200, '{"ok": true}')

        def do_POST(self):
            url = urlparse(self.path)
            if url.path != "/plan":
                return self._err(404, "not found")
            try:
                body = self._body()
                date = str(body.get("date") or dt.date.today().isoformat())
                plan = run(copy.deepcopy(cfg), body.get("statuses", []), body.get("staff", []),
                           body.get("pins", []), body.get("balances") or {})
            except PermissionError as e:
                return self._err(415, str(e))
            except OverflowError as e:
                return self._err(413, str(e))
            except (hio.InputError, ValueError, KeyError, TypeError, AttributeError) as e:
                return self._err(400, str(e))
            fmt = parse_qs(url.query).get("format", ["json"])[0]
            if fmt == "html":
                return self._send(200, to_html(plan, cfg, date), "text/html")
            if fmt == "csv":
                return self._send(200, to_csv(plan), "text/csv")
            if fmt == "bundle":
                return self._send(200, json.dumps({
                    "plan": to_dict(plan, date),
                    "html": to_html(plan, cfg, date),
                    "csv": to_csv(plan),
                }, ensure_ascii=False))
            return self._send(200, to_json(plan, date))

        def log_message(self, fmt, *args):  # never log request bodies
            print(f"{self.address_string()} {fmt % args}")

    url = f"http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:{port}/"
    srv = ThreadingHTTPServer((host, port), H)
    print(f"hkplan UI: {url}   (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
