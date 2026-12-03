"""The standalone app runs hkplan/engine.js, a JS port of the Python engine.
These tests run it under Node (skipped if Node isn't installed) and check it
agrees with Python on every task, and that its plans respect the rules."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from hkplan import io as hio
from hkplan.config import inventory_path, load_config
from hkplan.standalone import embed_data
from hkplan.status import build_task

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "hotel_des_bergues.toml"
NODE = shutil.which("node")
BALANCES = {"HK02": {"credits": 3.0, "full": 2}, "HK03": {"credits": -2.5}, "HK07": {"credits": 0.8, "full": -1},
            "HK01": {"credits": 9}, "NOBODY": {"credits": 5}, "HK04": {"credits": "x"}}

SCRIPT = r"""
const HK = require(process.argv[2]);
const input = JSON.parse(require("fs").readFileSync(process.argv[3], "utf8"));
(async () => {
  const cfg = input.embed.config, rooms = HK.loadInventory(input.embed.inventory);
  const tasks = {};
  for (const r of input.statuses) {
    const t = HK.buildTask(rooms[r.room], r.status, cfg);
    tasks[r.room] = t && { clean: t.clean, linen: t.linen, credits: t.credits, minutes: t.minutes, vip: t.vip };
  }
  let bad = null;
  try { HK.buildTask(rooms["101"], "SO Mr Smith", cfg); } catch (e) { bad = e.message; }
  let column = null;
  try { HK.loadTasks([{ room: "101", status: "SO", guest: "x" }], rooms, HK.loadStaff([{ id: "A", name: "A" }]), cfg); }
  catch (e) { column = e.message; }
  input.embed.config.solver.time_limit_s = 1.5;
  const b = await HK.planBundle(input.embed, { date: "2026-12-03", statuses: input.statuses, staff: input.embed.roster,
                                               pins: input.embed.pins, balances: input.balances });
  process.stdout.write(JSON.stringify({ tasks, bad, column, plan: b.plan, htmlLen: b.html.length, csvLines: b.csv.trim().split("\n").length }));
})().catch(e => { console.error(e); process.exit(1); });
"""


@unittest.skipUnless(NODE, "node not installed")
class EngineParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config(CONFIG)
        cls.embed = embed_data(cls.cfg)
        cls.statuses = [{"room": r["room"], "status": r["status"]}
                        for r in hio.read_csv(ROOT / "examples" / "status_2026-12-03.csv")]
        with tempfile.TemporaryDirectory() as d:
            script, data = Path(d) / "run.js", Path(d) / "in.json"
            script.write_text(SCRIPT)
            data.write_text(json.dumps({"embed": cls.embed, "statuses": cls.statuses, "balances": BALANCES}))
            out = subprocess.run([NODE, str(script), str(ROOT / "hkplan" / "engine.js"), str(data)],
                                 capture_output=True, text=True, timeout=60)
        if out.returncode:
            raise AssertionError(out.stderr)
        cls.js = json.loads(out.stdout)

    def test_tasks_identical(self):
        rooms = hio.load_inventory(hio.read_csv(inventory_path(self.cfg)))
        for r in self.statuses:
            t = build_task(rooms[r["room"]], r["status"], self.cfg)
            py = t and {"clean": t.clean, "linen": t.linen, "credits": t.credits, "minutes": t.minutes, "vip": t.vip}
            self.assertEqual(self.js["tasks"][r["room"]], py, f"room {r['room']} {r['status']!r}")

    def test_fairness_adjustments_identical(self):
        from hkplan.solver import Solver
        rooms = hio.load_inventory(hio.read_csv(inventory_path(self.cfg)))
        staff = hio.load_staff(self.embed["roster"])
        tasks = hio.load_tasks(self.statuses, rooms, staff, self.cfg)
        hio.apply_pins(self.embed["pins"], rooms, staff, tasks)
        py = Solver(tasks, staff, self.cfg, BALANCES).adjust
        js = {a["id"]: a["adjust"] for a in self.js["plan"]["attendants"]}
        for sid, adj in py.items():
            for m, v in adj.items():
                self.assertAlmostEqual(js[sid][m], round(v, 2), places=2, msg=f"{sid} {m}")
        self.assertEqual(js["HK01"], {})  # fixed shift: never adjusted

    def test_privacy_guards(self):
        self.assertIn("unknown status token", self.js["bad"])
        self.assertIn("not allowed", self.js["column"])

    def test_plan_rules(self):
        p = self.js["plan"]
        n_tasks = sum(1 for v in self.js["tasks"].values() if v)
        self.assertEqual(sum(len(a["rooms"]) for a in p["attendants"]), n_tasks)
        for a in p["attendants"]:
            self.assertLessEqual(a["metrics"]["floors"], 2, a["name"])
        fixed = [a for a in p["attendants"] if a["fixed_shift"]]
        self.assertTrue(fixed)
        for a in fixed:
            self.assertTrue(all(r["pinned"] for r in a["rooms"]))
        # measured against today's target = fair share + rolling-fairness correction
        flex = [a["metrics"]["credits"] / (a["fair_share"]["credits"] + a["adjust"].get("credits", 0))
                for a in p["attendants"] if not a["fixed_shift"]]
        self.assertLess(max(flex) - min(flex), 0.25)
        self.assertEqual(self.js["csvLines"], n_tasks + 1)
        self.assertGreater(self.js["htmlLen"], 10000)


if __name__ == "__main__":
    unittest.main()
