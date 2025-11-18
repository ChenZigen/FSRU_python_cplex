# Project Execution and Reproducibility Guide

This guide targets the automated workflow to reproduce figures and data, covering environment setup, parameter explanations, execution steps, FAQs, and constraints.

## Environment and Dependencies
- OS: Windows (validated in this environment)
- Python: 3.9+ recommended (validated locally)
- Solver dependency: IBM ILOG CPLEX (Python interface `cplex`, version 22.x validated)
- Third-party libraries:
  - `matplotlib` (for plotting)
  - Others are part of the standard library

Dependency check:
- In the project root, run:
  - `python -c "import cplex; print('CPLEX OK')"`
  - `python -c "import matplotlib; print('matplotlib OK')"`

## Core Scripts and Features
- `run_solver.py`: Unified branch-and-price (column generation), supports robust parameters and linear/piecewise carbon price via CLI; outputs `*_result.json` and `*_schedule.json`.
- `simulate_mc_queue.py`: Monte Carlo queue-aware simulation (FSRU rate/inventory constraints + receiving port berthing queue). Takes configuration and schedule, outputs aggregated JSON and per-sample CSV.
- `tools/generate_all.py`: Automation for batch runs (solve + simulate + aggregate + plot), with support for reusing existing results.

## Quick Steps
1. Choose a dataset (example Block‑AB: `data/P30S9M12.json`).
2. Run the automation script to produce all results (supports parallelism):
   - `python tools/generate_all.py --config data/P30S9M12.json --outdir out/blockab --gammas 0,1,2,3 --carbons 0,0.05,0.1,0.15,0.2,0.25,0.3,0.35,0.4,0.45,0.5,0.55,0.6,0.7,0.8,0.9,1,1.1 --samples 200 --seed 2025 --queue-ports --save-formats png,eps,tiff --jobs 192`

Parallelism notes:
- `--jobs` controls the maximum number of concurrent tasks; default is the system CPU thread count (e.g., 192 here).
- Each `gamma × carbon` combination runs independently; the inner flow is "solve -> simulate".
- Note: CPLEX may also use multiple threads; with extreme concurrency (large `--jobs`), resource contention may occur. If you hit memory or license thread limits, lower `--jobs`.
  - If results already exist (`*_result.json`, `*_schedule.json`, `mc/*.json,csv` under `out/blockab`), add `--reuse` to skip recomputation.

3. Output directory structure:
   - `out/blockab/*.json`: solver results and schedule files
   - `out/blockab/mc/*.json,*.csv`: simulation aggregates and samples
   - `out/blockab/summary_agg.json,csv`: cross-`gamma`/`carbon` aggregates
   - `images/*.png|*.eps|*.tiff`: trend plots (feasibility/emissions/total cost vs. carbon price), covering vector (EPS) and print (TIFF) needs

## Parameter Guide (generate_all)
- `--config`: path to the problem instance JSON (fields aligned with the paper's method)
- `--outdir`: root output directory (default `out/blockab`)
- `--tag`: filename prefix (default `M12_P30`)
- `--gammas`: robust budget Γ list (comma-separated)
- `--carbons`: carbon price list (USD/tCO2, comma-separated)
- `--samples`: Monte Carlo sample count (recommend 200+)
- `--seed`: random seed (for reproducibility)
- `--queue-ports`: enable FSRU and receiving port FCFS queueing system
- `--time-limit`/`--max-iter`/`--max-cols`/`--rp-tol`: solver control parameters
- `--save-formats`: image save formats (`png,eps,tiff`)
- `--reuse`: reuse existing results and simulation files
- `--jobs`: concurrency (defaults to CPU thread count)
- Piecewise carbon pricing:
  - `--carbon-piecewise/--no-carbon-piecewise`: enable/disable piecewise carbon cost (by vessel)
  - `--carbon-tiers`: list of tier prices τ (comma-separated, e.g., `0.15,0.17,0.30`)
  - `--carbon-caps`: capacity for each tier Δ (comma-separated; last tier can be `inf`)
- Plot extensions:
  - `--gantt`: auto-generate Gantt figures from real `*_schedule.json`
  - `--gantt-formats`: Gantt save formats (default `png,eps`)
- Block‑C batch:
  - `--blockc-configs`: comma-separated list of JSON config paths
  - `--blockc-outcsv`: Block‑C aggregate CSV output path (defaults under `outdir`)

## Direct Runs (Single Item)
- Quick solver test:
  - `python run_solver.py --input data/P30S3M4.json --outdir out --tag quick --time-limit 60 --max-iter 10 --max-cols 2 --rp-tol 1e-6 --carbon 0.3`
- Quick simulation test (reuse historical schedule):
  - `python simulate_mc_queue.py --config data/P30S9M12.json --solution data/BLOCKABresults/M12_P30_gamma0_carbon0.3_schedule.json --samples 50 --seed 2025 --queue-ports --out data/BLOCKAB_MC/test_M12_P30_gamma0_carbon0.3_mc_summary.json --csv data/BLOCKAB_MC/test_M12_P30_gamma0_carbon0.3_mc_samples.csv --carbon 0.3`

## Paper Consistency and Output Tables
- `summary_agg.csv` provides key metrics across `gamma` and `carbon`:
  - `feasibility_rate`, `avg_emission`, `avg_total_cost`, `avg_fuel_cost`, `avg_charter_cost`, `avg_wait_*`, `highspeed_share`, `lng_share`
- This can directly serve as the data source for paper figures; both tables and figures can be derived from it.

New plots and aggregates:
- High-speed share and LNG share (by carbon price): `images/blockb_highspeed_share_vs_carbon.*` and `images/blockb_lng_share_vs_carbon.*`
- Gantt figure: `images/gantt_<tag>_gammaX_carbonY.*`
- Block‑C aggregated CSV: `out/<...>/blockc_scaling_agg.csv` (columns include `objective/runtime_sec/iterations/columns_total/carbon_price`)

## FAQ and Debugging
- `cplex` not installed or license issues:
  - Install IBM ILOG CPLEX and configure the Python API; ensure `python -c "import cplex"` works.
- Long runtime or column generation stalling:
  - Adjust `--time-limit`, `--max-iter`, `--max-cols`, or relax `--rp-tol`.
- Plots not generated:
  - Check `matplotlib` installation; confirm `out/blockab/summary_agg.json,csv` are written.
- Significant FSRU constraint violations (simulation):
  - Validate `params.fsru` fields (`bucket_hours/rate_max/inventory_initial/inflow_by_bucket`) and whether they match task volume/tempo.

## Known Limitations and Notes
- Historical script `python_fsrumod` is for limited reference only: it has version management conflicts and potential defects; do not reuse its implementation directly.
- The automation script now supports batch piecewise carbon pricing (by vessel): via `--carbon-piecewise/--carbon-tiers/--carbon-caps` in `generate_all.py`, passed through to the solver and simulator.
- Extensions: high-speed/LNG share plots and Gantt auto-generation; if you need more figures, add aggregation and plotting logic in `tools/generate_all.py` as needed.

## Directory Reference
- `data/`: experiment instances (JSON)
- `images/`: plot outputs (EPS/TIFF added here)
- `out/`: batch and aggregation outputs (generated by this script)
- `legacy_data/`: historical results and aggregates (use with caution; reference only)

---
If you need to extend plot types or table metrics, add aggregation items and plotting logic in `tools/generate_all.py`, and keep naming consistent with the paper.