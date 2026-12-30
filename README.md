# Damla

[![Tests](https://github.com/YSerhatTemel/Damla/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/YSerhatTemel/Damla/actions/workflows/tests.yml)

English · [Türkçe](README.tr.md)

Damla (Turkish for "drop") is a decision-support system that makes daily irrigation decisions for cotton in the Harran Plain, south-eastern Türkiye. Every morning it reads the soil-moisture probes, updates its digital twin with an Ensemble Kalman Filter, solves a 7-day irrigation plan within pump capacity with model-predictive control (MILP), and applies only today's decision.

## Installation

Requires Python 3.10 or newer.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt    # numpy, scipy, flask, pytest
```

## Running the dashboard

```bash
python -m damla.api --warmup 75
```

Open http://127.0.0.1:8000 in a browser. `--warmup 75` simulates the first 75 days of the season before the server starts, so the dashboard opens mid-season.

| Option | Default | Description |
|---|---|---|
| `--strategy` | `damla` | `geleneksel` (conventional furrow), `takvim` (scheduled drip), `esik` (sensor-threshold drip), `damla` or `kahin` (oracle with perfect information) |
| `--seed` | `3` | Weather year and virtual-field sample |
| `--warmup` | `0` | Days to simulate before the server starts |
| `--host`, `--port` | `127.0.0.1`, `8000` | Address to listen on |

The dashboard has three tabs, labelled in Turkish: **Bugün** (today: decisions, plots and the 7-day plan), **Sezon** (season: soil moisture, irrigation, groundwater and salinity charts) and **Stratejiler** (strategies: summary of the 30-season experiment). It also works on a phone.

## Tests

```bash
python -m pytest
```

The 58 tests run in about 20 seconds. They check FAO-56 worked examples, water and salt mass conservation, EnKF and MPC behaviour, the end-to-end simulation and the API. GitHub Actions runs them on every push, with Python 3.10 and 3.14.

## Experiments

```bash
python scripts/run_experiments.py              # 343 simulations, about 7.5 minutes on 2 cores
python scripts/run_experiments.py --quick      # short trial run
python scripts/run_experiments.py --only E1    # strategy comparison only
```

`--processes` sets the number of cores. Results are written to `results/`:

| File | Contents |
|---|---|
| `e1_runs.csv`, `e1_summary.json` | E1: 5 strategies × 30 seasons, confidence intervals, paired differences |
| `e2_twin.json` | E2: Damla with and without EnKF data assimilation |
| `e3_sensitivity.csv`, `.json` | E3: pump capacity, water delivery, climate, forecast error |
| `e4_multiyear.json` | E4: six consecutive years, well- and poorly-drained land |
| `demo/*.json` | Seasons replayed in the offline demo |

## Serverless demo

```bash
python scripts/build_demo.py
```

`dist/damla-pano-demo.html` replays recorded seasons and opens without an internet connection. `dist/artifact/` is a version of the same page that reads its data from a separate file.

## Connecting real sensors

A LoRaWAN gateway or an MQTT bridge posts readings for each plot (depth in m, volumetric water content in m³/m³). The readings replace the virtual probes in the next morning's analysis.

```bash
curl -X POST http://127.0.0.1:8000/api/ingest/A \
  -H 'Content-Type: application/json' \
  -d '{"readings": [{"depth": 0.2, "value": 0.31}, {"depth": 0.4, "value": 0.33}, {"depth": 0.6, "value": 0.34}]}'
```

The other endpoints are listed at the top of `damla/api/app.py`: `/api/state`, `/api/history`, `/api/recommendation`, `/api/stream` (Server-Sent Events), `/api/export.csv` and simulation control.

## Project structure

```text
damla/
  agro/        FAO-56 ET0, cotton and soil parameters, water-salt-groundwater budget
  sim/         weather generator, forecast service, sensor error models
  twin/        Ensemble Kalman Filter, salt tracker
  control/     conventional, scheduled and threshold rules; MILP-based MPC
  api/         Flask REST + SSE server
  web/         dashboard (HTML, CSS, JavaScript; no external libraries)
  climate.py   Şanlıurfa climate normals (Turkish State Meteorological Service) and calibration
  engine.py    daily loop, scenarios, season summary
scripts/       experiments and demo generation
tests/         58 automated tests
results/       simulation and comparison outputs
```

## Results

30 paired seasons, 15 ha, 3 plots, 1,500 m³/day pump:

| Strategy | Irrigation, mm | Seed-cotton yield, kg/da | Deep percolation, mm |
|---|---:|---:|---:|
| Conventional furrow | 1,980 | 555 | 934 |
| Scheduled drip | 1,031 | 596 | 9 |
| Sensor-threshold drip | 873 | 556 | 0 |
| **Damla (EnKF + MPC)** | **1,006** | **599** | **3** |
| Oracle (perfect information) | 989 | 600 | 0 |

1 da (decare) = 0.1 ha. These results come from a virtual field whose true parameters are hidden from the system. They should be confirmed in a trial season before use in the field.
