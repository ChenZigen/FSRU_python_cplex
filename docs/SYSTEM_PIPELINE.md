# System Experiment Pipeline Guide

This guide covers tool entry relocation, CLI and batch-processing extensions, while keeping zero changes to core files.

## Entry Point Changes
- Migration: `main.py` moved from the project root to `tools/main.py`.
- The command-line interface remains unchanged (same arguments). Examples:
  - Generate experiment plan: `python tools/main.py --plan-only`
  - Full batch run: `python tools/main.py --time-limit 60 --max-iter 10 --max-cols 2 --rp-tol 1e-6 --carbon 0.3 --gamma 0.0`

## Data Processing Capabilities
- Automatically scans all `.json` files under `data/` (currently no fewer than 24 cases), and processes/solves them one by one.
- Output structure:
  - Preprocessing: `out/experiments/system/data_preprocessed/`
  - Results: `out/experiments/system/results/<basename>/`
  - Summary: `out/experiments/system/summary.json`
  - Figures: `out/experiments/system/figs/*.pdf|*.eps`
  - Report: `out/report/system_report.tex` (PDF generated if `xelatex` is available)
  - Benchmarks: `out/experiments/system/benchmarks.csv`

## Compatibility with generate_all
- Preserve `tools/generate_all.py` as-is; no changes.
- The system pipeline adopts the same style and logging. The added multi-dataset batch processing does not affect the original single-file mode.

## Quality and Performance
- Log: `out/experiments/system/pipeline.log`
- Retry and rollback: each case retries up to 3 times; on failure, incomplete output directories are cleaned; subsequent cases are unaffected.
- Concurrency: dynamic concurrency (initially 48), adaptively adjusted based on CPU/memory usage.
- Reports: figures are high-resolution PDF/EPS; LaTeX template uses XeLaTeX.

## Notes
- Do not modify core files: `run_solver.py`, `simulate_mc_queue.py`, `solver_core_unified.py`.
- To extend supported case sets, add `.json` files under `data/`, or maintain composite datasets in `tools/templates/` and use `tools/generate_all.py`.