"""Model Predictive Control of drip irrigation as a mixed-integer linear program.

Every morning the controller plans the next ``H`` days for all zones at once
and applies only today's decision (receding horizon).  For zone z and day k:

    D[z,k] = D[z,k-1] + G[z,k] + ETc[z,k] - Pe[k] - I[z,k] + DP[z,k]

* ``D``  root-zone depletion at the end of day k (>= 0)       [mm]
* ``G``  depletion inherited from the subsoil as roots grow   [mm]
* ``I``  net irrigation reaching the root zone                [mm]
* ``DP`` water pushed below the root zone (>= 0)              [mm]

Constraints: farm pump/delivery capacity per day (m3), minimum and maximum
net depth per irrigation event (binary on/off variable), no irrigation on
days without delivery.  Objective: gross water + deep percolation penalty +
start-up cost + transpiration-loss penalty for depletion beyond the readily
available water + terminal cost.  The stress penalty per mm of extra
depletion equals the transpiration it removes (FAO-56 Eq. 84 slope) times a
value-of-transpiration weight, so the trade-off has a physical meaning.

Solved with HiGHS through ``scipy.optimize.milp``.  If the solver returns no
plan, a simple rule irrigates the zones that would pass their stress limit.
"""
from __future__ import annotations

import time
import warnings
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import csc_array

from ..agro.water_balance import effective_rain
from .base import Decision, DecisionContext, Strategy, allocate_capacity
from .rules import LAST_IRRIGATION_BEFORE_HARVEST

N_VARS = 6  # per zone-day: I, y, D, DP, S, U
I_, Y_, D_, DP_, S_, U_ = range(N_VARS)
N_ROWS = 5  # per zone-day: water balance, stress slack, over-TAW slack, on/off maximum, on/off minimum
BALANCE, STRESS, OVER_TAW, ON_MAX, ON_MIN = range(N_ROWS)


@dataclass
class MPCWeights:
    water: float = 1.0  # per mm of gross water
    percolation: float = 2.0  # per mm of deep percolation
    switch: float = 2.0  # per irrigation event (valve opening, labour, energy)
    stress_value: float = 25.0  # value of 1 mm transpiration in "mm of water"
    over_taw: float = 60.0
    terminal: float = 1.2
    safety_sd: float = 0.5  # plan from mean + 0.5 sd of the EnKF depletion
    raw_margin: float = 0.05  # buffer below RAW, fraction of TAW
    min_net: float = 3.0
    max_net: float = 20.0
    leach_trigger_ece: float = 5.5  # dS/m (~70 % of the cotton threshold 7.7); leaching mode on
    leach_fraction: float = 0.20  # required DP / I on every irrigation day in leaching mode
    leach_release_ece: float = 4.5  # leaching mode switches off below this (hysteresis)
    leach_target_frac: float = 0.10  # in leaching mode keep depletion below this fraction of TAW
    integer_days: int = 3  # on/off binaries for the first days; later days use the LP relaxation
    lookahead_days: int = 45  # seasonal look-ahead with climatological ET0 beyond the forecast horizon
    climatology_margin: float = 1.05
    terminal_deficit: float = 4.0  # terminal weight when a capacity shortfall lies ahead
    time_limit: float = 1.0
    mip_gap: float = 0.01
    # HiGHS starts every MILP with this heuristic, about half of each solve here.  False is twice as fast, but
    # ~0.3 % of the solves then return another plan (as good, within mip_gap), so results shift slightly.
    feasibility_jump: bool = True


@lru_cache(maxsize=128)
def constraint_matrix(areas: tuple, h: int, leach_zones: tuple, eff: float, min_net: float, max_net: float,
                      leach_fraction: float) -> csc_array:
    """Left-hand side of the constraints for zones of the given areas [ha] over ``h`` days.

    Columns: the variables of zone 0 day 0, zone 0 day 1, ..., then the terminal T of each zone.  Rows: N_ROWS
    per zone-day in the same order, farm capacity per day, terminal storage per zone, leaching per leaching
    zone and day.  Only the right-hand sides change from day to day, so the matrix is built once and reused
    until a zone enters or leaves leaching mode.
    """
    nz = len(areas)
    zone_day = np.arange(nz * h).reshape(nz, h)
    var = [zone_day * N_VARS + v for v in range(N_VARS)]  # column numbers, zone x day
    row = [zone_day * N_ROWS + r for r in range(N_ROWS)]
    terminal = nz * h * N_VARS + np.arange(nz)
    capacity_row = nz * h * N_ROWS + np.arange(h)
    terminal_row = nz * h * N_ROWS + h + np.arange(nz)
    leach_row = nz * h * N_ROWS + h + nz + np.arange(len(leach_zones) * h).reshape(-1, h)
    leach = list(leach_zones)
    entries = [
        # D[k] - D[k-1] + I - DP = growth + ETc - Pe
        (row[BALANCE], var[D_], 1.0), (row[BALANCE][:, 1:], var[D_][:, :-1], -1.0),
        (row[BALANCE], var[I_], 1.0), (row[BALANCE], var[DP_], -1.0),
        (row[STRESS], var[S_], 1.0), (row[STRESS], var[D_], -1.0),
        (row[OVER_TAW], var[U_], 1.0), (row[OVER_TAW], var[D_], -1.0),
        # min_net * y <= I <= max_net * y
        (row[ON_MAX], var[I_], 1.0), (row[ON_MAX], var[Y_], -max_net),
        (row[ON_MIN], var[I_], 1.0), (row[ON_MIN], var[Y_], -min_net),
        # gross water of all zones within the farm capacity [m3/day]
        (capacity_row, var[I_], 10.0 * np.array(areas)[:, None] / eff),
        (terminal_row, terminal, 1.0), (terminal_row, var[D_][:, -1], -1.0),
        # leaching requirement on every irrigation day: DP >= LF * I
        (leach_row, var[DP_][leach], 1.0), (leach_row, var[I_][leach], -leach_fraction),
    ]
    flat = [[part.ravel() for part in np.broadcast_arrays(*entry)] for entry in entries]
    rows, cols, values = (np.concatenate(parts) for parts in zip(*flat))
    n_rows = nz * h * N_ROWS + h + nz + len(leach_zones) * h
    a = csc_array((values, (rows, cols)), shape=(n_rows, nz * h * N_VARS + nz))
    a.eliminate_zeros()
    return a


class MPCController(Strategy):
    key = "damla"
    label = "Damla (EnKF + MPC)"
    method_key = "drip"
    uses_forecast = True
    uses_twin = True

    def __init__(self, horizon: int = 7, weights: MPCWeights | None = None, oracle: bool = False):
        self.h = horizon
        self.w = weights or MPCWeights()
        self.oracle = oracle
        self.leaching: dict[str, bool] = {}
        if oracle:
            self.key, self.label = "kahin", "Kâhin (tam bilgi üst sınırı)"
        self.last_plan: dict | None = None

    def _zone_inputs(self, ctx: DecisionContext, z_idx: int) -> dict:
        crop, z = ctx.crop, ctx.zones[z_idx]
        if self.oracle and ctx.truth is not None:
            tz = ctx.truth["zones"][z_idx]
            soil, dr0, dsub, kc_mult, zr_prev = tz["soil"], tz["dr"], tz["dsub"], tz["kc_mult"], tz["zr"]
        else:
            soil, kc_mult, zr_prev = z.soil, z.kc_mult, z.zr
            dr0 = z.dr + self.w.safety_sd * z.dr_sd
            dsub = z.dsub
        on = self.leaching.get(z.key, False)
        if z.ece >= self.w.leach_trigger_ece:
            on = True
        elif z.ece <= self.w.leach_release_ece:
            on = False
        self.leaching[z.key] = on
        leach = on and crop.in_season(ctx.das)
        rows = []
        for k, f in enumerate(ctx.forecast[: self.h]):
            das_k = ctx.das + k
            zr_k = crop.root_depth(das_k)
            moved = 0.0
            if zr_k > zr_prev and z.zs - zr_prev > 1e-9:
                moved = dsub * (zr_k - zr_prev) / (z.zs - zr_prev)
                dsub -= moved
            in_season = crop.in_season(das_k)
            etc = crop.kc(das_k) * (kc_mult if in_season else 1.0) * f.et0
            taw = soil.taw(zr_k)
            p = crop.depletion_fraction(etc)
            raw_eff = max(0.0, p * taw - self.w.raw_margin * taw)
            if leach and in_season:
                raw_eff = min(raw_eff, self.w.leach_target_frac * taw)
            c_s = self.w.stress_value * etc / max((1.0 - p) * taw, 1.0) if in_season else 0.0
            rows.append({"das": das_k, "growth": moved, "etc": etc, "peff": effective_rain(f.rain),
                         "taw": taw, "raw": raw_eff, "c_s": c_s})
            zr_prev = zr_k
        return {"d0": max(0.0, dr0), "rows": rows, "area": z.area_ha, "leach": leach, "kc_mult": kc_mult}

    def decide(self, ctx: DecisionContext) -> Decision:
        crop = ctx.crop
        nz, h = len(ctx.zones), min(self.h, len(ctx.forecast))
        eff = ctx.method.efficiency
        stop_das = crop.season_length - LAST_IRRIGATION_BEFORE_HARVEST
        if ctx.das >= stop_das:
            self.last_plan = None
            return Decision([0.0] * nz, notes=["Hasat öncesi sulama dönemi kapandı"])

        zin = [self._zone_inputs(ctx, i) for i in range(nz)]
        self._seasonal_targets(ctx, zin, stop_das, eff)
        w = self.w
        leach_zones = tuple(z for z in range(nz) if zin[z]["leach"])
        areas = tuple(zi["area"] for zi in zin)
        a = constraint_matrix(areas, h, leach_zones, eff, w.min_net, w.max_net, w.leach_fraction)
        n_rows, nv = a.shape
        col = {key: np.array([[r[key] for r in zi["rows"]] for zi in zin])  # zone x day
               for key in ("growth", "etc", "peff", "raw", "taw", "c_s")}
        allowed = np.array([(ctx.das + k) < stop_das and ctx.capacity_m3[k] > 0 for k in range(h)])

        # objective, upper bounds and integrality: a zone x day x variable block, then the terminal T of each zone
        cost = np.zeros((nz, h, N_VARS))
        cost[:, :, I_] = w.water / eff
        # the tiny zone and day terms break ties between otherwise equal plans
        cost[:, :, Y_] = w.switch * (1.0 + 0.01 * np.arange(nz)[:, None] + 0.002 * np.arange(h))
        cost[:, :, DP_] = w.percolation
        cost[leach_zones, :, DP_] = 0.0
        cost[:, :, S_] = col["c_s"]
        cost[:, :, U_] = w.over_taw
        # terminal cost: keep the storage the seasonal look-ahead asks for
        terminal = [w.terminal_deficit if zi["shortfall"] >= 1.0 else w.terminal for zi in zin]
        upper = np.full((nz, h, N_VARS), np.inf)
        upper[:, :, I_] = np.where(allowed, w.max_net, 0.0)
        upper[:, :, Y_] = np.where(allowed, 1.0, 0.0)
        binary = np.zeros((nz, h, N_VARS))
        binary[:, : w.integer_days, Y_] = 1
        c = np.concatenate([cost.ravel(), terminal])
        ub = np.concatenate([upper.ravel(), np.full(nz, np.inf)])
        integrality = np.concatenate([binary.ravel(), np.zeros(nz)])

        # row limits, in the order of constraint_matrix()
        rhs = col["growth"] + col["etc"] - col["peff"]
        rhs[:, 0] += [zi["d0"] for zi in zin]
        lo, hi = np.full((nz, h, N_ROWS), -np.inf), np.full((nz, h, N_ROWS), np.inf)
        lo[:, :, BALANCE] = hi[:, :, BALANCE] = rhs
        lo[:, :, STRESS] = -col["raw"]  # S >= D - RAW
        lo[:, :, OVER_TAW] = -col["taw"]  # U >= D - TAW
        hi[:, :, ON_MAX] = 0.0
        lo[:, :, ON_MIN] = 0.0
        capacity = [max(0.0, ctx.capacity_m3[k]) for k in range(h)]
        target = [-zi["target"] for zi in zin]  # T >= D[H-1] - target
        n_leach = len(leach_zones) * h
        rlo = np.concatenate([lo.ravel(), np.full(h, -np.inf), target, np.zeros(n_leach)])
        rhi = np.concatenate([hi.ravel(), capacity, np.full(nz + n_leach, np.inf)])

        t0 = time.perf_counter()
        options = {"time_limit": w.time_limit, "mip_rel_gap": w.mip_gap, "disp": False}
        if not w.feasibility_jump:
            options["mip_heuristic_run_feasibility_jump"] = False
        with warnings.catch_warnings():  # milp() hands options it does not know to HiGHS, with a warning
            warnings.filterwarnings("ignore", message="Unrecognized options")
            res = milp(c=c, constraints=[LinearConstraint(a, rlo, rhi)], integrality=integrality,
                       bounds=Bounds(0.0, ub), options=options)
        elapsed = time.perf_counter() - t0
        if res.x is None:
            self.last_plan = None
            gross, notes = self._without_plan(ctx, zin, eff)
            return Decision(gross, notes=notes, solver={"status": int(res.status), "message": res.message, "time": elapsed})

        x = res.x[: nz * h * N_VARS].reshape(nz, h, N_VARS)
        net = np.where(x[:, :, I_] > 0.0, x[:, :, I_], 0.0)
        plan = np.round(net / eff, 2).tolist()
        depl = np.round(x[:, :, D_], 2).tolist()
        gross_today = [p[0] if p[0] >= w.min_net / eff - 1e-6 else 0.0 for p in plan]
        notes = self._explain(ctx, zin, plan, depl, eff)
        self.last_plan = {"gross": plan, "depletion": depl, "raw": [[r["raw"] for r in zi["rows"]] for zi in zin],
                          "taw": [[r["taw"] for r in zi["rows"]] for zi in zin],
                          "etc": [[r["etc"] for r in zi["rows"]] for zi in zin]}
        return Decision(gross_today, plan_gross_mm=plan, notes=notes,
                        solver={"status": int(res.status), "objective": float(res.fun), "time": elapsed,
                                "n_vars": nv, "n_rows": n_rows})

    def _without_plan(self, ctx: DecisionContext, zin: list[dict], eff: float) -> tuple[list[float], list[str]]:
        """Backup decision: refill every zone that would pass its stress limit today, the driest first."""
        requests, priority = [], []
        for zi in zin:
            day = zi["rows"][0]
            tonight = zi["d0"] + day["growth"] + day["etc"] - day["peff"]  # depletion without irrigation
            needed = tonight > day["raw"] and tonight >= self.w.min_net
            requests.append(min(tonight, self.w.max_net) / eff if needed else 0.0)
            priority.append(tonight / max(day["taw"], 1e-6))
        gross = allocate_capacity(requests, [zi["area"] for zi in zin], max(0.0, ctx.capacity_m3[0]), priority)
        gross = [g if g >= self.w.min_net / eff - 1e-6 else 0.0 for g in gross]
        notes = ["Sulama planı hesaplanamadı; bugün yedek kural karar verdi: stres sınırını geçecek parsel sulanır."]
        notes += [f"{z.name}: bugün {g:.0f} mm (brüt)." for z, g in zip(ctx.zones, gross) if g > 0]
        return gross, notes

    def _seasonal_targets(self, ctx: DecisionContext, zin: list[dict], stop_das: int, eff: float) -> None:
        """Upper level: storage the soil must hold at the horizon end to bridge a coming shortfall.

        Beyond the 7-day forecast, demand is taken from the ET0 climatology and supply from the zone's
        share of the pump capacity (zero after the irrigation stop date).  The largest cumulative
        shortfall over the look-ahead window is the water that must already be in the soil.
        """
        crop, w = ctx.crop, self.w
        h = min(self.h, len(ctx.forecast))
        area_total = sum(z.area_ha for z in ctx.zones) or 1.0
        doy0 = ctx.date.timetuple().tm_yday
        ahead = []  # Kc, ET0 and farm capacity of every look-ahead day, the same for all zones
        for k in range(h, h + w.lookahead_days):
            das_k = ctx.das + k
            if not crop.in_season(das_k):
                break
            capacity = ctx.capacity_on(k) if das_k < stop_das else 0.0
            ahead.append((crop.kc(das_k), ctx.et0_climatology(doy0 + k), capacity))
        for zi, z in enumerate(ctx.zones):
            kc_mult = zin[zi].get("kc_mult", z.kc_mult)
            share = z.area_ha / area_total
            cum, worst = 0.0, 0.0
            for kc, et0, capacity in ahead:
                demand = kc * kc_mult * et0 * w.climatology_margin
                supply = min(w.max_net, capacity * share * eff / (10.0 * z.area_ha))
                cum = max(0.0, cum + demand - supply)
                worst = max(worst, cum)
            last = zin[zi]["rows"][h - 1]
            target = 0.5 * last["raw"] if worst < 1.0 else max(0.0, last["raw"] - worst)
            zin[zi]["target"] = target
            zin[zi]["shortfall"] = worst

    def _explain(self, ctx, zin, plan, depl, eff) -> list[str]:
        notes = []
        h = len(plan[0]) if plan else 0
        caps = ctx.capacity_m3[:h]
        used = [sum(plan[z][k] * zin[z]["area"] * 10.0 for z in range(len(plan))) for k in range(h)]
        tight = [k for k in range(h) if caps[k] > 0 and used[k] >= 0.97 * caps[k]]
        rain_soon = sum(f.rain for f in ctx.forecast[:3])
        for z, zone in enumerate(ctx.zones):
            if zin[z]["leach"]:
                notes.append(f"{zone.name}: tahmini tuzluluk {zone.ece:.1f} dS/m; yıkama modu açık "
                             f"(sulamanın %{100 * self.w.leach_fraction:.0f}'i kök altına).")
            today = plan[z][0]
            etc_sum = sum(r["etc"] for r in zin[z]["rows"][:h])
            if today > 0:
                msg = (f"{zone.name}: bugün {today:.0f} mm (brüt). Tahmini tükenme {zone.dr:.0f}±{zone.dr_sd:.0f} mm, "
                       f"eşik {zin[z]['rows'][0]['raw']:.0f} mm; {h} günlük ETc {etc_sum:.0f} mm.")
                if tight and tight[0] > 0:
                    msg += f" {tight[0]}. gün kapasite dolu olacağı için öne çekildi."
                if zin[z].get("shortfall", 0) >= 1.0:
                    msg += (f" Önümüzdeki haftalarda pompa ihtiyacı karşılayamayacak (~{zin[z]['shortfall']:.0f} mm açık);"
                            f" toprakta yedek su biriktiriliyor.")
            else:
                nxt = next((k for k in range(1, h) if plan[z][k] > 0), None)
                if nxt is not None:
                    msg = f"{zone.name}: bugün sulama yok; {nxt} gün sonra {plan[z][nxt]:.0f} mm planlandı."
                else:
                    msg = f"{zone.name}: {h} gün içinde sulama gerekmiyor (tükenme {zone.dr:.0f} mm)."
            notes.append(msg)
        if rain_soon >= 5:
            notes.append(f"Önümüzdeki 3 günde {rain_soon:.0f} mm yağış bekleniyor; plan buna göre azaltıldı.")
        return notes
