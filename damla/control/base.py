"""Common types for irrigation strategies."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Callable

from ..agro.crop import Crop
from ..agro.soil import Soil
from ..agro.water_balance import IrrigationMethod
from ..sim.weather import ForecastDay


@dataclass
class ZoneView:
    """Everything a strategy may know about one zone on the decision morning."""

    key: str
    name: str
    area_ha: float
    soil: Soil  # nominal soil
    zs: float
    dr: float  # EnKF mean root-zone depletion [mm]
    dr_sd: float
    dsub: float
    kc_mult: float
    zr: float
    ece: float
    wt: float  # piezometer reading [m]
    dr_raw: float | None  # depletion from raw probe readings
    sensor_alerts: list = field(default_factory=list)

    def taw(self, zr: float | None = None) -> float:
        return self.soil.taw(self.zr if zr is None else zr)


@dataclass
class DecisionContext:
    t: int
    date: dt.date
    das: int
    crop: Crop
    zones: list[ZoneView]
    forecast: list[ForecastDay]
    capacity_m3: list[float]  # available farm capacity for each forecast day
    method: IrrigationMethod
    et0_climatology: Callable[[int], float]
    recent_rain: float = 0.0  # measured rain of the last 3 days [mm]
    truth: dict | None = None  # only for the oracle benchmark
    capacity_fn: Callable[[dt.date], float] | None = None  # farm capacity on any date (delivery calendar)

    def capacity_on(self, k: int) -> float:
        """Farm capacity [m3] ``k`` days after the decision date, also beyond the forecast horizon."""
        if k < len(self.capacity_m3):
            return self.capacity_m3[k]
        if self.capacity_fn is not None:
            return self.capacity_fn(self.date + dt.timedelta(days=k))
        if len(self.capacity_m3) >= 7:  # a full week is known: the weekly delivery pattern repeats
            return self.capacity_m3[k % 7]
        return sum(self.capacity_m3) / len(self.capacity_m3) if self.capacity_m3 else 0.0


@dataclass
class Decision:
    gross_mm: list[float]
    plan_gross_mm: list[list[float]] | None = None  # zone x horizon
    notes: list[str] = field(default_factory=list)
    solver: dict | None = None


def gross_to_m3(gross_mm: float, area_ha: float) -> float:
    return gross_mm * area_ha * 10.0


def allocate_capacity(requests: list[float], areas: list[float], capacity_m3: float, priority: list[float]) -> list[float]:
    """Grant gross depths in priority order until the farm capacity is used up."""
    granted = [0.0] * len(requests)
    left = capacity_m3
    for i in sorted(range(len(requests)), key=lambda j: -priority[j]):
        need = gross_to_m3(requests[i], areas[i])
        if need <= 0 or left <= 0:
            continue
        take = min(need, left)
        granted[i] = take / (areas[i] * 10.0)
        left -= take
    return granted


class Strategy:
    key = "base"
    label = "Strateji"
    method_key = "drip"
    uses_forecast = False
    uses_twin = False

    def reset(self) -> None:  # pragma: no cover - default no state
        pass

    def decide(self, ctx: DecisionContext) -> Decision:  # pragma: no cover - interface
        raise NotImplementedError
