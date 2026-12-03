import unittest

from hkplan import io as hio
from hkplan.config import load_config
from hkplan.models import Room
from hkplan.solver import solve
from hkplan.status import StatusError, build_task

CFG = load_config(None)
CFG["solver"]["time_limit_s"] = 0.8


def inventory():
    rows = []
    for f in range(1, 5):
        for i in range(1, 13):
            rows.append({"room": f"{f}{i:02d}", "floor": str(f),
                         "category": "suite" if i <= 4 else "room"})
    return hio.load_inventory(rows)


class StatusTests(unittest.TestCase):
    room = Room("101", 1, "room")

    def test_linen_every_third_night(self):
        self.assertFalse(build_task(self.room, "SO N2", CFG).linen)
        self.assertTrue(build_task(self.room, "SO N3", CFG).linen)
        self.assertTrue(build_task(self.room, "SO N6", CFG).linen)
        self.assertFalse(build_task(self.room, "SO N6 GREEN", CFG).linen)

    def test_departure_always_linen(self):
        t = build_task(self.room, "DEP+ARR VIP2 RUSH", CFG)
        self.assertEqual((t.clean, t.linen, t.vip), ("full", True, 2))
        self.assertEqual(t.route_key[0], 0)

    def test_credits(self):
        suite = Room("601", 6, "suite")
        self.assertEqual(build_task(self.room, "DEP", CFG).credits, 1.0)
        self.assertEqual(build_task(suite, "DEP", CFG).credits, 2.0)
        self.assertEqual(build_task(suite, "SO N1", CFG).credits, 1.0)
        self.assertEqual(build_task(suite, "SO N1 VIP3", CFG).credits, 1.5)
        big = Room("602", 6, "suite", credits=3.0)  # per-room override
        self.assertEqual(build_task(big, "DEP", CFG).credits, 3.0)
        self.assertEqual(build_task(big, "SO", CFG).credits, 1.5)

    def test_no_task(self):
        self.assertIsNone(build_task(self.room, "OOO", CFG))
        self.assertIsNone(build_task(self.room, "VC", CFG))
        self.assertEqual(build_task(self.room, "VC ARR", CFG).clean, "check")

    def test_slash_codes(self):
        cfg = load_config(None)
        cfg["status_codes"]["C/O"] = "departure"
        self.assertEqual(build_task(self.room, "C/O ARR", cfg).clean, "full")

    def test_free_text_rejected(self):
        with self.assertRaises(StatusError):
            build_task(self.room, "SO Mr Smith", CFG)


class PrivacyTests(unittest.TestCase):
    def test_extra_column_rejected(self):
        staff = hio.load_staff([{"id": "A", "name": "A"}])
        with self.assertRaises(hio.InputError):
            hio.load_tasks([{"room": "101", "status": "SO", "guest": "X"}], inventory(), staff, CFG)


class SolverTests(unittest.TestCase):
    def setUp(self):
        self.rooms = inventory()
        self.staff = hio.load_staff([{"id": f"S{i}", "name": f"S{i}"} for i in range(4)])
        statuses = []
        for n, num in enumerate(sorted(self.rooms)):
            statuses.append({"room": num, "status": ["DEP", f"SO N{n % 5 + 1}", "DEP ARR"][n % 3]})
        statuses[0]["assign_to"] = "S3"
        self.tasks = hio.load_tasks(statuses, self.rooms, self.staff, CFG)

    def test_rules(self):
        plan = solve(self.tasks, self.staff, CFG)
        self.assertEqual(sum(len(r) for r in plan.assignment.values()), len(self.tasks))
        for s in self.staff:
            m = plan.metrics[s.id]
            self.assertLessEqual(m["floors"], 2)
        for k in ("full", "stayover", "linen"):
            vals = [plan.metrics[s.id][k] for s in self.staff]
            self.assertLessEqual(max(vals) - min(vals), 2, k)
        cred = [plan.metrics[s.id]["credits"] for s in self.staff]
        self.assertLessEqual(max(cred) - min(cred), 1.0)
        self.assertIn("101", [t.room.number for t in plan.assignment["S3"]])  # lock respected

    def test_floor_restriction_and_vip_skill(self):
        staff = hio.load_staff([
            {"id": "A", "name": "A", "floors": "1 2"},
            {"id": "B", "name": "B", "skills": "vip"},
            {"id": "C", "name": "C"},
            {"id": "D", "name": "D"},
        ])
        statuses = [{"room": n, "status": "SO N1 VIP3" if n == "402" else "DEP"} for n in self.rooms]
        tasks = hio.load_tasks(statuses, self.rooms, staff, CFG)
        plan = solve(tasks, staff, CFG)
        self.assertTrue(all(t.room.floor in (1, 2) for t in plan.assignment["A"]))
        self.assertIn("402", [t.room.number for t in plan.assignment["B"]])


class PinTests(unittest.TestCase):
    def setUp(self):
        self.rooms = inventory()
        self.staff = hio.load_staff([{"id": f"S{i}", "name": f"S{i}"} for i in range(4)])
        self.status = [{"room": n, "status": "DEP"} for n in self.rooms]

    def plan(self, pins):
        tasks = hio.load_tasks(self.status, self.rooms, self.staff, CFG)
        warns = hio.apply_pins(pins, self.rooms, self.staff, tasks)
        return solve(tasks, self.staff, CFG, warns)

    def test_expand(self):
        self.assertEqual(hio.expand_rooms("101 103-105", self.rooms), ["101", "103", "104", "105"])
        self.assertEqual(len(hio.expand_rooms("F2", self.rooms)), 12)
        with self.assertRaises(hio.InputError):
            hio.expand_rooms("999", self.rooms)

    def test_fixed_shift_gets_only_pinned_rooms(self):
        plan = self.plan([{"attendant": "S0", "rooms": "101-103", "fixed": "yes"}])
        self.assertEqual(sorted(t.room.number for t in plan.assignment["S0"]), ["101", "102", "103"])
        others = [plan.metrics[f"S{i}"]["credits"] for i in (1, 2, 3)]
        self.assertLessEqual(max(others) - min(others), 2.0)  # balanced to within one suite

    def test_partial_pin_is_built_around(self):
        plan = self.plan([{"attendant": "S1", "rooms": "401 402"}])
        got = [t.room.number for t in plan.assignment["S1"]]
        self.assertIn("401", got)
        self.assertIn("402", got)
        self.assertGreater(len(got), 2)  # gets more rooms on top

    def test_daily_assign_to_beats_pins(self):
        self.status[0]["assign_to"] = "S2"  # room 101
        plan = self.plan([{"attendant": "S0", "rooms": "101"}])
        self.assertIn("101", [t.room.number for t in plan.assignment["S2"]])

    def test_absent_attendant_and_conflict(self):
        plan = self.plan([{"attendant": "NOBODY", "rooms": "101"}])
        self.assertTrue(any("NOBODY" in w for w in plan.warnings))
        with self.assertRaises(hio.InputError):
            self.plan([{"attendant": "S0", "rooms": "101"}, {"attendant": "S1", "rooms": "101"}])

    def test_no_guest_columns_in_pins(self):
        with self.assertRaises(hio.InputError):
            self.plan([{"attendant": "S0", "rooms": "101", "guest": "X"}])


class FairnessTests(unittest.TestCase):
    def setUp(self):
        self.rooms = inventory()
        self.staff = hio.load_staff([{"id": f"S{i}", "name": f"S{i}"} for i in range(4)])
        self.tasks = hio.load_tasks([{"room": n, "status": "DEP"} for n in self.rooms], self.rooms, self.staff, CFG)

    def test_targets_shift_zero_sum_and_capped(self):
        from hkplan.solver import CR, Solver
        s = Solver(self.tasks, self.staff, CFG, {"S0": {"credits": 10}, "S1": {"credits": -1}})
        adj = [s.adjust[x.id]["credits"] for x in self.staff]
        self.assertAlmostEqual(sum(adj), 0, places=9)          # day's total unchanged
        self.assertLess(adj[0], 0)                             # did more before -> less today
        self.assertGreater(adj[1], 0)
        self.assertLessEqual(abs(adj[0]), 1.5 * 2)             # capped (cap + zero-sum spread)
        self.assertAlmostEqual(s.targets[0][CR], s.fair[0][CR] + adj[0])

    def test_plan_follows_adjusted_targets(self):
        plan = solve(self.tasks, self.staff, CFG, balances={"S0": {"credits": 6}, "S3": {"credits": -6}})
        self.assertLess(plan.metrics["S0"]["credits"], plan.metrics["S3"]["credits"])
        self.assertEqual(plan.targets["S0"]["credits"], plan.targets["S3"]["credits"])  # fair share itself unchanged

    def test_off_and_garbage(self):
        from hkplan.solver import Solver
        cfg = load_config(None)
        cfg["fairness"]["carry"] = 0
        self.assertEqual(Solver(self.tasks, self.staff, cfg, {"S0": {"credits": 5}}).adjust["S0"], {})
        s = Solver(self.tasks, self.staff, CFG, {"S0": {"credits": "abc"}, "S1": None, "ZZ": {"credits": 3}})
        self.assertTrue(all(abs(v) < 1e-9 for a in s.adjust.values() for v in a.values()))

    def test_history_window(self):
        import tempfile
        from pathlib import Path
        from hkplan import history
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "h.json"
            for date in ("2026-12-01", "2026-12-05", "2026-12-08"):
                history.record(path, date, solve(self.tasks, self.staff, CFG))
            h = history.load(path)
            self.assertEqual(sorted(h), ["2026-12-01", "2026-12-05", "2026-12-08"])
            b = history.balances(h, "2026-12-09", 7)   # window: 12-02 .. 12-08
            one = history.balances({"2026-12-05": h["2026-12-05"], "2026-12-08": h["2026-12-08"]}, "2026-12-09", 7)
            self.assertEqual(b, one)                   # 12-01 is outside the window
            self.assertEqual(history.balances(h, "2026-12-08", 7).keys(), b.keys())


if __name__ == "__main__":
    unittest.main()
