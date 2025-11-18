# FSRU On/Off Full-Batch Comparison Guide

This guide explains how to use `tools/exp_fsru_compare.py` to run on/off FSRU mode comparison experiments across the full dataset, and produce multi-dimensional aggregations and figures.

## Goals and Scope
- Supports all JSON instances under `data/`.
- Two modes: `FSRU on` and `FSRU off`. The script robustly toggles the control flags in JSON (`fsru_enable`, `params.fsru_enable`, or `params.fsru.enable`).
- Core files remain unchanged: `run_solver.py`, `simulate_mc_queue.py`, `solver_core_unified.py`.

## Usage

### Basic Command
```
python tools/exp_fsru_compare.py --runs 200 --seed 123 --outdir out/experiments/fsru_compare
```

Parameter notes:
- `--runs`: number of simulation samples (default 200).
- `--seed`: random seed for simulation (default 123) to ensure reproducibility.
- `--outdir`: root output directory (default `out/experiments/fsru_compare`).
- `--limit`: process only the first N cases (for testing, optional).
- Jitter and thresholds (aligned with `simulate_mc_queue.py`):
  - `--sea-delay-pct` (default 0.20), `--port-delay-pct` (default 0.15)
  - `--allow-early` and `--early-pct` (default 0.05)
  - `--delay-dist`: `uniform|triangular|normal_pos`
  - `--max-wait-fsru`, `--max-wait-rcv` (default 24 hours)
  - `--extra-horizon-slack` (default 72 hours)
  - `--respect-load-wait` (preserve nominal `load_wait` stage)

### Workflow
1. Iterate `data/*.json` and write two config copies per case: `on` and `off`.
2. Call `run_solver.py` to produce `*_result.json` and `*_schedule.json`.
3. Call `simulate_mc_queue.py` to produce Monte Carlo summaries `*_mc_summary.json` and details `*_mc_detail.csv`.
4. Output cross-case aggregations and conditional statistics by time dimension.

## Output Structure
```
out/experiments/fsru_compare/
  <CASE>/
    on/
      solver/*.json
      mc/<CASE>_on_mc_summary.json
      mc/<CASE>_on_mc_detail.csv
    off/
      solver/*.json
      mc/<CASE>_off_mc_summary.json
      mc/<CASE>_off_mc_detail.csv
  agg_case.csv        # cross-case/mode aggregation (solver + simulation key metrics)
  agg_case.json       # same (JSON), for programmatic consumption
  agg_hour.csv        # conditional aggregation by hourly buckets (finish time and waits)
  agg_day.csv         # by day buckets
  agg_week.csv        # by week buckets
  fsru_compare.log    # detailed log
```

### Aggregated Fields (agg_case.csv)
- Base dimensions: `case, mode, P, S, M` (P/S/M parsed from filename like `P30S9M12`)
- Solver metrics: `objective, runtime_sec, columns_total, iterations`
- Simulation metrics (means):
  - `feasibility_share`
  - `fsru_total_wait_mean, rcv_total_wait_mean`
  - `fsru_max_wait_mean, rcv_max_wait_mean`
  - `fsru_peak_conc_mean` (FSRU peak concurrency)
  - `last_finish_time_mean`

### Time-Dimension Aggregations (agg_hour/agg_day/agg_week.csv)
- Based on `last_finish_time` (hours) from each run in `mc_detail.csv`:
  - `bucket`: time bucket (hour/day/week)
  - `count`: number of samples in the bucket
  - `twf_mean/twr_mean`: conditional mean of FSRU/receiving port waits
  - `lft_mean`: conditional mean of finish time

Note: The current simulation output does not include per-bucket time series of send/wait trajectories, so we use conditional distributions of finish times and waits for robust time-dimension analysis. For finer-grained time series, you can extend an independent simulation statistics reader to reconstruct approximate trajectories from schedules without modifying core files.

## Visualization Script (recommended)
You can use `tools/plot_fsru_compare.py` to read `agg_case.csv` and time aggregation CSVs to produce comparison plots:
- Feasibility bar comparison (on/off).
- Distributions and box plots of wait metrics.
- Finish time distributions and trends (hour/day/week).

## Reproducibility and Intermediate Results
- All intermediate results are saved by case and mode layers to facilitate tracing and cross-analysis.
- Setting `--seed` ensures simulation reproducibility; the solver implementation is deterministic (if randomness is introduced, follow its own control parameters).

## FAQ
- If a case is missing in `agg_case.csv`, check the corresponding `solver` and `mc` files under the directory and error messages in `fsru_compare.log`.
- To limit the test scope, use `--limit N` to process only the first N cases.

## Next Steps
- Include this experiment in CI nightly runs to periodically generate aggregations and plots.
- Extend business dimension parsing (e.g., ports/vessel types from JSON fields) to enhance cross-analysis interpretability.