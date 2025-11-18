# End-to-End Flow Quick Validation Module (full_pipeline_validate)

This module integrates the entire flow from data computation to PDF generation into a standalone program. It supports both CLI and API, and ensures correct display of Chinese characters in images and PDFs (UTF-8).

## Overview and Use Cases
- Scan `data/*.json`, run the solver on each case, and collect key metrics.
- Aggregate statistics (mean, std, 95% CI) and generate Chinese-labeled charts (PDF/EPS).
- Output a Markdown report and use ReportLab to compose the final PDF (Chinese fonts auto-detected).
- Suitable for quickly validating end-to-end flow readiness, demos, and regression checks.

## Inputs and Outputs
- CLI parameters:
  - `--limit`: process only the first N cases (default 1; recommended for quick verification).
  - `--outdir`: root output directory (default `out/experiments/full_validate`).
  - `--report-dir`: report output directory (default `out/report`).
  - `--concurrency`: number of concurrent threads (default 4).
- API call:
  - Use `FullPipelineRunner(PipelineOptions(...)).run()` to return a dictionary containing aggregation, figures, Markdown, and PDF paths.
- Output structure:
  - `out/experiments/full_validate/<CASE>/solver/*.json`: solver results and schedules.
  - `out/experiments/full_validate/figs/*.pdf|*.eps`: charts with Chinese labels.
  - `out/report/validate_report.md|.pdf`: validation report (Chinese displays correctly).
  - `out/experiments/full_validate/full_validate.log`: full log.

## Environment and Dependencies
- OS: Windows (recommended), or any environment supporting Python.
- Dependencies:
  - Python 3.10+; `tools/report_to_pdf.py` in the project uses ReportLab to generate PDFs.
  - Optional: at least one Chinese font installed (e.g., `Microsoft YaHei` or `SimHei`). The module auto-detects common font paths; if none are detected, it falls back to English-compatible fonts, but installing CJK fonts is recommended to ensure Chinese display in PDFs.
  - Matplotlib (for plotting; the module sets the `Agg` backend for headless environments).
- Core files unchanged: `run_solver.py`, `simulate_mc_queue.py`, `solver_core_unified.py`.

## FAQs and Chinese Encoding Handling
- Chinese garbled text in PDFs:
  - The module auto-registers CJK fonts via `_find_cjk_font()` in `tools/report_to_pdf.py` (e.g., `msyh.ttf` or `simhei.ttf`). If Chinese still appears garbled, verify system font paths or install `NotoSansCJK`/`SourceHanSansSC`.
- Chinese display issues in images:
  - The module sets Matplotlib `font.sans-serif` to prioritize Chinese and disables `axes.unicode_minus` to prevent minus-sign issues. If problems persist, check whether the environment can load the required fonts (GUI not required for generation).
- Chinese in console/logs:
  - All file writes use `encoding='utf-8'`; logs are written in UTF-8 to avoid GBK console limitations.
- LaTeX environment:
  - The module builds PDFs with ReportLab by default and does not require LaTeX. For XeLaTeX academic-style PDFs, refer to `tools/main.py` `write_latex` and `compile_pdf` (requires `xelatex` and `xeCJK`).

## Usage Examples and Tests
- Quick validation (process only the first case):
  ```
  python tools/full_pipeline_validate.py --limit 1 --concurrency 4 --outdir out/experiments/full_validate --report-dir out/report
  ```
  Generates `out/report/validate_report.pdf` and figures `objective_hist.*`, `runtime_hist.*`.
- Extend to more cases (e.g., first 5):
  ```
  python tools/full_pipeline_validate.py --limit 5 --concurrency 4
  ```
- API usage:
  ```python
  from tools.full_pipeline_validate import PipelineOptions, FullPipelineRunner
  opts = PipelineOptions(limit=3, concurrency=4)
  result = FullPipelineRunner(opts).run()
  print(result['pdf'])
  ```
- Test cases:
  - `tests/test_full_pipeline_validate.py` (newly added): verifies the modular interface and Chinese chart generation settings. For end-to-end runs, use `--limit 1`.

## Notes
- To include simulation (`simulate_mc_queue`) and more cross-dimension aggregations, see:
  - `tools/exp_fsru_compare.py` (FSRU on/off full comparison and time-dimension aggregation)
  - `tools/main.py` (system pipeline and XeLaTeX report generation)