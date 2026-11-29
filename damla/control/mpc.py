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

Solved with HiGHS through ``scipy.optimize.milp``.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import lil_matrix

from ..agro.water_balance import effective_rain
from .base import Decision, DecisionContext, Strategy
from .rules import LAST_IRRIGATION_BEFORE_HARVEST

N_VARS = 6  # per zone-day: I, y, D, DP, S, U
I_, Y_, D_, DP_, S_, U_ = range(N_VARS)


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
            rows.append({"das": das_k, "growth": moved, "etc": etc, "peff": float(effective_rain(f.rain)),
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
        nv = nz * h * N_VARS + nz
        idx = lambda z, k, v: (z * h + k) * N_VARS + v  # noqa: E731
        t_idx = lambda z: nz * h * N_VARS + z  # noqa: E731
        w = self.w

        c = np.zeros(nv)
        lb = np.zeros(nv)
        ub = np.full(nv, np.inf)
        integrality = np.zeros(nv)
        allowed = [(ctx.das + k) < stop_das and ctx.capacity_m3[k] > 0 for k in range(h)]
        for z in range(nz):
            for k in range(h):
                r = zin[z]["rows"][k]
                c[idx(z, k, I_)] = w.water / eff
                c[idx(z, k, Y_)] = w.switch * (1.0 + 0.01 * z + 0.002 * k)  # tiny tie-breaker against symmetry
                c[idx(z, k, DP_)] = 0.0 if zin[z]["leach"] else w.percolation
                c[idx(z, k, S_)] = r["c_s"]
                c[idx(z, k, U_)] = w.over_taw
                ub[idx(z, k, I_)] = w.max_net if allowed[k] else 0.0
                ub[idx(z, k, Y_)] = 1.0 if allowed[k] else 0.0
                integrality[idx(z, k, Y_)] = 1 if k < w.integer_days else 0
            # terminal cost: keep the storage the seasonal look-ahead asks for
            c[t_idx(z)] = w.terminal_deficit if zin[z]["shortfall"] >= 1.0 else w.terminal

        leach_zones = [z for z in range(nz) if zin[z]["leach"]]
        n_rows = nz * h * 5 + h + nz + len(leach_zones) * h
        a = lil_matrix((n_rows, nv))
        rlo = np.full(n_rows, -np.inf)
        rhi = np.full(n_rows, np.inf)
        row = 0
        for z in range(nz):
            for k in range(h):
                r = zin[z]["rows"][k]
                # dynamics (equality)
                a[row, idx(z, k, D_)] = 1.0
                if k > 0:
                    a[row, idx(z, k - 1, D_)] = -1.0
                a[row, idx(z, k, I_)] = 1.0
                a[row, idx(z, k, DP_)] = -1.0
                rhs = r["growth"] + r["etc"] - r["peff"] + (zin[z]["d0"] if k == 0 else 0.0)
                rlo[row] = rhi[row] = rhs
                row += 1
                # stress slack: S >= D - RAW
                a[row, idx(z, k, S_)] = 1.0
                a[row, idx(z, k, D_)] = -1.0
                rlo[row] = -r["raw"]
                row += 1
                # over-TAW slack: U >= D - TAW
                a[row, idx(z, k, U_)] = 1.0
                a[row, idx(z, k, D_)] = -1.0
                rlo[row] = -r["taw"]
                row += 1
                # on/off coupling
                a[row, idx(z, k, I_)] = 1.0
                a[row, idx(z, k, Y_)] = -w.max_net
                rhi[row] = 0.0
                row += 1
                a[row, idx(z, k, I_)] = 1.0
                a[row, idx(z, k, Y_)] = -w.min_net
                rlo[row] = 0.0
                row += 1
        for k in range(h):  # farm capacity [m3/day]
            for z in range(nz):
                a[row, idx(z, k, I_)] = 10.0 * zin[z]["area"] / eff
            rhi[row] = max(0.0, ctx.capacity_m3[k])
            row += 1
        for z in range(nz):  # terminal: T >= D[H-1] - target
            a[row, t_idx(z)] = 1.0
            a[row, idx(z, h - 1, D_)] = -1.0
            rlo[row] = -zin[z]["target"]
            row += 1

        for z in leach_zones:  # leaching requirement on every irrigation day: DP >= LF * I
            for k in range(h):
                a[row, idx(z, k, DP_)] = 1.0
                a[row, idx(z, k, I_)] = -w.leach_fraction
                rlo[row] = 0.0
                row += 1

        t0 = time.perf_counter()
        res = milp(c=c, constraints=[LinearConstraint(a.tocsr(), rlo, rhi)], integrality=integrality,
                   bounds=Bounds(lb, ub), options={"time_limit": w.time_limit, "mip_rel_gap": w.mip_gap, "disp": False})
        elapsed = time.perf_counter() - t0
        if res.x is None:
            return Decision([0.0] * nz, notes=["Optimizasyon çözülemedi; bugün sulama yok"],
                            solver={"status": int(res.status), "message": res.message, "time": elapsed})

        x = res.x
        plan = [[round(max(0.0, x[idx(z, k, I_)]) / eff, 2) for k in range(h)] for z in range(nz)]
        depl = [[round(x[idx(z, k, D_)], 2) for k in range(h)] for z in range(nz)]
        gross_today = [p[0] if p[0] >= w.min_net / eff - 1e-6 else 0.0 for p in plan]
        notes = self._explain(ctx, zin, plan, depl, eff)
        self.last_plan = {"gross": plan, "depletion": depl, "raw": [[r["raw"] for r in zi["rows"]] for zi in zin],
                          "taw": [[r["taw"] for r in zi["rows"]] for zi in zin],
                          "etc": [[r["etc"] for r in zi["rows"]] for zi in zin]}
        return Decision(gross_today, plan_gross_mm=plan, notes=notes,
                        solver={"status": int(res.status), "objective": float(res.fun), "time": elapsed,
                                "n_vars": nv, "n_rows": n_rows})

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
        for zi, z in enumerate(ctx.zones):
            kc_mult = zin[zi].get("kc_mult", z.kc_mult)
            share = z.area_ha / area_total
            cum, worst = 0.0, 0.0
            for k in range(h, h + w.lookahead_days):
                das_k = ctx.das + k
                if not crop.in_season(das_k):
                    break
                demand = crop.kc(das_k) * kc_mult * ctx.et0_climatology(doy0 + k) * w.climatology_margin
                if das_k >= stop_das:
                    supply = 0.0
                else:
                    cap = ctx.capacity_m3[k % 7] if ctx.capacity_m3 else 0.0  # weekly delivery pattern repeats
                    supply = min(w.max_net, cap * share * eff / (10.0 * z.area_ha))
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
                       f"eşik {zin[z]['rows'][0]['raw']:.0f} mm; 7 günlük ETc {etc_sum:.0f} mm.")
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
                    msg = f"{zone.name}: 7 gün içinde sulama gerekmiyor (tükenme {zone.dr:.0f} mm)."
            notes.append(msg)
        if rain_soon >= 5:
            notes.append(f"Önümüzdeki 3 günde {rain_soon:.0f} mm yağış bekleniyor; plan buna göre azaltıldı.")
        return notes
