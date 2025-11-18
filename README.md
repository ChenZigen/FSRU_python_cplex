FSRU-MIRP Solver and Simulation (Unified Core and Reproducible Experiments Guide)

Project Overview
- Unified solver and simulation scripts for LNG distribution planning (MIRP) in FSRU systems.
- Includes a Column Generation (CG) solver and a compact MILP baseline script (`compact_milp_cplex_indicator_export.py`).
- Supports Bertsimas–Sim robust time budget (Γ), linear/piecewise carbon pricing, FSRU rate buckets and prefix inventory, berth occupancy, and dynamic/static grouping accelerations.
- Provides an event-driven Monte Carlo simulation to validate time-window and resource feasibility out-of-sample.

Environment
- OS: Windows (console output safely handles GBK).
- Python: 3.9+ (3.10 recommended).
- Dependencies:
  - Required: `cplex` (IBM ILOG CPLEX Python API).
  - Common: `pandas` (simulation), `matplotlib` (Gantt chart plots).
  - Optional: `psutil` (benchmark scripts capture memory snapshots).
- CPLEX installation hints:
  - Install IBM ILOG CPLEX and ensure Python API is available (`pip install cplex` or point to installed site-packages).
  - If import fails, check version compatibility and `PYTHONPATH`/environment variables.

Data and Directories
- Instance data in `data/` (e.g., `P30S3M4.json`, `P30S6M7.json`, `P30S9M12.json`).
- Additional sets in `data_p60/`, `data_p120/`, and `frsu_PieceWise_data/` for larger scale and piecewise carbon price variants.
- Output directory can be set by `--outdir` (default `results/`).

Quick Start (Single Instance)
- Default parameters + MILP finalize (no baseline argument):
  - `python run_solver.py --input data/P30S3M4.json --outdir out/P30S3M4 --tag P30S3M4 --mip --gamma 0 --carbon 0`
- Enable piecewise carbon price (tiered prices with caps):
  - `python run_solver.py --input data/P30S3M4PWPrice.json --outdir out/P30S3M4 --tag P30S3M4_pw --carbon-piecewise --carbon-tiers 0.15,0.17,0.3 --carbon-caps 400,600,inf --mip --gamma 1`
- Robust chartering switch (robust span vs nominal span):
  - Robust span chartering: `--robust-charter`
  - Nominal span chartering: `--no-robust-charter`
- Grouping acceleration (dynamic grouping example):
  - `--grouping dynamic --group-size 8 --group-epoch 20 --group-anchor 4 --group-stall 2`

Script Mapping (Paper Experiments → Repo Scripts)
- Model validation on small cases (e.g., P30S3M4): use `run_solver.py` to produce `*_schedule.json` and `*_result.json`; use Gantt plot scripts to inspect vessel and berth occupancy.
- Grouping ablation (DG): use `run_solver.py` with `--grouping {all,static,dynamic}` and `--group-size`, logging runtime and column counts.
- FSRU constraints and piecewise carbon: choose instances with FSRU/piecewise carbon (e.g., `P30S3M4FSRU.json`, `P30S6M7PWPriceFSRU.json`) and compare across Γ and carbon settings.
- Out-of-sample Monte Carlo validation: first obtain schedule via `run_solver.py`, then simulate with `simulate_mc_windows_speed2.py`, evaluating tardiness, speed-up, waiting, etc.
- Batch baseline comparison (Compact MILP vs CG): use `tools/bench_list_and_run_pool.py` to generate both results for all `P*S*M*.json` under `data/` and write a summary CSV.

Reproducible Experiments (Recommended Commands)
- System table batch runs (Gamma=0..3, grouping=all):
  - `python tools/run_table_batch.py --instances P30S3M4,P30S6M7,P30S9M12 --gammas 0,1,2,3 --data-dir data --outdir out/experiments/system --time-limit 3600`
  - Dry-run only: add `--dry-run`
- Single-file baseline comparison (Compact MILP vs CG):
  - CG (Γ=0 alignment): `python run_solver.py --input data/P30S3M4.json --outdir out/P30S3M4 --tag P30S3M4_cg --mip --gamma 0 --carbon 0`
  - Compact MILP (Γ=0): `python compact_milp_cplex_indicator_export.py data/P30S3M4.json --time_limit 3600 --gap 0.01 --export_solution out/P30S3M4_compact/schedule.json`
- Batch baseline comparison (Compact MILP vs CG):
  - `python tools/bench_list_and_run_pool.py --data-dir data --concurrency 8 --threads 8 --max-cols 16`
  - Dry-run only: add `--dry-run`
  - Output: per-case results in `out/{stem}_cg_mip/` for CG and its paired Compact MILP; summary CSV saved to `out/bench_pool_summary.csv` (includes `solver_objective`, `solver_runtime_sec`, `compact_objective`, `compact_runtime_sec`, etc.).
- Piecewise vs linear carbon price:
  - Linear: `python run_solver.py --input data/P30S3M4LinearPrice.json --outdir out/P30S3M4 --tag P30S3M4_lin --no-carbon-piecewise --carbon 200 --mip --gamma 1`
  - Piecewise: `python run_solver.py --input data/P30S3M4PWPrice.json --outdir out/P30S3M4 --tag P30S3M4_pw --carbon-piecewise --carbon-tiers 0.15,0.17,0.3 --carbon-caps 400,600,inf --mip --gamma 1`
- FSRU aggregation and prefix inventory (example):
  - `python run_solver.py --input data/P30S6M7FSRU.json --outdir out/P30S6M7 --tag P30S6M7_f --mip --gamma 2`

Monte Carlo Simulation
- Prerequisite: obtain `schedule.json` via `run_solver.py` (file name `{tag}_gamma{Γ}_carbon{c}_schedule.json`).
- Single-case simulation (2000 draws, JIT recourse, tardy tolerance 0.2):
  - `python simulate_mc_windows_speed2.py --instance data/P30S3M4.json --schedule out/P30S3M4/P30S3M4_gamma0_carbon0_schedule.json --draws 2000 --seed 2025 --recourse jit --tardy-tol 0.2 --buf-fsru 0 --buf-port 0 --report out/P30S3M4/mc_report.csv --out out/P30S3M4/mc_summary.json`
- Batch simulation (walk all `*_schedule.json` under a dir):
  - `python tools/exp_mc_batch_speed2.py --schedules-dir MC_FSRUPIECEWISE_DATA --schedule-pattern "*_schedule.json" --draws 2000 --seed 2025 --recourse jit --tardy-tol 0.2 --outdir out/autoexp_mc_speed2_runs`
  - Ignore FSRU constraints: add `--ignore-fsru`
  - Safety buffers can be configured via `--buf-fsru`, `--buf-port`.

Gantt Plot and Schedule Conversion
- Plot Gantt directly from schedule (PNG):

  - `python tools/plot_gantt_from_schedule.py --schedule out/P30S3M4/P30S3M4_gamma0_carbon0_schedule.json --save images/gantt_P30S3M4.png --no-show`
- Convert `schedule.json` to compact `sample.json` structure:
  - `python convert_schedule_to_sample.py --schedule out/P30S3M4/P30S3M4_gamma0_carbon0_schedule.json --out-dir out/samples`

Output Structure (Key Files)
- Result: `{tag}_gamma{Γ}_carbon{c}_result.json`
  - Includes `objective` (LP/MILP), `runtime_sec`, `columns_total`, `iterations`, `robust_settings` (Γ), `piecewise_carbon` (tiers/caps), etc.
- Schedule: `{tag}_gamma{Γ}_carbon{c}_schedule.json`
  - Each stage contains `duration`, `speed_index` and cost breakdown (`stage_cost_ops`, `stage_cost_carbon`, `stage_cost_rent`, `stage_cost_total`).
  - Vessel info completion: `rent_day`, `bp_rate` (matched by `vessel.speedrent` based on speed index).

FAQ and Tips
- Cannot import `cplex`: ensure IBM ILOG CPLEX (with Python API) is installed and versions match; configure `PYTHONPATH` if needed.
- Large instances time/memory:
  - CG: tune down `--max-cols`, enable dynamic grouping (`--grouping dynamic --group-size k`), set `--time-limit`.
  - Compact MILP: set `--time_limit`, `--gap`, `--threads`; optionally disable FSRU buckets for quick tests (`--no_fsru_buckets`); `--presolve_off` for debugging (default on).
- Too much console output: use `--quiet` (also silences core).
- Paths: adjust paths to your local environment (examples assume repo root).

Notes
- Current baseline comparison uses `compact_milp_cplex_indicator_export.py` (Compact MILP) and `run_solver.py` (CG).
- For custom batch flows, see `tools/run_table_batch.py` and `tools/exp_mc_batch_speed2.py`.