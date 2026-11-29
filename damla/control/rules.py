"""Rule-based reference strategies.

* :class:`TraditionalFurrow` - farmer practice in the Harran Plain, calibrated
  to the field measurements of Akın & Şimşek (2021): seven furrow irrigations
  including the pre-sowing one, about 2,000 mm in total.
* :class:`CalendarDrip` - drip irrigation on a fixed 3-day rotation sized from
  long-term average ET0 (what a design table or CROPWAT schedule gives).
* :class:`ThresholdDrip` - the typical IoT rule: irrigate a zone when the
  probes say its depletion passed the readily available water, refill it.
"""
from __future__ import annotations

from .base import Decision, DecisionContext, Strategy, allocate_capacity, gross_to_m3

LAST_IRRIGATION_BEFORE_HARVEST = 15  # days


class TraditionalFurrow(Strategy):
    key = "geleneksel"
    label = "Geleneksel karık"
    method_key = "furrow"

    PRE_SOWING_DAS = -7
    PRE_SOWING_MM = 270.0  # 226-323 mm measured (Akın, thesis)
    IN_SEASON_DAS = (45, 59, 73, 87, 101, 115)
    IN_SEASON_MM = 285.0

    def decide(self, ctx: DecisionContext) -> Decision:
        n = len(ctx.zones)
        if ctx.das == self.PRE_SOWING_DAS:
            return Decision([self.PRE_SOWING_MM] * n, notes=["Ekim öncesi tav sulaması (çiftçi takvimi)"])
        if ctx.das in self.IN_SEASON_DAS:
            k = self.IN_SEASON_DAS.index(ctx.das) + 1
            return Decision([self.IN_SEASON_MM] * n, notes=[f"{k}. karık sulaması (çiftçi takvimi)"])
        return Decision([0.0] * n)


class CalendarDrip(Strategy):
    key = "takvim"
    label = "Takvimli damla"
    method_key = "drip"
    INTERVAL = 3

    def decide(self, ctx: DecisionContext) -> Decision:
        n = len(ctx.zones)
        eff = ctx.method.efficiency
        crop = ctx.crop
        gross = [0.0] * n
        notes = []
        if ctx.das == -2:
            for i, z in enumerate(ctx.zones):
                gross[i] = 0.5 * z.soil.taw(crop.zr_fallow) / eff
            notes.append("Ekim öncesi üst toprağı doyurma")
        elif 0 <= ctx.das < crop.season_length - LAST_IRRIGATION_BEFORE_HARVEST:
            doy = ctx.date.timetuple().tm_yday
            for i, z in enumerate(ctx.zones):
                if (ctx.das - i) % self.INTERVAL != 0:
                    continue
                need = sum(crop.kc(ctx.das + k) * ctx.et0_climatology(doy + k) for k in range(self.INTERVAL))
                need = max(0.0, need - ctx.recent_rain)
                gross[i] = need / eff
            if any(g > 0 for g in gross):
                notes.append("3 günlük rotasyon, uzun yıllar ET₀ ortalamasına göre")
        cap = ctx.capacity_m3[0] if ctx.capacity_m3 else float("inf")
        areas = [z.area_ha for z in ctx.zones]
        if sum(gross_to_m3(g, a) for g, a in zip(gross, areas)) > cap:
            gross = allocate_capacity(gross, areas, cap, priority=[1.0] * n)
        return Decision(gross, notes=notes)


class ThresholdDrip(Strategy):
    key = "esik"
    label = "Sensör eşikli damla"
    method_key = "drip"
    MAX_NET_PER_DAY = 20.0

    def decide(self, ctx: DecisionContext) -> Decision:
        n = len(ctx.zones)
        crop = ctx.crop
        eff = ctx.method.efficiency
        requests, prio, notes = [0.0] * n, [0.0] * n, []
        if ctx.das >= crop.season_length - LAST_IRRIGATION_BEFORE_HARVEST:
            return Decision([0.0] * n)
        for i, z in enumerate(ctx.zones):
            if z.dr_raw is None:
                continue
            taw = z.soil.taw(z.zr)
            etc_guess = crop.kc(ctx.das) * ctx.et0_climatology(ctx.date.timetuple().tm_yday)
            raw = crop.depletion_fraction(etc_guess) * taw
            if z.dr_raw >= raw:
                requests[i] = min(z.dr_raw, self.MAX_NET_PER_DAY) / eff
                prio[i] = z.dr_raw / max(taw, 1e-6)
                notes.append(f"{z.name}: sensör tükenmesi {z.dr_raw:.0f} mm ≥ eşik {raw:.0f} mm")
        cap = ctx.capacity_m3[0] if ctx.capacity_m3 else float("inf")
        gross = allocate_capacity(requests, [z.area_ha for z in ctx.zones], cap, prio)
        if any(g + 1e-6 < r for g, r in zip(gross, requests)):
            notes.append("Pompa kapasitesi yetmedi; bazı parseller kısmen sulandı")
        return Decision(gross, notes=notes)
