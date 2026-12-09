# SolarFlow AI — Data Source Statement

SolarFlow AI combines **real published data** with a **simulated factory**.
This statement lists every input, where it comes from, and how it is used.
All cost, energy, and CO₂ results produced by the prototype are simulation
outputs. They are not measurements from a real factory.

## Real data

### 1. Solar forecast — Open-Meteo

| Item | Value |
|---|---|
| Provider | Open-Meteo Forecast API, <https://open-meteo.com/> |
| Endpoint | `https://api.open-meteo.com/v1/forecast` |
| Variable | Hourly `shortwave_radiation` (global horizontal irradiance, W/m²) |
| Location | Irbid, Jordan — latitude 32.55 N, longitude 35.85 E |
| Time zone | `Asia/Amman` |
| Access | Free for non-commercial use, no API key. Data licensed under CC BY 4.0 (attribution: Open-Meteo.com) |
| How it is fetched | A live HTTP request at run time (`src/solar.py`), one day at a time |

**Conversion to PV power.** Each hourly radiation value is converted to the
power of a simulated 80 kW-peak rooftop array:

```text
solar_kw = (radiation_W_per_m2 / 1000) × 80 kW × 0.8
```

capped at 80 × 0.8 = 64 kW. The 0.8 factor is a single combined allowance
for inverter, temperature, soiling, and wiring losses. This is a deliberate
simplification: it does not model panel tilt, orientation, or shading.

**Resilience.** A successful forecast is cached for 3 hours in
`data/solar_curve.json`. If Open-Meteo cannot be reached, the system uses a
cached forecast for the same date and settings; if none exists it uses **zero
solar** and labels the curve as a fallback. It never invents a solar curve.

### 2. Electricity tariff — EMRC, Jordan

| Item | Value |
|---|---|
| Publisher | Energy & Minerals Regulatory Commission (EMRC), Jordan |
| Tariff | Time-of-use tariff for medium industry, in force since July 2024 |
| File | `data/tariff.json` |

| Period | Hours (local) | Price |
|---|---|---|
| Off-peak | 05:00–14:00 | 59 fils/kWh |
| Partial peak | 14:00–17:00 and 23:00–05:00 | 69 fils/kWh |
| Peak | 17:00–23:00 | 79 fils/kWh |

1 JOD = 1000 fils. Only the energy charge is modelled; fixed and demand
charges are left out because the schedule does not change them in this
prototype.

### 3. Grid emission factor — Jordan Ministry of Environment

| Item | Value |
|---|---|
| Value | 0.4585 kg CO₂ per kWh of grid electricity |
| Source | Jordan Ministry of Environment, National Cooling Strategy (2024) |
| File | `data/tariff.json` (`emission_factor_kg_per_kwh`) |

Solar electricity used on site is counted as zero emissions. Only grid
electricity is multiplied by the factor.

## Synthetic data

| Data | File | Notes |
|---|---|---|
| Factory | `data/factory.json` | "Demo Factory (hypothetical)" in Irbid; work hours 06:00–20:00; 80 kW-peak PV |
| Machines | `data/factory.json` | M1 10 kW / 50 units/h, M2 15 kW / 70 units/h, M3 8 kW / 40 units/h, M4 12 kW / 60 units/h |
| Orders | `data/orders.json` | 8 sample orders. `src/seed.py --start` shifts all deadlines by whole days to the demo date, keeping their spacing |
| Machine execution and meter | `src/controller.py` | Simulated in memory; no real equipment is connected |

The factory, machines, and orders were created for this prototype. They do
not represent any real company.

## How results are calculated

All arithmetic is done in Python (`src/scheduler.py`). The LLM never
calculates energy, cost, or CO₂; it only copies numbers from tool results.

For each hour of a plan:

1. Load = sum of the power of the machines running that hour.
2. Solar used = min(forecast solar kW, load). Unused solar is lost: there is no
   battery and no export.
3. Solar is shared between running jobs in proportion to their power.
4. Grid kWh = machine energy − solar share.
5. Cost (JOD) = grid kWh × tariff price for that hour ÷ 1000.
6. CO₂ (kg) = grid kWh × 0.4585.

A partial last hour of a job counts as a full machine-hour at full power.

**Baseline for comparison.** The same orders, factory, forecast, tariff, and
accounting rules, but every job starts at the earliest free machine-hour
(machines in order M1→M4) with no solar or tariff preference. The difference
between baseline and SolarFlow is a simulated saving under these assumptions.

## Limitations

- Forecasts change; the same request on a different day can give different
  numbers.
- The PV model is a single linear conversion with one loss factor.
- Machines are modelled as constant power while running.
- The factory and orders are synthetic, so the savings show the method's
  potential, not a measured result.
