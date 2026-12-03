/* hkplan engine — JavaScript port of status.py, io.py (validation + pins),
 * solver.py and report.py, used by the standalone single-file app.
 * Keep in sync with the Python package; tests/test_engine_parity.py checks it.
 * No guest data: only room numbers, status codes, night counters, service level.
 */
"use strict";
const HKEngine = (() => {
  const METRICS = ["suites", "rooms", "full", "stayover", "linen", "vip", "minutes", "credits"];
  const K = METRICS.length, MIN = 6, CR = 7;
  const UNITS = { minutes: "minutes_unit", credits: "credits_unit" };
  const SPLIT = /[\s+|,;]+/;
  const TRUE = new Set(["1", "true", "yes", "y", "oui", "x"]);
  const STATUS_COLUMNS = new Set(["room", "status", "night", "vip", "assign_to"]);
  const STAFF_COLUMNS = new Set(["id", "name", "capacity", "skills", "max_floors", "floors"]);
  const PIN_COLUMNS = new Set(["attendant", "rooms", "fixed"]);

  class InputError extends Error {}
  const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);
  // Same as Python's round(x, d): decided on the exact binary value, exact ties to even.
  // (toFixed rounds exact ties up: 40.25 -> 40.3, where Python gives 40.2.)
  const rnd = (x, d) => {
    x = Number(x);
    if (!Number.isFinite(x)) return x;
    const [ip, fp] = Math.abs(x).toFixed(Math.min(100, d + 80)).split("."); // exact decimal expansion
    const keep = fp.slice(0, d), rest = fp.slice(d);
    let up;
    if (rest[0] !== "5") up = rest[0] > "5";
    else up = /[1-9]/.test(rest.slice(1)) || +(keep.slice(-1) || ip.slice(-1)) % 2 === 1;
    let v = Number(ip + "." + (keep || "0"));
    if (up) v = Number((v + 10 ** -d).toFixed(d));
    return x < 0 ? -v : v;
  };
  const str = (v) => (v == null ? "" : String(v)).trim();
  const cmp = (a, b) => { for (let i = 0; i < a.length; i++) { if (a[i] < b[i]) return -1; if (a[i] > b[i]) return 1; } return 0; };
  const sortKey = (r) => { const m = r.number.match(/\d+/); return [r.floor, m ? +m[0] : 0, r.number]; };
  const routeKey = (t) => {
    const f = t.flags;
    const prio = f.has("rush") || f.has("early_checkin") ? 0 : f.has("late_checkout") || f.has("dnd") ? 2 : 1;
    return [prio, ...sortKey(t.room)];
  };

  // ---------------------------------------------------------------- status
  function parseStatus(text, cfg) {
    const flags = new Set(); let night = null, vip = 0;
    for (const tok of str(text).toUpperCase().split(SPLIT).filter(Boolean)) {
      let m;
      if (has(cfg.status_codes, tok)) flags.add(cfg.status_codes[tok]);
      else if ((m = tok.match(/^N(\d{1,3})$/))) night = +m[1];
      else if ((m = tok.match(/^VIP(\d)$/))) vip = +m[1];
      else throw new InputError(`unknown status token '${tok}'`);
    }
    return { flags, night, vip };
  }

  function buildTask(room, status, cfg, night = null, vip = null, lockedTo = null) {
    const p = parseStatus(status, cfg);
    night = night ?? p.night; vip = vip ?? p.vip;
    const f = p.flags;
    if (f.has("out_of_order")) return null;
    let clean;
    if (f.has("departure") || f.has("vacant_dirty")) clean = "full";
    else if (f.has("stayover")) clean = "stayover";
    else if (f.has("arrival")) clean = "check";
    else return null;
    const rules = cfg.rules, mins = cfg.minutes, every = +rules.linen_every_nights;
    let linen = clean === "full" ? !!rules.linen_on_departure
      : clean === "stayover" ? !!(night && every && night % every === 0) : false;
    if (f.has("linen")) linen = true;
    if (f.has("no_linen") && clean === "stayover") linen = false;
    const mult = mins.vip_multiplier;
    vip = Math.max(0, Math.min(parseInt(vip, 10) || 0, mult.length - 1));
    let minutes = mins[clean][room.category] * room.size_factor;
    if (linen) minutes += mins.linen_extra;
    minutes *= mult[vip];
    const cr = cfg.credits, baseFull = cr.full[room.category];
    const factor = room.credits && baseFull ? room.credits / baseFull : room.size_factor;
    let credits = cr[clean][room.category] * factor;
    if (linen) credits += cr.linen_extra;
    credits += cr.vip_extra[Math.min(vip, cr.vip_extra.length - 1)];
    return { room, clean, linen, vip, flags: f, minutes: rnd(minutes, 1), credits: rnd(credits, 2),
             night, locked_to: lockedTo || null, raw_status: str(status) };
  }

  // ---------------------------------------------------------------- inputs
  function checkColumns(rows, allowed, required, what) {
    const cols = new Set();
    for (const r of rows) for (const k of Object.keys(r)) cols.add(k);
    const extra = [...cols].filter((c) => !allowed.has(c)).sort();
    if (extra.length) throw new InputError(`${what}: column(s) not allowed: ${extra.join(", ")}. (Guest data must never be imported.)`);
    const missing = [...required].filter((c) => !cols.has(c));
    if (rows.length && missing.length) throw new InputError(`${what}: missing column(s) ${missing.join(", ")}`);
  }
  const intOr = (v, d) => { v = str(v); if (!v) return d; if (!/^-?\d+$/.test(v)) throw new InputError(`not a whole number: '${v}'`); return +v; };
  const floatOr = (v, d) => { v = str(v); if (!v) return d; const n = Number(v); if (!Number.isFinite(n)) throw new InputError(`not a number: '${v}'`); return n; };
  const words = (v) => str(v).replace(/[;,]/g, " ").split(/\s+/).filter(Boolean);

  function loadInventory(list) {
    const rooms = {};
    for (const r of list) rooms[String(r.number)] = { number: String(r.number), floor: +r.floor, category: r.category,
      size_factor: r.size_factor ?? 1, section: r.section || "", credits: r.credits ?? null };
    return rooms;
  }

  function loadStaff(rows) {
    checkColumns(rows, STAFF_COLUMNS, ["id", "name"], "staff");
    const seen = new Set(), staff = [];
    for (const r of rows) {
      const id = str(r.id);
      if (!id) throw new InputError("staff: empty id");
      if (seen.has(id)) throw new InputError(`staff: duplicate id ${id}`);
      seen.add(id);
      staff.push({ id, name: str(r.name), capacity: floatOr(r.capacity, 1),
        skills: new Set(words(r.skills).map((s) => s.toLowerCase())),
        max_floors: intOr(r.max_floors, null), floors: words(r.floors).map((f) => intOr(f, null)), fixed: false });
    }
    if (!staff.length) throw new InputError("staff: at least one attendant required");
    return staff;
  }

  function loadTasks(rows, rooms, staff, cfg) {
    checkColumns(rows, STATUS_COLUMNS, ["room", "status"], "status");
    const ids = new Set(staff.map((s) => s.id)), errors = [], seen = new Set(), tasks = [];
    rows.forEach((r, i) => {
      const line = i + 2, num = str(r.room);
      if (!has(rooms, num)) return errors.push(`line ${line}: unknown room '${num}'`);
      if (seen.has(num)) return errors.push(`line ${line}: room ${num} listed twice`);
      seen.add(num);
      const lock = str(r.assign_to) || null;
      if (lock && !ids.has(lock)) return errors.push(`line ${line}: assign_to '${lock}' is not on today's staff list`);
      try {
        const t = buildTask(rooms[num], str(r.status), cfg, intOr(r.night, null), intOr(r.vip, null), lock);
        if (t) tasks.push(t);
      } catch (e) { errors.push(`line ${line}: room ${num}: ${e.message}`); }
    });
    if (errors.length) throw new InputError("status file errors:\n  " + errors.join("\n  "));
    return tasks;
  }

  function expandRooms(spec, rooms) {
    const out = [], all = Object.values(rooms);
    for (const tok of words(spec)) {
      const up = tok.toUpperCase();
      if (/^F\d+$/.test(up)) {
        const f = +up.slice(1), hit = all.filter((r) => r.floor === f).sort((a, b) => cmp(sortKey(a), sortKey(b)));
        if (!hit.length) throw new InputError(`pins: no rooms on floor ${f}`);
        out.push(...hit.map((r) => r.number));
      } else if (tok.includes("-")) {
        const [a, b] = tok.split("-", 2);
        if (!/^\d+$/.test(a) || !/^\d+$/.test(b) || +a > +b) throw new InputError(`pins: bad range '${tok}'`);
        const hit = Object.keys(rooms).filter((n) => /^\d+$/.test(n) && +a <= +n && +n <= +b).sort((x, y) => x - y);
        if (!hit.length) throw new InputError(`pins: range '${tok}' matches no room`);
        out.push(...hit);
      } else if (has(rooms, tok)) out.push(tok);
      else throw new InputError(`pins: unknown room '${tok}'`);
    }
    return out;
  }

  function applyPins(rows, rooms, staff, tasks) {
    checkColumns(rows, PIN_COLUMNS, ["attendant", "rooms"], "pins");
    const byId = Object.fromEntries(staff.map((s) => [s.id, s])), warnings = [], owner = {};
    rows.forEach((r, i) => {
      const sid = str(r.attendant), nums = expandRooms(str(r.rooms), rooms);
      if (!byId[sid]) { warnings.push(`Pins for ${sid} skipped: not on today's staff list.`); return; }
      if (TRUE.has(str(r.fixed).toLowerCase())) byId[sid].fixed = true;
      for (const n of nums) {
        if (has(owner, n) && owner[n] !== sid) throw new InputError(`pins line ${i + 2}: room ${n} already pinned to ${owner[n]}`);
        owner[n] = sid;
      }
    });
    const pinned = Object.fromEntries(staff.map((s) => [s.id, 0]));
    for (const t of tasks) {
      if (t.locked_to) { pinned[t.locked_to]++; continue; }
      if (has(owner, t.room.number)) { t.locked_to = owner[t.room.number]; pinned[t.locked_to]++; }
    }
    for (const s of staff) if (s.fixed && !pinned[s.id]) warnings.push(`${s.name}: fixed shift but none of the pinned rooms need cleaning today.`);
    return warnings;
  }

  // ---------------------------------------------------------------- solver
  const taskVector = (t) => {
    const suite = t.room.category === "suite";
    return [suite ? 1 : 0, suite ? 0 : 1, t.clean === "full" ? 1 : 0, t.clean === "stayover" ? 1 : 0,
            t.linen ? 1 : 0, t.vip, t.minutes, t.credits];
  };
  // seeded PRNG (mulberry32) so a plan is reproducible for a given seed
  const prng = (seed) => () => { seed |= 0; seed = (seed + 0x6d2b79f5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };

  class Solver {
    constructor(tasks, staff, cfg, balances = {}) {
      Object.assign(this, { tasks, staff, cfg, warnings: [] });
      const rules = cfg.rules, w = cfg.weights, n = staff.length;
      this.n = n;
      this.w = METRICS.map((m) => +w[m] / (+(w[UNITS[m]] ?? 1)) ** 2);
      this.hard = +w.hard; this.extraFloor = +w.extra_floor;
      const quota = +(rules.shift_credits || 0);
      if (quota > 0) { this.loadK = CR; this.overload = +w.overload_per_credit; this.base = quota; }
      else { this.loadK = MIN; this.overload = +w.overload_per_minute; this.base = +rules.shift_minutes; }
      this.vecs = tasks.map(taskVector);
      this.floor = tasks.map((t) => t.room.floor);
      const idx = Object.fromEntries(staff.map((s, i) => [s.id, i]));
      this.locked = tasks.map((t) => (t.locked_to ? idx[t.locked_to] : null));
      this.free = this.locked.map((l, i) => (l === null ? i : -1)).filter((i) => i >= 0);

      const fixedVec = staff.map(() => new Array(K).fill(0));
      this.locked.forEach((l, t) => { if (l !== null && staff[l].fixed) for (let k = 0; k < K; k++) fixedVec[l][k] += this.vecs[t][k]; });
      const flex = staff.map((s, i) => (s.fixed ? -1 : i)).filter((i) => i >= 0);
      if (!flex.length && this.free.length) throw new InputError("every attendant has a fixed shift, but some rooms are not pinned");
      const caps = staff.map((s) => Math.max(s.capacity, 0.01));
      const C = flex.reduce((a, i) => a + caps[i], 0) || 1;
      const pool = [...Array(K).keys()].map((k) => this.vecs.reduce((a, v) => a + v[k], 0) - fixedVec.reduce((a, f) => a + f[k], 0));
      this.targets = staff.map((s, i) => (s.fixed ? fixedVec[i] : pool.map((p) => (p * caps[i]) / C)));
      this.fair = this.targets.map((r) => r.slice());
      this.applyBalances(balances || {}, caps);
      this.maxf = staff.map((s) => s.max_floors || +rules.max_floors_per_attendant);
      this.shift = staff.map((s) => this.base * s.capacity);

      const vipFrom = +rules.vip_skill_from_level;
      const anyVip = staff.some((s) => s.skills.has("vip"));
      const needVip = !!rules.require_vip_skill && anyVip;
      if (rules.require_vip_skill && !anyVip && tasks.some((t) => t.vip >= vipFrom))
        this.warnings.push(`No attendant has the 'vip' skill: level ${vipFrom}+ rooms are spread without it.`);
      this.pen = tasks.map((t, ti) => {
        if (this.locked[ti] !== null) return new Array(n).fill(0);
        return staff.map((s) => {
          let p = 0;
          if (s.floors.length && !s.floors.includes(t.room.floor)) p += this.hard;
          if (needVip && t.vip >= vipFrom && !s.skills.has("vip")) p += this.hard;
          if (s.fixed) p += this.hard;
          return p;
        });
      });
      this.rand = prng(+cfg.solver.seed || 42);
      this.hs = 1;
    }

    // Rolling fairness (see solver.py _apply_balances): capped, capacity-scaled, zero-sum.
    applyBalances(balances, caps) {
      const fc = this.cfg.fairness || {}, carry = +(fc.carry || 0);
      this.balance = Object.fromEntries(this.staff.map((s) => [s.id, {}]));
      this.adjust = Object.fromEntries(this.staff.map((s) => [s.id, {}]));
      const flex = this.staff.map((s, i) => (s.fixed ? -1 : i)).filter((i) => i >= 0);
      if (!(carry > 0) || flex.length < 2 || typeof balances !== "object") return;
      for (const [m, cap] of Object.entries(fc.max_daily || {})) {
        const k = METRICS.indexOf(m); if (k < 0) continue;
        const raw = {};
        for (const i of flex) {
          let b = Number(((balances[this.staff[i].id] || {})[m]) || 0);
          if (!Number.isFinite(b)) b = 0;
          this.balance[this.staff[i].id][m] = b;
          const lim = +cap * caps[i];
          raw[i] = Math.max(-lim, Math.min(lim, -carry * b));
        }
        const mean = flex.reduce((a, i) => a + raw[i], 0) / flex.reduce((a, i) => a + caps[i], 0);
        for (const i of flex) {
          const a = raw[i] - caps[i] * mean;
          this.targets[i][k] = Math.max(0, this.targets[i][k] + a);
          this.adjust[this.staff[i].id][m] = a;
        }
      }
    }

    term(i, vec, nf, pen) {
      const tg = this.targets[i], w = this.w; let c = 0;
      for (let k = 0; k < K; k++) { const d = vec[k] - tg[k]; c += w[k] * d * d; }
      if (nf > this.maxf[i]) c += this.hard * this.hs * (nf - this.maxf[i]);
      if (nf > 1) c += this.extraFloor * (nf - 1);
      const over = vec[this.loadK] - this.shift[i];
      if (over > 0) c += this.overload * over;
      return c + pen * this.hs;
    }

    initState(order) {
      const n = this.n, assign = new Array(this.tasks.length).fill(-1), load = new Array(n).fill(0);
      this.locked.forEach((l, t) => { if (l !== null) { assign[t] = l; load[l] += this.vecs[t][CR]; } });
      const sweep = [...this.free].sort((a, b) => cmp(sortKey(this.tasks[a].room), sortKey(this.tasks[b].room)));
      let pos = 0;
      for (const t of sweep) {
        while (pos < n - 1 && load[order[pos]] >= this.targets[order[pos]][CR]) pos++;
        let i = order[pos];
        if (this.pen[t][i] > 0) {
          const ok = [...Array(n).keys()].filter((j) => this.pen[t][j] === 0);
          if (ok.length) i = ok.reduce((b, j) => (load[j] - this.targets[j][CR] < load[b] - this.targets[b][CR] ? j : b));
        }
        assign[t] = i; load[i] += this.vecs[t][CR];
      }
      return assign;
    }

    build(assign) {
      const n = this.n, vec = [...Array(n)].map(() => new Array(K).fill(0)), fl = [...Array(n)].map(() => new Map()), pens = new Array(n).fill(0);
      assign.forEach((i, t) => {
        const v = this.vecs[t]; for (let k = 0; k < K; k++) vec[i][k] += v[k];
        fl[i].set(this.floor[t], (fl[i].get(this.floor[t]) || 0) + 1); pens[i] += this.pen[t][i];
      });
      return { vec, fl, pens, terms: vec.map((v, i) => this.term(i, v, fl[i].size, pens[i])) };
    }

    static nfAfter(cnt, rem, add) {
      let n = cnt.size; if (rem === add) return n;
      if (rem !== null && cnt.get(rem) === 1) n--;
      if (add !== null && !cnt.get(add)) n++;
      return n;
    }
    static bump(cnt, f, d) { const v = (cnt.get(f) || 0) + d; if (v) cnt.set(f, v); else cnt.delete(f); }

    async anneal(assign, ms) {
      const rand = this.rand, n = this.n, free = this.free;
      this.hs = 1;
      let { vec, fl, pens, terms } = this.build(assign);
      let best = terms.reduce((a, b) => a + b, 0), bestAssign = assign.slice();
      if (n < 2 || !free.length) return [best, bestAssign];
      const T0 = 20, T1 = 0.02, RELAX = 0.6, hs0 = Math.min(1, 100 / this.hard);
      const start = performance.now(), end = start + ms;
      let temp = T0, tracking = false, lastYield = start;
      this.hs = hs0;
      terms = vec.map((v, i) => this.term(i, v, fl[i].size, pens[i]));
      let cur = terms.reduce((a, b) => a + b, 0);
      const accept = (d) => d <= 0 || rand() < Math.exp(-d / temp);
      for (let it = 1; ; it++) {
        if ((it & 1023) === 0) {
          const now = performance.now();
          if (now >= end) break;
          if (now - lastYield > 40) { await new Promise((r) => setTimeout(r, 0)); lastYield = performance.now(); }
          const frac = (now - start) / ms;
          temp = T0 * (T1 / T0) ** frac;
          const hs = frac >= RELAX ? 1 : hs0 ** (1 - frac / RELAX);
          if (hs !== this.hs) { this.hs = hs; terms = vec.map((v, i) => this.term(i, v, fl[i].size, pens[i])); cur = terms.reduce((a, b) => a + b, 0); }
          tracking = hs >= 1;
        }
        const t = free[Math.floor(rand() * free.length)], a = assign[t], va = this.vecs[t], ft = this.floor[t], r = rand();
        let b = Math.floor(rand() * (n - 1)); if (b >= a) b++;
        if (r < 0.06) { // block move: a's movable rooms on floor ft -> b
          const block = free.filter((x) => assign[x] === a && this.floor[x] === ft);
          const na = vec[a].slice(), nb = vec[b].slice(); let pa = pens[a], pb = pens[b];
          for (const x of block) { const vx = this.vecs[x]; for (let k = 0; k < K; k++) { na[k] -= vx[k]; nb[k] += vx[k]; } pa -= this.pen[x][a]; pb += this.pen[x][b]; }
          const m = block.length;
          const ta = this.term(a, na, fl[a].size - (fl[a].get(ft) === m ? 1 : 0), pa);
          const tb = this.term(b, nb, fl[b].size + (fl[b].has(ft) ? 0 : 1), pb);
          const d = ta + tb - terms[a] - terms[b];
          if (accept(d)) {
            for (const x of block) assign[x] = b;
            vec[a] = na; vec[b] = nb; Solver.bump(fl[a], ft, -m); Solver.bump(fl[b], ft, m);
            pens[a] = pa; pens[b] = pb; terms[a] = ta; terms[b] = tb; cur += d;
          }
        } else if (r < 0.53) { // move one room
          const na = vec[a].slice(), nb = vec[b].slice();
          for (let k = 0; k < K; k++) { na[k] -= va[k]; nb[k] += va[k]; }
          const pa = pens[a] - this.pen[t][a], pb = pens[b] + this.pen[t][b];
          const ta = this.term(a, na, Solver.nfAfter(fl[a], ft, null), pa);
          const tb = this.term(b, nb, Solver.nfAfter(fl[b], null, ft), pb);
          const d = ta + tb - terms[a] - terms[b];
          if (accept(d)) {
            assign[t] = b; vec[a] = na; vec[b] = nb; Solver.bump(fl[a], ft, -1); Solver.bump(fl[b], ft, 1);
            pens[a] = pa; pens[b] = pb; terms[a] = ta; terms[b] = tb; cur += d;
          }
        } else { // swap two rooms
          const u = free[Math.floor(rand() * free.length)], bb = assign[u];
          if (bb === a) continue;
          const vu = this.vecs[u], fu = this.floor[u], na = vec[a].slice(), nb = vec[bb].slice();
          for (let k = 0; k < K; k++) { na[k] += vu[k] - va[k]; nb[k] += va[k] - vu[k]; }
          const pa = pens[a] - this.pen[t][a] + this.pen[u][a], pb = pens[bb] - this.pen[u][bb] + this.pen[t][bb];
          const ta = this.term(a, na, Solver.nfAfter(fl[a], ft, fu), pa);
          const tb = this.term(bb, nb, Solver.nfAfter(fl[bb], fu, ft), pb);
          const d = ta + tb - terms[a] - terms[bb];
          if (accept(d)) {
            assign[t] = bb; assign[u] = a; vec[a] = na; vec[bb] = nb;
            if (ft !== fu) { Solver.bump(fl[a], ft, -1); Solver.bump(fl[a], fu, 1); Solver.bump(fl[bb], fu, -1); Solver.bump(fl[bb], ft, 1); }
            pens[a] = pa; pens[bb] = pb; terms[a] = ta; terms[bb] = tb; cur += d;
          }
        }
        if (tracking && cur < best - 1e-9) { best = cur; bestAssign = assign.slice(); }
      }
      this.hs = 1;
      const fin = this.build(assign).terms.reduce((x, y) => x + y, 0);
      if (fin < best) { best = fin; bestAssign = assign.slice(); }
      return [best, bestAssign];
    }

    async solve() {
      const restarts = Math.max(1, +this.cfg.solver.restarts || 1);
      const per = (+this.cfg.solver.time_limit_s * 1000) / restarts;
      let best = Infinity, bestAssign = [];
      if (!this.tasks.length) best = 0;
      for (let r = 0; this.tasks.length && r < restarts; r++) {
        const order = [...Array(this.n).keys()];
        if (r) for (let i = order.length - 1; i > 0; i--) { const j = Math.floor(this.rand() * (i + 1)); [order[i], order[j]] = [order[j], order[i]]; }
        const [cost, assign] = await this.anneal(this.initState(order), per);
        if (cost < best) { best = cost; bestAssign = assign; }
      }
      return this.plan(bestAssign, best);
    }

    plan(assign, cost) {
      const routes = Object.fromEntries(this.staff.map((s) => [s.id, []]));
      assign.forEach((i, t) => routes[this.staff[i].id].push(this.tasks[t]));
      for (const r of Object.values(routes)) r.sort((x, y) => cmp(routeKey(x), routeKey(y)));
      const metrics = {}, targets = {}, warnings = [...this.warnings];
      const vipFrom = +this.cfg.rules.vip_skill_from_level;
      const anyVip = this.staff.some((x) => x.skills.has("vip"));
      this.staff.forEach((s, i) => {
        const m = Object.fromEntries(METRICS.map((k) => [k, 0]));
        for (const t of routes[s.id]) taskVector(t).forEach((v, k) => (m[METRICS[k]] += v));
        m.floors = new Set(routes[s.id].map((t) => t.room.floor)).size;
        metrics[s.id] = m;
        targets[s.id] = Object.fromEntries(METRICS.map((k, j) => [k, this.fair[i][j]]));
        if (m.floors > this.maxf[i]) warnings.push(`${s.name}: ${m.floors} floors (max ${this.maxf[i]}).`);
        if (!s.fixed) {
          const pinned = routes[s.id].filter((t) => t.locked_to).reduce((a, t) => a + t.credits, 0), share = this.fair[i][CR];
          if (pinned > share + 0.5) warnings.push(`${s.name}: pinned rooms alone are ${rnd(pinned, 2)} credits, above the fair share of ${share.toFixed(1)} — others get less.`);
        }
        const load = m[METRICS[this.loadK]];
        if (load > this.shift[i] + 1e-9) warnings.push(`${s.name}: ${rnd(load, 2)} ${this.loadK === CR ? "credits" : "min"} planned vs quota ${rnd(this.shift[i], 2)} — understaffed?`);
        for (const t of routes[s.id]) {
          if (s.floors.length && !s.floors.includes(t.room.floor) && !t.locked_to) warnings.push(`${s.name}: room ${t.room.number} outside allowed floors.`);
          if (!t.locked_to && t.vip >= vipFrom && !s.skills.has("vip") && anyVip && this.cfg.rules.require_vip_skill)
            warnings.push(`${s.name}: VIP${t.vip} room ${t.room.number} without VIP skill.`);
        }
      });
      return { staff: this.staff, tasks: this.tasks, assignment: routes, metrics, targets, cost, warnings,
               balance: this.balance, adjust: this.adjust };
    }
  }

  // ---------------------------------------------------------------- reports
  const esc = (x) => String(x).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#x27;" }[c]));
  const fmt = (v) => String(rnd(v, 2));

  function toHtml(plan, cfg, date, R) {
    const lang = cfg.hotel.language || "en";
    const L = R.labels[lang] || R.labels.en, F = R.flags[lang] || R.flags.en, hotel = esc(cfg.hotel.name);
    const pages = [summaryPage(plan, L, hotel, date)];
    for (const s of plan.staff) {
      const route = plan.assignment[s.id], m = plan.metrics[s.id];
      const floors = [...new Set(route.map((t) => t.room.floor))].sort((a, b) => a - b);
      const kpis = ["credits", "rooms", "suites", "full", "stayover", "linen", "minutes"]
        .map((k) => `<div class="kpi"><b>${fmt(m[k])}</b><span>${L[k]}</span></div>`).join("");
      let prev = null;
      const rows = route.map((t, n) => {
        const flags = ["rush", "early_checkin", "arrival", "late_checkout", "dnd", "no_linen"].filter((f) => t.flags.has(f)).map((f) => F[f]);
        if (t.locked_to) flags.push(L.pinned);
        if (t.clean === "stayover" && t.night) flags.unshift(lang === "fr" ? `${t.night}ᵉ ${L.night}` : `${L.night} ${t.night}`);
        const cls = [];
        if (routeKey(t)[0] === 0) cls.push("prio");
        if (prev !== null && t.room.floor !== prev) cls.push("floorbreak");
        prev = t.room.floor;
        return `<tr class="${cls.join(" ")}"><td class="num">${n + 1}</td><td><b>${esc(t.room.number)}</b></td>` +
          `<td class="num">${t.room.floor}</td><td>${t.room.category === "suite" ? L.suite : L.room_t}</td>` +
          `<td>${L["t_" + t.clean]}</td><td>${t.linen ? "✔" : ""}</td><td class="vip">${"★".repeat(t.vip)}</td>` +
          `<td>${esc(flags.join(", "))}</td><td class="num">${t.credits}</td><td class="num">${fmt(t.minutes)}</td>` +
          `<td class="box"></td><td class="box"></td><td class="box"></td></tr>`;
      }).join("");
      pages.push(`
<section class="page">
  <header>
    <div><h1>${esc(s.name)}</h1><h2>${L.sheet} · ${hotel}</h2></div>
    <div class="meta">${esc(date)}<br>${L.floors}: <b>${floors.join(", ") || "—"}</b></div>
  </header>
  <div class="kpis">${kpis}</div>
  <table>
    <thead><tr><th class="num">${L.order}</th><th>${L.room}</th><th class="num">${L.floor}</th>
    <th>${L.type}</th><th>${L.task}</th><th>${L.linen}</th><th>VIP</th><th>${L.flags}</th>
    <th class="num">${L.credits}</th><th class="num">${L.minutes}</th><th>${L.start}</th><th>${L.end}</th><th>${L.ok}</th></tr></thead>
    <tbody>${rows}</tbody>
  </table>
  <div class="remarks">${L.remarks}</div>
  <div class="sign">${L.signature}: ____________________</div>
</section>`);
    }
    return `<!DOCTYPE html><html lang="${lang}"><head><meta charset="utf-8"><title>${hotel} — ${esc(date)}</title><style>${R.css}</style></head><body>${pages.join("")}</body></html>`;
  }

  function summaryPage(plan, L, hotel, date) {
    const cols = ["floors", "credits", "rooms", "suites", "full", "stayover", "linen", "vip", "minutes"];
    const showBal = Object.values(plan.balance || {}).some((b) => Object.values(b).some((v) => Math.abs(v) > 1e-9));
    const head = cols.map((c) => `<th class="num">${L[c]}</th>`).join("") + (showBal ? `<th class="num">${L.balance}</th>` : "");
    const body = plan.staff.map((s) => {
      const m = plan.metrics[s.id], tg = plan.targets[s.id];
      const cells = cols.map((c) => (c === "floors" ? `<td class="num">${m[c]}</td>`
        : `<td class="num">${fmt(m[c])} <span class="small">(${fmt(rnd(tg[c], 1))})</span></td>`)).join("");
      const b = ((plan.balance || {})[s.id] || {}).credits;
      const balCell = showBal ? `<td class="num">${b === undefined ? "—" : (b >= 0 ? "+" : "") + b.toFixed(1)}</td>` : "";
      const tag = s.fixed ? ` · ${L.fixed}` : "";
      return `<tr><td>${esc(s.name)} <span class='small'>${esc(s.id)}${tag}</span></td>${cells}${balCell}</tr>`;
    });
    const tot = cols.slice(1).map((c) => `<td class="num"><b>${fmt(plan.staff.reduce((a, s) => a + plan.metrics[s.id][c], 0))}</b></td>`).join("");
    body.push(`<tr><td><b>${L.total}</b></td><td></td>${tot}${showBal ? "<td></td>" : ""}</tr>`);
    const warn = plan.warnings.length
      ? `<div class="warn"><b>${L.warnings}</b><ul>${plan.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul></div>`
      : `<div class="ok">${L.nowarn}</div>`;
    return `
<section class="page">
  <header><div><h1>${L.summary}</h1><h2>${hotel}</h2></div><div class="meta">${esc(date)}</div></header>
  <table><thead><tr><th>${L.attendant}</th>${head}</tr></thead><tbody>${body.join("")}</tbody></table>
  <p class="small">( ) = ${L.fair}</p>
  ${warn}
</section>`;
  }

  function toCsv(plan) {
    const q = (v) => { v = String(v); return /[",\n\r]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v; };
    const lines = [["attendant_id", "attendant", "order", "room", "floor", "category", "task", "linen", "vip", "flags", "credits", "minutes", "pinned", "status"]];
    for (const s of plan.staff) plan.assignment[s.id].forEach((t, n) => lines.push([s.id, s.name, n + 1, t.room.number, t.room.floor,
      t.room.category, t.clean, +t.linen, t.vip, [...t.flags].sort().join(" "), t.credits, t.minutes, t.locked_to ? 1 : 0, t.raw_status]));
    return lines.map((l) => l.map(q).join(",")).join("\r\n") + "\r\n";
  }

  function toDict(plan, date) {
    return {
      date, cost: rnd(plan.cost, 3), warnings: plan.warnings,
      attendants: plan.staff.map((s) => ({
        id: s.id, name: s.name, fixed_shift: s.fixed,
        metrics: Object.fromEntries(Object.entries(plan.metrics[s.id]).map(([k, v]) => [k, rnd(v, 1)])),
        fair_share: Object.fromEntries(METRICS.map((k) => [k, rnd(plan.targets[s.id][k], 2)])),
        balance: Object.fromEntries(Object.entries(plan.balance[s.id] || {}).map(([k, v]) => [k, rnd(v, 2)])),
        adjust: Object.fromEntries(Object.entries(plan.adjust[s.id] || {}).map(([k, v]) => [k, rnd(v, 2)])),
        rooms: plan.assignment[s.id].map((t, n) => ({ order: n + 1, room: t.room.number, floor: t.room.floor, category: t.room.category,
          task: t.clean, linen: t.linen, vip: t.vip, flags: [...t.flags].sort(), credits: t.credits, pinned: !!t.locked_to, minutes: t.minutes })),
      })),
    };
  }

  // ---------------------------------------------------------------- entry point (same as POST /plan?format=bundle)
  async function planBundle(embed, body) {
    const cfg = JSON.parse(JSON.stringify(embed.config));
    const rooms = loadInventory(embed.inventory);
    const staff = loadStaff(body.staff || []);
    const tasks = loadTasks(body.statuses || [], rooms, staff, cfg);
    const pinWarnings = applyPins(body.pins || [], rooms, staff, tasks);
    const plan = await new Solver(tasks, staff, cfg, body.balances || {}).solve();
    plan.warnings.unshift(...pinWarnings);
    const date = String(body.date || new Date().toISOString().slice(0, 10));
    return { plan: toDict(plan, date), html: toHtml(plan, cfg, date, embed.report), csv: toCsv(plan) };
  }

  return { InputError, parseStatus, buildTask, loadInventory, loadStaff, loadTasks, expandRooms, applyPins, Solver, planBundle, toHtml, toCsv, toDict };
})();
if (typeof module !== "undefined") module.exports = HKEngine;
