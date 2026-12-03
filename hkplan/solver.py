"""Allocation optimiser: greedy floor-sweep start + simulated annealing.

Hard rules (heavy penalty, reported if they can't be met):
  * at most `max_floors_per_attendant` distinct floors per attendant
  * floor restrictions per attendant
  * rooms at/above `vip_skill_from_level` go to attendants with the "vip" skill
  * locked rooms (assign_to) never move

Soft goals: each attendant's share of suites, normal rooms, departures,
stayovers, linen changes, VIP level points and minutes should match their
fair share (proportional to capacity). Prefer one floor over two, and keep
each attendant within their shift.

Pure Python, no dependencies, deterministic for a given seed.
"""
from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, field

from .models import Attendant, Task

METRICS = ("suites", "rooms", "full", "stayover", "linen", "vip", "minutes", "credits")
K = len(METRICS)
MIN = METRICS.index("minutes")
CR = METRICS.index("credits")
UNITS = {"minutes": "minutes_unit", "credits": "credits_unit"}


def task_vector(t: Task) -> tuple[float, ...]:
    suite = t.room.category == "suite"
    return (
        1.0 if suite else 0.0,
        0.0 if suite else 1.0,
        1.0 if t.clean == "full" else 0.0,
        1.0 if t.clean == "stayover" else 0.0,
        1.0 if t.linen else 0.0,
        float(t.vip),
        float(t.minutes),
        float(t.credits),
    )


@dataclass
class Plan:
    staff: list[Attendant]
    tasks: list[Task]
    assignment: dict[str, list[Task]]  # attendant id -> ordered route
    metrics: dict[str, dict[str, float]]  # attendant id -> metric -> value
    targets: dict[str, dict[str, float]]  # fair share before rolling-fairness correction
    cost: float
    warnings: list[str] = field(default_factory=list)
    balance: dict[str, dict[str, float]] = field(default_factory=dict)  # past surplus (+) / deficit (-)
    adjust: dict[str, dict[str, float]] = field(default_factory=dict)  # correction applied today


class Solver:
    def __init__(self, tasks: list[Task], staff: list[Attendant], cfg: dict, balances=None):
        self.tasks, self.staff, self.cfg = tasks, staff, cfg
        rules, w = cfg["rules"], cfg["weights"]
        self.warnings: list[str] = []
        n = len(staff)
        self.w = [float(w[m]) / float(w.get(UNITS.get(m, ""), 1)) ** 2 for m in METRICS]
        self.hard = float(w["hard"])
        self.extra_floor = float(w["extra_floor"])
        # overload is measured in credits if a credit quota is set, else in minutes
        quota = float(rules.get("shift_credits") or 0)
        if quota > 0:
            self.load_k, self.overload, base = CR, float(w["overload_per_credit"]), quota
        else:
            self.load_k, self.overload, base = MIN, float(w["overload_per_minute"]), float(rules["shift_minutes"])
        self.vecs = [task_vector(t) for t in tasks]
        self.floor = [t.room.floor for t in tasks]

        idx = {s.id: i for i, s in enumerate(staff)}
        self.locked = [idx[t.locked_to] if t.locked_to else None for t in tasks]
        self.free = [i for i, l in enumerate(self.locked) if l is None]

        # Fair shares. Attendants with a fixed (hardcoded) shift keep exactly their
        # pinned rooms; everything else is shared among the others by capacity.
        fixed_vec = [[0.0] * K for _ in staff]
        for t, l in enumerate(self.locked):
            if l is not None and staff[l].fixed:
                for k in range(K):
                    fixed_vec[l][k] += self.vecs[t][k]
        flex = [i for i, s in enumerate(staff) if not s.fixed]
        if not flex and self.free:
            raise ValueError("every attendant has a fixed shift, but some rooms are not pinned")
        caps = [max(s.capacity, 0.01) for s in staff]
        C = sum(caps[i] for i in flex) or 1.0
        pool = [sum(v[k] for v in self.vecs) - sum(f[k] for f in fixed_vec) for k in range(K)]
        self.targets = [
            fixed_vec[i] if s.fixed else [pool[k] * caps[i] / C for k in range(K)]
            for i, s in enumerate(staff)
        ]
        self.fair = [row[:] for row in self.targets]
        self._apply_balances(balances or {}, caps)
        self.maxf = [s.max_floors or int(rules["max_floors_per_attendant"]) for s in staff]
        self.shift = [base * s.capacity for s in staff]

        vip_from = int(rules["vip_skill_from_level"])
        any_vip = any("vip" in s.skills for s in staff)
        need_vip = bool(rules["require_vip_skill"]) and any_vip
        if rules["require_vip_skill"] and not any_vip and any(t.vip >= vip_from for t in tasks):
            self.warnings.append(
                f"No attendant has the 'vip' skill: level {vip_from}+ rooms are spread without it."
            )
        self.pen = []
        for t, lk in zip(tasks, self.locked):
            if lk is not None:  # pinned rooms never move: the supervisor's choice wins
                self.pen.append([0.0] * n)
                continue
            row = []
            for s in staff:
                p = 0.0
                if s.floors and t.room.floor not in s.floors:
                    p += self.hard
                if need_vip and t.vip >= vip_from and "vip" not in s.skills:
                    p += self.hard
                if s.fixed:  # a hardcoded shift gets no extra rooms
                    p += self.hard
                row.append(p)
            self.pen.append(row)
        self.rng = random.Random(cfg["solver"]["seed"])
        self.hs = 1.0  # hard-penalty scale; ramped up during annealing
        self.n = n

    def _apply_balances(self, balances: dict, caps: list[float]):
        """Rolling fairness: shift today's targets against each person's past imbalance.

        balance > 0 means they did more than their fair share recently, so today's
        target goes down (and someone else's up). Corrections are capped per day,
        scaled by capacity, and sum to zero, so the day's total is unchanged."""
        fc = self.cfg.get("fairness", {})
        carry = float(fc.get("carry", 0) or 0)
        self.balance = {s.id: {} for s in self.staff}
        self.adjust = {s.id: {} for s in self.staff}
        flex = [i for i, s in enumerate(self.staff) if not s.fixed]
        if carry <= 0 or len(flex) < 2 or not isinstance(balances, dict):
            return
        for m, cap in (fc.get("max_daily") or {}).items():
            if m not in METRICS:
                continue
            k = METRICS.index(m)
            raw = {}
            for i in flex:
                try:
                    b = float((balances.get(self.staff[i].id) or {}).get(m, 0) or 0)
                except (TypeError, ValueError, AttributeError):
                    b = 0.0
                if not math.isfinite(b):
                    b = 0.0
                self.balance[self.staff[i].id][m] = b
                lim = float(cap) * caps[i]
                raw[i] = max(-lim, min(lim, -carry * b))
            mean = sum(raw.values()) / sum(caps[i] for i in flex)
            for i in flex:
                a = raw[i] - caps[i] * mean
                self.targets[i][k] = max(0.0, self.targets[i][k] + a)
                self.adjust[self.staff[i].id][m] = a

    # ---- cost -------------------------------------------------------------
    def term(self, i: int, vec, nfloors: int, pen: float) -> float:
        tg, w = self.targets[i], self.w
        c = 0.0
        for k in range(K):
            d = vec[k] - tg[k]
            c += w[k] * d * d
        if nfloors > self.maxf[i]:
            c += self.hard * self.hs * (nfloors - self.maxf[i])
        if nfloors > 1:
            c += self.extra_floor * (nfloors - 1)
        over = vec[self.load_k] - self.shift[i]
        if over > 0:
            c += self.overload * over
        return c + pen * self.hs

    # ---- state ------------------------------------------------------------
    def _init_state(self, order: list[int]):
        n, T = self.n, len(self.tasks)
        assign = [-1] * T
        for t, l in enumerate(self.locked):
            if l is not None:
                assign[t] = l
        # sweep rooms in floor/room order and fill attendants up to their minute share
        sweep = sorted(self.free, key=lambda t: self.tasks[t].room.sort_key)
        load = [0.0] * n
        for t, l in enumerate(self.locked):
            if l is not None:
                load[l] += self.vecs[t][CR]
        pos = 0
        for t in sweep:
            # skip attendants already at their share, but never run past the last
            while pos < n - 1 and load[order[pos]] >= self.targets[order[pos]][CR]:
                pos += 1
            # respect floor restrictions in the starting point where possible
            i = order[pos]
            if self.pen[t][i] > 0:
                ok = [j for j in range(n) if self.pen[t][j] == 0]
                if ok:
                    i = min(ok, key=lambda j: load[j] - self.targets[j][CR])
            assign[t] = i
            load[i] += self.vecs[t][CR]
        return assign

    def _build(self, assign):
        n = self.n
        vec = [[0.0] * K for _ in range(n)]
        fl = [dict() for _ in range(n)]
        pens = [0.0] * n
        for t, i in enumerate(assign):
            v = self.vecs[t]
            for k in range(K):
                vec[i][k] += v[k]
            f = self.floor[t]
            fl[i][f] = fl[i].get(f, 0) + 1
            pens[i] += self.pen[t][i]
        terms = [self.term(i, vec[i], len(fl[i]), pens[i]) for i in range(n)]
        return vec, fl, pens, terms

    @staticmethod
    def _nf_after(cnt: dict, rem, add) -> int:
        n = len(cnt)
        if rem == add:
            return n
        if rem is not None and cnt.get(rem, 0) == 1:
            n -= 1
        if add is not None and cnt.get(add, 0) == 0:
            n += 1
        return n

    def _anneal(self, assign, deadline: float):
        rng, n = self.rng, self.n
        self.hs = 1.0
        vec, fl, pens, terms = self._build(assign)
        cur = sum(terms)
        best, best_assign = cur, assign[:]
        free = self.free
        if n < 2 or not free:
            return best, best_assign
        start = time.perf_counter()
        span = max(deadline - start, 1e-3)
        T0, T1 = 20.0, 0.02
        temp = T0
        RELAX = 0.6  # first 60% of the run: hard rules are soft, so whole floors can migrate
        hs0 = min(1.0, 100.0 / self.hard)  # start: a violation costs ~100
        self.hs = hs0
        terms = [self.term(i, vec[i], len(fl[i]), pens[i]) for i in range(n)]
        cur = sum(terms)
        tracking = False
        it = 0
        while True:
            it += 1
            if it & 255 == 0:
                now = time.perf_counter()
                if now >= deadline:
                    break
                frac = (now - start) / span
                temp = T0 * (T1 / T0) ** frac
                hs = 1.0 if frac >= RELAX else hs0 ** (1 - frac / RELAX)
                if hs != self.hs:
                    self.hs = hs
                    terms = [self.term(i, vec[i], len(fl[i]), pens[i]) for i in range(n)]
                    cur = sum(terms)
                tracking = hs >= 1.0
            t = free[rng.randrange(len(free))]
            a = assign[t]
            va, ft = self.vecs[t], self.floor[t]
            r = rng.random()
            if r < 0.06:
                # block move: all of a's movable rooms on floor ft -> b. Lets a whole
                # floor change hands in one step (frees a floor for the 2-floor rule).
                block = [x for x in free if assign[x] == a and self.floor[x] == ft]
                b = rng.randrange(n - 1)
                if b >= a:
                    b += 1
                na, nb = vec[a][:], vec[b][:]
                pa, pb = pens[a], pens[b]
                for x in block:
                    vx = self.vecs[x]
                    for k in range(K):
                        na[k] -= vx[k]
                        nb[k] += vx[k]
                    pa -= self.pen[x][a]
                    pb += self.pen[x][b]
                m = len(block)
                nfa = len(fl[a]) - (1 if fl[a][ft] == m else 0)
                nfb = len(fl[b]) + (0 if ft in fl[b] else 1)
                ta = self.term(a, na, nfa, pa)
                tb = self.term(b, nb, nfb, pb)
                delta = ta + tb - terms[a] - terms[b]
                if delta <= 0 or rng.random() < math.exp(-delta / temp):
                    for x in block:
                        assign[x] = b
                    vec[a], vec[b] = na, nb
                    fl[a][ft] -= m
                    if fl[a][ft] == 0:
                        del fl[a][ft]
                    fl[b][ft] = fl[b].get(ft, 0) + m
                    pens[a], pens[b] = pa, pb
                    terms[a], terms[b] = ta, tb
                    cur += delta
            elif r < 0.53:
                # move t: a -> b
                b = rng.randrange(n - 1)
                if b >= a:
                    b += 1
                vb = self.vecs[t]
                na = [vec[a][k] - va[k] for k in range(K)]
                nb = [vec[b][k] + vb[k] for k in range(K)]
                ta = self.term(a, na, self._nf_after(fl[a], ft, None), pens[a] - self.pen[t][a])
                tb = self.term(b, nb, self._nf_after(fl[b], None, ft), pens[b] + self.pen[t][b])
                delta = ta + tb - terms[a] - terms[b]
                if delta <= 0 or rng.random() < math.exp(-delta / temp):
                    assign[t] = b
                    vec[a], vec[b] = na, nb
                    fl[a][ft] -= 1
                    if fl[a][ft] == 0:
                        del fl[a][ft]
                    fl[b][ft] = fl[b].get(ft, 0) + 1
                    pens[a] -= self.pen[t][a]
                    pens[b] += self.pen[t][b]
                    terms[a], terms[b] = ta, tb
                    cur += delta
            else:
                # swap t (in a) with u (in b)
                u = free[rng.randrange(len(free))]
                b = assign[u]
                if b == a:
                    continue
                vu, fu = self.vecs[u], self.floor[u]
                na = [vec[a][k] - va[k] + vu[k] for k in range(K)]
                nb = [vec[b][k] - vu[k] + va[k] for k in range(K)]
                pa = pens[a] - self.pen[t][a] + self.pen[u][a]
                pb = pens[b] - self.pen[u][b] + self.pen[t][b]
                ta = self.term(a, na, self._nf_after(fl[a], ft, fu), pa)
                tb = self.term(b, nb, self._nf_after(fl[b], fu, ft), pb)
                delta = ta + tb - terms[a] - terms[b]
                if delta <= 0 or rng.random() < math.exp(-delta / temp):
                    assign[t], assign[u] = b, a
                    vec[a], vec[b] = na, nb
                    for cnt, rem, add in ((fl[a], ft, fu), (fl[b], fu, ft)):
                        if rem != add:
                            cnt[rem] -= 1
                            if cnt[rem] == 0:
                                del cnt[rem]
                            cnt[add] = cnt.get(add, 0) + 1
                    pens[a], pens[b] = pa, pb
                    terms[a], terms[b] = ta, tb
                    cur += delta
            if tracking and cur < best - 1e-9:
                best, best_assign = cur, assign[:]
        self.hs = 1.0
        final = sum(self._build(assign)[3])
        if final < best:
            best, best_assign = final, assign[:]
        return best, best_assign

    # ---- public -----------------------------------------------------------
    def solve(self) -> Plan:
        scfg = self.cfg["solver"]
        restarts = max(1, int(scfg["restarts"]))
        per = float(scfg["time_limit_s"]) / restarts
        best, best_assign = math.inf, None
        if not self.tasks:
            best_assign, best = [], 0.0
        for r in range(restarts if self.tasks else 0):
            order = list(range(self.n))
            if r:
                self.rng.shuffle(order)
            assign = self._init_state(order)
            cost, assign = self._anneal(assign, time.perf_counter() + per)
            if cost < best:
                best, best_assign = cost, assign
        return self._plan(best_assign, best)

    def _plan(self, assign, cost) -> Plan:
        routes: dict[str, list[Task]] = {s.id: [] for s in self.staff}
        for t, i in enumerate(assign):
            routes[self.staff[i].id].append(self.tasks[t])
        for r in routes.values():
            r.sort(key=lambda t: t.route_key)
        metrics, targets = {}, {}
        for i, s in enumerate(self.staff):
            m = {k: 0.0 for k in METRICS}
            for t in routes[s.id]:
                for k, v in zip(METRICS, task_vector(t)):
                    m[k] += v
            m["floors"] = len({t.room.floor for t in routes[s.id]})
            metrics[s.id] = m
            targets[s.id] = dict(zip(METRICS, self.fair[i]))
        warnings = list(self.warnings)
        vip_from = int(self.cfg["rules"]["vip_skill_from_level"])
        for i, s in enumerate(self.staff):
            m = metrics[s.id]
            if m["floors"] > self.maxf[i]:
                warnings.append(f"{s.name}: {int(m['floors'])} floors (max {self.maxf[i]}).")
            if not s.fixed:
                pinned = sum(t.credits for t in routes[s.id] if t.locked_to)
                share = self.fair[i][CR]
                if pinned > share + 0.5:
                    warnings.append(
                        f"{s.name}: pinned rooms alone are {pinned:g} credits, above the fair "
                        f"share of {share:.1f} — others get less."
                    )
            load = m[METRICS[self.load_k]]
            if load > self.shift[i] + 1e-9:
                unit = "credits" if self.load_k == CR else "min"
                warnings.append(
                    f"{s.name}: {load:g} {unit} planned vs quota {self.shift[i]:g} — understaffed?"
                )
            for t in routes[s.id]:
                if s.floors and t.room.floor not in s.floors and not t.locked_to:
                    warnings.append(f"{s.name}: room {t.room.number} outside allowed floors.")
                if (
                    not t.locked_to
                    and t.vip >= vip_from
                    and "vip" not in s.skills
                    and any("vip" in x.skills for x in self.staff)
                    and self.cfg["rules"]["require_vip_skill"]
                ):
                    warnings.append(f"{s.name}: VIP{t.vip} room {t.room.number} without VIP skill.")
        return Plan(self.staff, self.tasks, routes, metrics, targets, cost, warnings,
                    self.balance, self.adjust)


def solve(tasks: list[Task], staff: list[Attendant], cfg: dict, warnings=(), balances=None) -> Plan:
    plan = Solver(tasks, staff, cfg, balances).solve()
    plan.warnings[:0] = list(warnings)
    return plan
