"""Simulation engine: virtual field + instruments + digital twin + controller.

One call to :meth:`Simulation.step` is one day:

1. Morning: probes, piezometer and the weather station are read from the
   (hidden) true field; the EnKF assimilates the probe readings.
2. The strategy decides today's gross irrigation for every zone, using the
   twin's estimate, the forecast and the pump capacity.
3. The true field advances one day with the true weather and the irrigation.
4. The twin propagates its ensemble with the *measured* weather, flow-meter
   and piezometer readings.

The same engine runs the Monte Carlo experiments, the multi-year runs and the
live dashboard (through :mod:`damla.api`).
"""
from __future__ import annotations

import datetime as dt
import math
from dataclasses import asdict, dataclass, field
from statistics import median

import numpy as np

from .agro.crop import COTTON, Crop
from .agro.soil import SOILS
from .agro.water_balance import (METHODS, EnsembleForcing, GroundwaterParams, ZoneParams, initial_state,
                                 step as field_step)
from .climate import get_profile
from .control.base import DecisionContext, ZoneView
from .control.mpc import MPCController, MPCWeights
from .control.rules import CalendarDrip, ThresholdDrip, TraditionalFurrow
from .sim.sensors import ProbeReading, ZoneInstruments, raw_sensor_depletion
from .sim.weather import ForecastService, WeatherGenerator, get_climatology
from .twin.enkf import AnalysisInfo, EnKFConfig, SalinityTracker, ZoneEnKF, mean

STRATEGIES = {
    "geleneksel": "Geleneksel karık",
    "takvim": "Takvimli damla",
    "esik": "Sensör eşikli damla",
    "damla": "Damla (EnKF + MPC)",
    "kahin": "Kâhin (tam bilgi)",
}


DRAINAGE = {
    "iyi": {"wt_eq": 3.0, "tau_days": 60.0},
    "zayif": {"wt_eq": 1.6, "tau_days": 150.0},
}


def make_groundwater(cfg) -> GroundwaterParams:
    d = DRAINAGE.get(cfg.drainage, DRAINAGE["iyi"])
    return GroundwaterParams(ec_gw0=cfg.ec_gw0, **d)


def make_strategy(cfg: ScenarioConfig):
    if cfg.strategy == "geleneksel":
        return TraditionalFurrow()
    if cfg.strategy == "takvim":
        return CalendarDrip(factor=cfg.calendar_factor)
    if cfg.strategy == "esik":
        return ThresholdDrip(trigger=cfg.threshold_trigger, source=cfg.threshold_source)
    if cfg.strategy in ("damla", "kahin"):
        return MPCController(horizon=cfg.horizon, weights=MPCWeights(**cfg.mpc_weights), oracle=cfg.strategy == "kahin")
    raise KeyError(f"unknown strategy: {cfg.strategy}")


@dataclass
class ZoneSpec:
    key: str
    name: str
    area_ha: float
    soil_key: str
    ece0: float


DEFAULT_ZONES = [
    ZoneSpec("A", "Parsel A", 5.0, "harran_kil", 2.5),
    ZoneSpec("B", "Parsel B", 5.0, "siltli_kil", 4.0),
    ZoneSpec("C", "Parsel C", 5.0, "siltli_killi_tin", 3.0),
]


@dataclass
class ScenarioConfig:
    seed: int = 1
    strategy: str = "damla"
    year: int = 2026
    climate: str = "sanliurfa"
    zones: list = field(default_factory=lambda: [ZoneSpec(**asdict(z)) for z in DEFAULT_ZONES])
    capacity_m3_day: float = 1500.0
    delivery_pattern: str = "1111111"  # Monday..Sunday, 1 = water available
    forecast_error_scale: float = 1.0
    horizon: int = 7
    ensemble_size: int = 48
    ec_iw: float = 0.5
    wt0: float = 2.0
    ec_gw0: float = 3.0
    years: int = 1
    soil_sample_days: int = 30  # laboratory ECe sample interval (0 = never)
    assimilate: bool = True  # False = open-loop twin (ablation: no data assimilation)
    drainage: str = "iyi"  # "iyi" (drained, wt_eq 3 m) or "zayif" (poorly drained low-lying land)
    start_das: int = -10
    heatwaves: bool = True
    truth_variability: float = 1.0
    probe_bias_sd: float = 0.015
    mpc_weights: dict = field(default_factory=dict)
    calendar_factor: float = 1.0  # "takvim" irrigates for this multiple of the climatological need
    threshold_trigger: float = 1.0  # "esik" irrigates when the depletion reaches this fraction of RAW
    threshold_source: str = "sonda"  # "esik" reads the raw probes ("sonda") or the twin's estimate ("ikiz")

    def to_dict(self) -> dict:
        d = asdict(self)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "ScenarioConfig":
        d = dict(d)
        if "zones" in d and d["zones"] and isinstance(d["zones"][0], dict):
            d["zones"] = [ZoneSpec(**z) for z in d["zones"]]
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class Zone:
    spec: ZoneSpec
    params_true: ZoneParams
    params_nominal: ZoneParams
    state: object
    instruments: ZoneInstruments
    enkf: ZoneEnKF
    salinity: SalinityTracker
    raw_window: list = field(default_factory=list)
    ingested: list | None = None


class Simulation:
    def __init__(self, config: ScenarioConfig | None = None, crop: Crop = COTTON):
        self.cfg = cfg = config or ScenarioConfig()
        self.crop = crop
        self.profile = get_profile(cfg.climate)
        self.clim = get_climatology(self.profile)
        self.gw = make_groundwater(cfg)
        self.strategy = make_strategy(cfg)
        self.method = METHODS[self.strategy.method_key]
        self.oracle = getattr(self.strategy, "oracle", False)

        self.sowing = dt.date(cfg.year, 1, 1) + dt.timedelta(days=crop.sowing_doy - 1)
        self.start = self.sowing + dt.timedelta(days=cfg.start_das)
        if cfg.years <= 1:
            self.n_days = -cfg.start_das + crop.season_length
        else:
            self.n_days = 365 * cfg.years
        self.weather = WeatherGenerator(self.profile, seed=cfg.seed, heatwaves=cfg.heatwaves).generate(
            self.start, self.n_days + cfg.horizon + 2)
        err = 0.0 if self.oracle else cfg.forecast_error_scale
        self.forecaster = ForecastService(self.weather, self.clim, seed=cfg.seed, error_scale=err)

        setup = np.random.default_rng([cfg.seed, 11])
        tv = cfg.truth_variability
        self.zones: list[Zone] = []
        for i, spec in enumerate(cfg.zones):
            soil_nom = SOILS[spec.soil_key]
            d_fc = float(np.clip(0.015 * tv * setup.standard_normal(), -0.03, 0.03))
            d_wp = float(np.clip(0.010 * tv * setup.standard_normal(), -0.02, 0.02))
            kc_true = float(np.clip(1.0 + 0.06 * tv * setup.standard_normal(), 0.88, 1.12))
            p_true = ZoneParams(soil=soil_nom.perturbed(d_fc, d_wp), kc_mult=kc_true, ec_iw=cfg.ec_iw, area_ha=spec.area_ha)
            p_nom = ZoneParams(soil=soil_nom, kc_mult=1.0, ec_iw=cfg.ec_iw, area_ha=spec.area_ha)
            state = initial_state(p_true, crop, cfg.start_das, dr_frac=0.5, dsub_frac=0.45, ece=spec.ece0,
                                  wt=cfg.wt0, ec_gw=cfg.ec_gw0)
            inst = ZoneInstruments.default(setup, bias_sd=cfg.probe_bias_sd)
            zr0 = crop.root_depth(cfg.start_das)
            enkf = ZoneEnKF(soil_nom, crop, self.gw, p_nom.zs, das0=cfg.start_das, dr0=0.5 * soil_nom.taw(zr0),
                            dsub0=0.45 * soil_nom.taw(p_nom.zs - zr0), config=EnKFConfig(members=cfg.ensemble_size),
                            seed=cfg.seed * 100 + i)
            sal = SalinityTracker(soil_nom, p_nom.zs, spec.ece0, cfg.ec_iw)
            self.zones.append(Zone(spec, p_true, p_nom, state, inst, enkf, sal))
        self.rng = np.random.default_rng([cfg.seed, 23])
        self.t = 0
        self.history: list[dict] = []

    # ------------------------------------------------------------------ helpers
    @property
    def done(self) -> bool:
        return self.t >= self.n_days

    def date_at(self, t: int) -> dt.date:
        return self.start + dt.timedelta(days=t)

    def das_for(self, date: dt.date) -> int:
        sow = dt.date(date.year, 1, 1) + dt.timedelta(days=self.crop.sowing_doy - 1)
        d = (date - sow).days
        if d < self.cfg.start_das:
            prev = dt.date(date.year - 1, 1, 1) + dt.timedelta(days=self.crop.sowing_doy - 1)
            d = (date - prev).days
        return d

    def season_index(self, date: dt.date) -> int:
        das = self.das_for(date)
        sow = date - dt.timedelta(days=das)
        return sow.year - self.cfg.year

    def capacity_for(self, date: dt.date) -> float:
        return self.cfg.capacity_m3_day if self.cfg.delivery_pattern[date.weekday()] == "1" else 0.0

    def ingest(self, zone_key: str, readings: list[dict]) -> None:
        """Queue real probe readings for a zone; they replace the virtual probes at the next step."""
        for z in self.zones:
            if z.spec.key == zone_key:
                z.ingested = [ProbeReading(float(r["depth"]), None if r.get("value") is None else float(r["value"]),
                                           "ingested") for r in readings]
                return
        raise KeyError(zone_key)

    # --------------------------------------------------------------------- step
    def step(self) -> dict:
        if self.done:
            raise RuntimeError("simulation finished")
        t = self.t
        w = self.weather[t]
        date, das = w.date, self.das_for(w.date)
        crop = self.crop

        views, zone_obs = [], []
        for z in self.zones:
            if z.ingested is not None:
                readings, z.ingested = z.ingested, None
            else:
                readings = z.instruments.read_probes(z.state.dr, z.state.dsub, z.state.zr, z.params_true.zs,
                                                     z.params_true.soil, self.rng)
            info = z.enkf.analyze(readings) if self.cfg.assimilate else AnalysisInfo()
            wt_meas, ecgw_meas = z.instruments.read_piezometer(z.state.wt, z.state.ec_gw, self.rng)
            zr_now = crop.root_depth(das)
            raw_dr = raw_sensor_depletion(readings, zr_now, z.params_nominal.soil)
            if raw_dr is not None:
                z.raw_window = (z.raw_window + [raw_dr])[-3:]
            dr_raw = median(z.raw_window) if z.raw_window else None
            s = z.enkf.summary()
            alerts = [f"{d:.1f} m sondası reddedildi" for d in info.rejected]
            alerts += [f"{r.depth:.1f} m sondası veri göndermedi" for r in readings if r.value is None]
            views.append(ZoneView(key=z.spec.key, name=z.spec.name, area_ha=z.spec.area_ha, soil=z.params_nominal.soil,
                                  zs=z.params_nominal.zs, dr=s["dr"], dr_sd=s["dr_sd"], dsub=s["dsub"],
                                  kc_mult=s["kc_mult"], zr=s["zr"], ece=z.salinity.ece, wt=wt_meas, dr_raw=dr_raw,
                                  sensor_alerts=alerts))
            zone_obs.append({"readings": readings, "info": info, "wt_meas": wt_meas, "ecgw_meas": ecgw_meas,
                             "summary": s, "alerts": alerts, "dr_raw": dr_raw})

        h = self.cfg.horizon
        forecast = self.forecaster.issue(t, h)
        caps = [self.capacity_for(date + dt.timedelta(days=k)) for k in range(h)]
        recent_rain = sum(self.weather[j].rain for j in range(max(0, t - 3), t))
        truth = None
        if self.oracle:
            truth = {"zones": [{"soil": z.params_true.soil, "dr": z.state.dr, "dsub": z.state.dsub,
                                "kc_mult": z.params_true.kc_mult, "zr": z.state.zr} for z in self.zones]}
        ctx = DecisionContext(t=t, date=date, das=das, crop=crop, zones=views, forecast=forecast, capacity_m3=caps,
                              method=self.method, et0_climatology=self.clim.et0, recent_rain=recent_rain, truth=truth,
                              capacity_fn=self.capacity_for)
        decision = self.strategy.decide(ctx)

        zone_recs = []
        et0_meas = w.et0 * (1.0 + 0.03 * self.rng.standard_normal())
        rain_meas = max(0.0, w.rain * (1.0 + 0.05 * self.rng.standard_normal()))
        for i, z in enumerate(self.zones):
            gross = float(max(0.0, decision.gross_mm[i]))
            prev = z.state
            z.state, fl = field_step(prev, z.params_true, crop, self.gw, das=das, et0=w.et0, rain=w.rain,
                                     gross_irrigation=gross, method=self.method)
            gross_meas = z.instruments.read_flow(gross, self.rng)
            net_meas = gross_meas * (1.0 - self.method.runoff_fraction - self.method.loss_fraction)
            ob = zone_obs[i]
            forcing = EnsembleForcing(das=das, et0=et0_meas, rain=rain_meas, net_irrigation=net_meas,
                                      wt=ob["wt_meas"], ece=z.salinity.ece)
            z.enkf.forecast(forcing)
            ece_est = z.salinity.update(net_meas, z.enkf.last_cr, ob["ecgw_meas"], z.enkf.last_dp,
                                        mean(z.enkf.dr), mean(z.enkf.dsub))
            sampled = None
            if self.cfg.soil_sample_days and t > 0 and t % self.cfg.soil_sample_days == 0:
                sampled = float(fl["ece"] * (1.0 + 0.08 * self.rng.standard_normal()))
                ece_est = z.salinity.assimilate_sample(sampled)
            summ = ob["summary"]
            zone_recs.append({
                "key": z.spec.key, "gross": round(gross, 3), "gross_m3": round(gross * z.spec.area_ha * 10, 1),
                "dr_true": round(prev.dr, 3), "dsub_true": round(prev.dsub, 3),
                "taw": round(fl["taw"], 2), "raw": round(fl["raw"], 2), "zr": round(fl["zr"], 3),
                "ks": round(fl["ks"], 4), "ks_w": round(fl["ks_w"], 4), "ks_s": round(fl["ks_s"], 4),
                "eta": round(fl["eta"], 3), "etc": round(fl["etc"], 3), "kc": round(fl["kc"], 3),
                "perc": round(fl["perc"], 3), "dp": round(fl["dp"], 3), "ro": round(fl["ro_irr"] + fl["ro_rain"], 3),
                "infil_irr": round(fl["infil_irr"], 3), "loss_irr": round(fl["loss_irr"], 3), "cr": round(fl["cr"], 3),
                "ece": round(fl["ece"], 3), "wt": round(fl["wt"], 3), "ec_gw": round(fl["ec_gw"], 3),
                "in_season": fl["in_season"],
                "dr_est": round(summ["dr"], 3), "dr_sd": round(summ["dr_sd"], 3), "dsub_est": round(summ["dsub"], 3),
                "kc_est": round(summ["kc_mult"], 4), "kc_true": round(z.params_true.kc_mult, 4),
                "bias_est": round(summ["bias"], 4),
                "taw_est": round(z.enkf.last_taw, 2), "raw_est": round(z.enkf.last_raw, 2),
                "etc_est": round(z.enkf.last_etc, 3), "eta_est": round(z.enkf.last_eta, 3),
                "dp_est": round(z.enkf.last_dp, 3),
                "dr_raw": None if ob["dr_raw"] is None else round(ob["dr_raw"], 3),
                "probes": [r.to_dict() for r in ob["readings"]], "rejected": ob["info"].rejected,
                "alerts": ob["alerts"], "ece_est": round(ece_est, 3), "wt_meas": round(ob["wt_meas"], 3),
                "ece_sample": None if sampled is None else round(sampled, 3),
            })

        rec = {
            "t": t, "date": date.isoformat(), "das": das, "stage": crop.stage(das),
            "season": self.season_index(date),
            "weather": w.to_dict(),
            "forecast": [f.to_dict() for f in forecast],
            "capacity_m3": caps[0],
            "used_m3": round(sum(zr["gross_m3"] for zr in zone_recs), 1),
            "zones": zone_recs,
            "decision": {"notes": decision.notes, "plan": decision.plan_gross_mm, "solver": decision.solver},
        }
        self.history.append(rec)
        self.t += 1
        return rec

    def run(self, days: int | None = None) -> list[dict]:
        out = []
        n = self.n_days - self.t if days is None else min(days, self.n_days - self.t)
        for _ in range(n):
            out.append(self.step())
        return out

    # ------------------------------------------------------------------ outputs
    def summary(self, season: int | None = None) -> dict:
        return summarize(self.history, self.crop, [z.spec for z in self.zones], season=season,
                         method=self.method.key, strategy=self.strategy.key)

    def snapshot(self) -> dict:
        """Compact state for the dashboard."""
        last = self.history[-1] if self.history else None
        return {
            "t": self.t, "n_days": self.n_days, "done": self.done,
            "strategy": self.strategy.key, "strategy_label": STRATEGIES.get(self.strategy.key, self.strategy.key),
            "method": self.method.label, "config": self.cfg.to_dict(),
            "zones": [{"key": z.spec.key, "name": z.spec.name, "area_ha": z.spec.area_ha,
                       "soil": z.params_nominal.soil.label} for z in self.zones],
            "last": last,
            "summary": summarize(self.history, self.crop, [z.spec for z in self.zones], method=self.method.key,
                                 strategy=self.strategy.key) if self.history else None,
            "plan": getattr(self.strategy, "last_plan", None),
        }


def summarize(history: list[dict], crop: Crop, specs: list[ZoneSpec], season: int | None = None,
              method: str = "", strategy: str = "") -> dict:
    """Season (or whole-run) metrics per zone and for the farm."""
    recs = [r for r in history if season is None or r["season"] == season]
    zones_out = []
    tot = {"gross_m3": 0.0, "area": 0.0, "yield_kg": 0.0, "dp_m3": 0.0}
    for i, spec in enumerate(specs):
        zr = [r["zones"][i] for r in recs]
        ins = [z for r, z in zip(recs, zr) if z["in_season"]]
        gross = sum(z["gross"] for z in zr)
        events = sum(1 for z in zr if z["gross"] > 0)
        infil = sum(z["infil_irr"] for z in zr)
        dp = sum(z["dp"] for z in zr)
        perc = sum(z["perc"] for z in zr)
        ro = sum(z["ro"] for z in zr)
        eta = sum(z["eta"] for z in ins)
        etc = sum(z["etc"] for z in ins)
        rel = crop.relative_yield(eta, etc) if ins else float("nan")
        yld = crop.y_max * rel if ins else float("nan")
        stress = sum(1 for z in ins if z["ks"] < 0.95)
        err_est = [z["dr_est"] - z["dr_true"] for z in ins]
        err_raw = [z["dr_raw"] - z["dr_true"] for z in ins if z["dr_raw"] is not None]
        ea = (infil - dp) / gross if gross > 0 else float("nan")
        iwp = yld / (gross * 10.0) if gross > 0 and ins else float("nan")
        zones_out.append({
            "key": spec.key, "name": spec.name, "area_ha": spec.area_ha,
            "irrigation_mm": gross, "irrigation_m3": gross * spec.area_ha * 10.0, "events": events,
            "deep_percolation_mm": dp, "root_zone_percolation_mm": perc, "runoff_mm": ro,
            "eta_mm": eta, "etc_mm": etc, "relative_yield": rel, "yield_kg_ha": yld,
            "application_efficiency": ea, "irrigation_water_productivity": iwp, "stress_days": stress,
            "ece_end": zr[-1]["ece"] if zr else float("nan"), "ece_max": max((z["ece"] for z in zr), default=float("nan")),
            "wt_min": min((z["wt"] for z in zr), default=float("nan")), "wt_end": zr[-1]["wt"] if zr else float("nan"),
            "rmse_twin": math.sqrt(np.mean(np.square(err_est))) if err_est else float("nan"),
            "rmse_raw": math.sqrt(np.mean(np.square(err_raw))) if err_raw else float("nan"),
        })
        tot["gross_m3"] += gross * spec.area_ha * 10.0
        tot["area"] += spec.area_ha
        tot["yield_kg"] += (yld if ins else 0.0) * spec.area_ha
        tot["dp_m3"] += dp * spec.area_ha * 10.0
    area = tot["area"] or 1.0
    farm = {
        "irrigation_mm": tot["gross_m3"] / (area * 10.0), "irrigation_m3": tot["gross_m3"],
        "yield_kg_ha": tot["yield_kg"] / area, "deep_percolation_mm": tot["dp_m3"] / (area * 10.0),
        "irrigation_water_productivity": (tot["yield_kg"] / tot["gross_m3"]) if tot["gross_m3"] > 0 else float("nan"),
    }
    for k in ("relative_yield", "application_efficiency", "stress_days", "ece_end", "ece_max", "wt_min", "wt_end",
              "rmse_twin", "rmse_raw", "events", "runoff_mm"):
        vals = [z[k] for z in zones_out if not (isinstance(z[k], float) and math.isnan(z[k]))]
        farm[k] = float(np.mean(vals)) if vals else float("nan")
    solve_times = [r["decision"]["solver"]["time"] for r in recs if r["decision"].get("solver")]
    farm["mpc_solve_ms"] = 1000 * float(np.mean(solve_times)) if solve_times else float("nan")
    return {"strategy": strategy, "method": method, "days": len(recs), "zones": zones_out, "farm": farm}
