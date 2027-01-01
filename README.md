# Damla

[![Tests](https://github.com/YSerhatTemel/Damla/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/YSerhatTemel/Damla/actions/workflows/tests.yml)

English · [Türkçe](README.tr.md)

Damla (Turkish for "drop") is a decision-support system that makes daily irrigation decisions for cotton in the Harran Plain, south-eastern Türkiye. Every morning it reads the soil-moisture probes, updates its digital twin with an Ensemble Kalman Filter, solves a 7-day irrigation plan within pump capacity with model-predictive control (MILP), and applies only today's decision. It is a graduation-project prototype: the field, the weather and the sensors are simulated, and it has not been tried in a real field yet.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/dashboard-dark.png">
  <img src="docs/dashboard-light.png" alt="The dashboard's Today tab, in Turkish: the decision of the day (give plot B 22 mm), the soil water of the three plots and the 7-day irrigation plan">
</picture>

**[Open the demo in your browser](https://yserhattemel.github.io/Damla/dist/damla-pano-demo.html)**: it replays recorded seasons, with nothing to install. The dashboard is in Turkish.

## Installation

Requires Python 3.10 or newer.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt    # numpy, scipy, flask, pytest
```

Damla can also be installed as a package: `pip install -e .` adds the `damla` command (`damla --warmup 75`). To reproduce the experiment numbers exactly, install the tested versions with `pip install -r requirements-lock.txt` (see [Experiments](#experiments)).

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
| `--token` | none; generated with `--host` | Key needed to change the simulation; can also be set with the `DAMLA_TOKEN` environment variable |
| `--results` | `results/` | Folder with the experiment results shown in the **Stratejiler** tab; can also be set with the `DAMLA_RESULTS_DIR` environment variable |

`--host 0.0.0.0` lets other devices on your network open the dashboard, for example a phone. The server then prints an address that ends with a key, `/#anahtar=...`; replace `0.0.0.0` with the network address of the computer. Pages opened without the key can only watch. The connection is not encrypted, so use this only on a network you trust.

The dashboard has three tabs, labelled in Turkish: **Bugün** (today: decisions, plots and the 7-day plan), **Sezon** (season: soil moisture, irrigation, groundwater and salinity charts) and **Stratejiler** (strategies: summary of the 30-season experiment, a comparison with well-tuned rules, and fields that deviate from the model). It also works on a phone.

The numbers on the dashboard are ones the system would also know in a real field: decisions, measurements and the digital twin's estimates. The hidden values of the virtual field appear only in the curves labelled "Gerçek (simülasyon)" (actual value, simulation). The yield, percolation and stress days in the season summary are estimates too, so they can differ from the actual values in the experiment tables.

## Tests

```bash
python -m pytest
node --test tests/dashboard.test.js    # the dashboard; needs Node.js 18 or newer, no packages
```

The 138 Python tests run in a minute or two. They check FAO-56 worked examples, water and salt mass conservation, EnKF and MPC behaviour, the end-to-end simulation, the API, the experiment statistics, and that the recorded E1, E5 and E6 results can still be reproduced. The 7 dashboard tests draw every recorded season without a browser and press the buttons against a fake server. GitHub Actions runs all of them on every push: on Linux with Python 3.10 and 3.14, and on Windows with the versions in `requirements-lock.txt`. It also installs the package and opens its dashboard.

## Experiments

```bash
python scripts/run_experiments.py              # 4,063 simulations; about 40 minutes on a laptop on battery
python scripts/run_experiments.py --quick      # short trial run, writes to results/quick/
python scripts/run_experiments.py --only E1    # strategy comparison only
```

`--processes` sets how many simulations run at the same time; the default is half the number of logical processors. The results do not depend on this number or on the speed of the computer. They are written to `results/`, or to the folder given with `--out`:

| File | Contents |
|---|---|
| `e1_runs.csv`, `e1_summary.json` | E1: 5 strategies × 30 seasons, confidence intervals, paired differences |
| `e2_twin.json` | E2: Damla with and without EnKF data assimilation |
| `e3_sensitivity.csv`, `.json` | E3: pump capacity, water delivery, climate, forecast error |
| `e4_multiyear.json` | E4: six consecutive years, well- and poorly-drained land |
| `e5_rival_runs.csv`, `e5_rival.json` | E5: well-tuned rules; the schedule with 10 factors, the threshold rule with 10 triggers, read from the raw probes and from the digital twin. Takes its Damla seasons from E1 and E3 |
| `e6_mismatch_runs.csv`, `e6_mismatch.json` | E6: the comparison of E5, and Damla without data assimilation, in virtual fields that deviate from the model |
| `demo/*.json` | Seasons replayed in the offline demo |
| `provenance.json` | The environment each experiment was run in: git commit, Python, NumPy and SciPy versions |

The recorded results were produced in the `requirements-lock.txt` environment; run the experiments in the same environment to reproduce the numbers exactly. The MPC solves a MILP with the HiGHS solver inside SciPy, and SciPy versions can choose different, equally good plans. The results of Damla and the oracle therefore change from version to version. Compared with earlier recordings made with another SciPy version, the irrigation of a single E1 season differed by up to 5.6% and its yield by up to 0.5%, while their 30-season means stayed within 0.1%. The yield differences in E5 moved by up to 1.7 kg/da. The rule-based strategies are identical in every version.

One setting makes the MPC about twice as fast: `ScenarioConfig(mpc_weights={"feasibility_jump": False})`. It is not the default because it picks a different but equally good plan in about 0.3% of the solves; the experiments do not use it either.

The rules can also be tuned in a scenario. The defaults below are the rules used in E1:

```python
ScenarioConfig(strategy="takvim", calendar_factor=1.0)       # multiple of the water need in the table
ScenarioConfig(strategy="esik", threshold_trigger=1.0,       # irrigate at this fraction of the stress limit
               threshold_source="sonda")                     # "sonda": raw reading, "ikiz": the digital twin's estimate
```

## Serverless demo

```bash
python scripts/build_demo.py
```

`dist/damla-pano-demo.html` replays recorded seasons and opens without an internet connection. `dist/artifact/` is a version of the same page that reads its data from a separate file.

## Sending real probe readings

A LoRaWAN gateway or an MQTT bridge can post the readings of each plot (depth in m, volumetric water content in m³/m³). The next morning's analysis uses them.

```bash
curl -X POST http://127.0.0.1:8000/api/ingest/A \
  -H 'Content-Type: application/json' \
  -d '{"readings": [{"depth": 0.2, "value": 0.31}, {"depth": 0.4, "value": 0.33}, {"depth": 0.6, "value": 0.34}]}'
```

From the first reading on, the virtual probes of that plot are switched off until the season is reset. On a day without readings, the digital twin relies on its model alone and the dashboard says so. A server with a key also needs `-H 'Authorization: Bearer <key>'`.

This is enough to try out probes and a gateway, but not to irrigate a real field. Three things are still missing for that:

- measured weather, groundwater level and soil salinity, and a real forecast; all of these are simulated,
- a record of the irrigation that was really applied; Damla assumes that its decision was carried out,
- permanent storage; the season is kept in memory and is lost when the server stops.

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
tests/         138 Python tests and 7 dashboard tests
docs/          screenshots
.github/       GitHub Actions workflow that runs the tests on every push
results/       simulation and comparison outputs
```

## Results

30 paired seasons, 15 ha, 3 plots, 1,500 m³/day pump:

| Strategy | Irrigation, mm | Seed-cotton yield, kg/da | Deep percolation, mm |
|---|---:|---:|---:|
| Conventional furrow | 1,980 | 555 | 934 |
| Scheduled drip | 1,031 | 596 | 9 |
| Sensor-threshold drip | 873 | 556 | 0 |
| **Damla (EnKF + MPC)** | **1,005** | **600** | **2** |
| Oracle (perfect information) | 989 | 600 | 0 |

1 da (decare) = 0.1 ha.

E2 measures what the digital twin contributes. Compared with a Damla that does not correct its estimate with the sensor readings, Damla with the EnKF used 16 mm less water on average over 30 seasons [2, 30] and yielded 2.5 kg/da more [1.1, 3.9]. Square brackets are 95% confidence intervals.

### Against well-tuned rules

In the table above, the scheduled and threshold rules ran with a single setting. The threshold rule in particular is a weak rival: it does not start irrigating until the crop is under stress. E5 therefore tries each rule with ten settings and, in every season, compares Damla's yield with the yield the rule would get **with the same amount of water**. The values are Damla's yield difference (kg/da):

| Condition | Seasons | vs. schedule | vs. threshold, raw probes | vs. threshold, digital twin |
|---|---:|---:|---:|---:|
| Base: water every day, 1,500 m³/day pump | 30 | +5.9 [4.6, 7.2] | +4.4 [3.3, 5.4] | +0.9 [0.4, 1.5] |
| Water 5 days a week | 10 | +4.6 [1.7, 7.6] | +19.2 [16.5, 21.9] | +14.3 [11.8, 16.8] |
| 1,000 m³/day pump | 10 | −1.4 [−4.6, 1.8] | +15.1 [11.6, 18.5] | +11.3 [8.8, 13.8] |
| Akçakale: hotter and drier | 10 | +1.3 [−1.3, 4.0] | +12.7 [9.9, 15.5] | +6.5 [4.4, 8.7] |

With water five days a week, Damla clearly beat the threshold rules. Its lead over the schedule is borderline: the interval excludes zero, but p = 0.06 when the 12 comparisons are considered together (Holm correction). With the weak pump and in the Akçakale climate, no difference from a well-tuned schedule could be shown: the interval includes zero. In the base case, the threshold rule that reads Damla's digital twin also comes very close to Damla.

The weak point of the rules is their tuning. To use as much water as Damla, the factor had to lie between ×0.98 and ×1.66 and the trigger between 36% and 67%, depending on the condition. They were chosen for this comparison by looking at the results; in the field they are not known in advance. Damla ran with the same settings in all four conditions.

### When the field does not follow the model

In the experiments above, the virtual field obeys the same equations as the digital twin. Only its soil limits, crop coefficient and sensor errors differ, and these are hidden from the system. A real field will also behave differently. In E6 the field therefore deviates from the model in five ways, and neither Damla nor the rules are told. The sizes of the deviations are assumptions made before the first run; they were not measured in Harran. The comparison is the same as above, over 10 seasons:

| The virtual field | Damla's yield, kg/da | vs. schedule | vs. threshold, raw probes | vs. threshold, digital twin |
|---|---:|---:|---:|---:|
| Roots reach 0.9 m instead of 1.2 m | 599 | +7.8 [4.0, 11.5] | +6.6 [4.5, 8.7] | +0.9 [−0.1, 1.9] |
| Stress starts when 50% of the available water is used up, not 65% | 588 | +7.4 [4.2, 10.5] | +10.5 [7.1, 13.8] | +2.8 [0.3, 5.3] |
| The crop develops 10 days ahead of the calendar | 599 | +12.2 [9.5, 15.0] | +7.3 [4.5, 10.1] | +4.7 [3.0, 6.4] |
| 15% of the irrigation runs past the roots through cracks | 597 | +4.1 [1.3, 6.9] | +11.0 [8.9, 13.1] | +4.0 [2.2, 5.8] |
| The upper soil, where the probes are, is wetter than the soil below it | 592 | +4.6 [2.1, 7.1] | +7.9 [6.0, 9.7] | −0.5 [−3.3, 2.4] |
| All five together | 563 | +7.3 [4.5, 10.0] | +11.1 [7.6, 14.5] | +6.4 [3.6, 9.2] |

Damla stayed ahead of the schedule and of the raw-probe threshold in every case. Against the threshold rule that reads its digital twin, the difference is clear in three cases: early development, cracks, and all five together. In the other three, no difference could be shown when the 18 comparisons are considered together.

Staying ahead of the rules does not make the deviations harmless:

- With all five together, Damla harvested 563 kg/da with 1,120 mm of water. When the model was right, the same ten seasons gave 600 kg/da with 990 mm. Damla irrigated too little: a schedule with the factor ×2.5 harvested 588 kg/da, with 1,456 mm.
- The probes helped most where the field used more water than the model expected. Compared with a Damla that does not correct its estimate, they added 17 kg/da with early development, 22 kg/da with cracks and 35 kg/da with all five together.
- The probes can also mislead. With a wetter upper soil, and with stress that starts earlier, the corrected Damla irrigated about 50 mm less and harvested about 6 kg/da less than the uncorrected one. These two losses are borderline: their intervals reach to about zero.

All results on this page come from a virtual field. They should be confirmed in a trial season before use in the field.

## References

- Akın, S., & Şimşek, M. (2021). Harran Ovası'nda çiftçi koşullarında sulamadan dönen sularda kalite-kantitenin izlenmesi ve su uygulama randımanın saptanması. *Ege Üniversitesi Ziraat Fakültesi Dergisi*, 58(3), 365–376. https://doi.org/10.20289/zfdergi.668163 (conventional furrow irrigation and the farmers' yield)
- Allen, R. G., Pereira, L. S., Raes, D., & Smith, M. (1998). *Crop evapotranspiration: Guidelines for computing crop water requirements*. FAO Irrigation and Drainage Paper 56. https://www.fao.org/4/x0490e/x0490e00.htm (reference evapotranspiration, crop and soil parameters, water stress, effect of salinity, yield)
- Evensen, G. (2003). The Ensemble Kalman Filter: Theoretical formulation and practical implementation. *Ocean Dynamics*, 53, 343–367. https://doi.org/10.1007/s10236-003-0036-9 (digital twin)
- Huangfu, Q., & Hall, J. A. J. (2018). Parallelizing the dual revised simplex method. *Mathematical Programming Computation*, 10(1), 119–142. https://doi.org/10.1007/s12532-017-0130-5 (HiGHS, the solver of the irrigation plan)
- Kum, G. (2022). Yarıkurak sahalarda referans evapotranspirasyonun (ETo) alansal dağılımı ve zamansal değişimi: Şanlıurfa örneği. *Türk Coğrafya Dergisi*, 80, 87–96. https://doi.org/10.17211/tcd.1116059 (calibration of humidity and wind)
- Richardson, C. W. (1981). Stochastic simulation of daily precipitation, temperature, and solar radiation. *Water Resources Research*, 17(1), 182–190. https://doi.org/10.1029/WR017i001p00182 (weather generator)
- Turkish State Meteorological Service (MGM). Climate normals of Şanlıurfa, 1929–2025. https://www.mgm.gov.tr/Veridegerlendirme/Il-Ve-Ilceler-Istatistik.Aspx?m=SANLIURFA (temperature, sunshine, rainfall)

## License

[MIT](LICENSE)
