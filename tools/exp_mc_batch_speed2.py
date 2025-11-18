import argparse
import json
import os
import sys
import subprocess
import csv
import ast
import re
from pathlib import Path
from typing import Optional


def _result_path_from_schedule(schedule_path: Path) -> Path:
    """Given a schedule.json path, infer the same-tag result.json path.

    Naming convention: <tag>_schedule.json -> <tag>_result.json.
    If the suffix does not match, fall back to appending _result.json to the stem.
    """
    name = schedule_path.name
    if name.endswith("_schedule.json"):
        res_name = name.replace("_schedule.json", "_result.json")
        return schedule_path.with_name(res_name)
    return schedule_path.with_name(f"{schedule_path.stem}_result.json")


def read_opt_total_cost(schedule_path: Path) -> Optional[float]:
    """Read optimization total cost (objective) from result.json alongside the schedule.

    Returns None if missing or parsing fails.
    """
    res_path = _result_path_from_schedule(schedule_path)
    if not res_path.exists():
        return None
    try:
        with res_path.open('r', encoding='utf-8') as f:
            payload = json.load(f)
        obj = payload.get('objective')
        return float(obj) if obj is not None else None
    except Exception:
        return None

def read_opt_total_emission(schedule_path: Path) -> Optional[float]:
    """Read optimized plan total emissions (aggregation.total_emission) from result.json.

    Returns None if missing or parsing fails.
    """
    res_path = _result_path_from_schedule(schedule_path)
    if not res_path.exists():
        return None
    try:
        with res_path.open('r', encoding='utf-8') as f:
            payload = json.load(f)
        agg = payload.get('aggregation') or {}
        emis = agg.get('total_emission')
        return float(emis) if emis is not None else None
    except Exception:
        return None


def read_opt_runtime_sec(schedule_path: Path) -> Optional[int]:
    """Read optimization runtime (runtime_sec) from schedule.json, return integer seconds.

    Returns None if missing or parsing fails.
    """
    try:
        with schedule_path.open('r', encoding='utf-8') as f:
            doc = json.load(f)
        # Compatible with two structures: top-level runtime_sec or meta.runtime_sec
        rs = doc.get('runtime_sec')
        if rs is None:
            rs = (doc.get('meta') or {}).get('runtime_sec')
        if rs is None:
            return None
        try:
            return int(float(rs))
        except Exception:
            return None
    except Exception:
        return None


def find_schedules(schedules_dir: Path, pattern: str):
    if not schedules_dir.exists() or not schedules_dir.is_dir():
        raise FileNotFoundError(f"Schedules dir not found: {schedules_dir}")
    return sorted(schedules_dir.glob(pattern))


def read_instance_from_schedule(schedule_path: Path):
    # Expect schedule JSON has meta.input like: "data\\P30S15M20.json"
    with schedule_path.open('r', encoding='utf-8') as f:
        doc = json.load(f)
    meta = doc.get('meta', {})
    instance_rel = meta.get('input')
    tag = meta.get('tag')
    if not instance_rel:
        raise ValueError(f"'meta.input' missing in schedule: {schedule_path}")
    return instance_rel, tag


def ensure_dir(p: Path):
    p.mkdir(parents=True, exist_ok=True)


def build_paths(base_outdir: Path, tag: str, schedule_path: Path):
    # Place outputs under out/<cases>/<tag>/
    case_dir = base_outdir / 'cases' / (tag or schedule_path.stem.replace('_schedule', ''))
    ensure_dir(case_dir)
    base_name = (tag or schedule_path.stem.replace('_schedule', ''))
    report_csv = case_dir / f"{base_name}_mc_detail.csv"
    summary_json = case_dir / "summary.json"
    return case_dir, report_csv, summary_json


def run_one(schedule_path: Path, instance_rel: str, tag: str, args):
    case_dir, report_csv, summary_json = build_paths(args.outdir, tag, schedule_path)

    cmd = [
        sys.executable,
        str(Path.cwd() / 'simulate_mc_windows_speed2.py'),
        '--instance', instance_rel,
        '--schedule', str(schedule_path),
        '--draws', str(args.draws),
        '--seed', str(args.seed),
        '--recourse', str(args.recourse),
        '--tardy-tol', str(args.tardy_tol),
        '--buf-fsru', str(args.buf_fsru),
        '--buf-port', str(args.buf_port),
        '--report', str(report_csv),
        '--out', str(summary_json)
    ]
    if args.ignore_fsru:
        cmd.append('--ignore-fsru')

    stdout_path = case_dir / 'stdout.txt'
    stderr_path = case_dir / 'stderr.txt'

    if args.dry_run:
        print(f"[DRY] Would run: {subprocess.list2cmdline(cmd)}")
        return 0

    print(f"[CMD] {subprocess.list2cmdline(cmd)}")
    with stdout_path.open('w', encoding='utf-8', errors='ignore') as out_f, stderr_path.open('w', encoding='utf-8', errors='ignore') as err_f:
        print(f"[RUN] {schedule_path.name} -> tag={tag} report={report_csv}")
        completed = subprocess.run(cmd, stdout=out_f, stderr=err_f)
        return completed.returncode


def parse_summary_from_text(text: str):
    # Expect a line like: MC summary: { 'draws': ..., 'tardy_tol': ... }
    for line in text.splitlines():
        if 'MC summary:' in line:
            try:
                _, payload = line.split('MC summary:', 1)
                payload = payload.strip()
                # Use ast to parse python dict representation
                return ast.literal_eval(payload)
            except Exception:
                continue
    return None


def read_case_summary(case_dir: Path):
    # Read summary from JSON written by simulate_mc_windows_speed2.py (--out)
    json_path = case_dir / 'summary.json'
    if not json_path.exists():
        return None
    try:
        with json_path.open('r', encoding='utf-8') as f:
            payload = json.load(f)
        # The JSON has shape {"config": {...}, "summary": {...}}
        return payload.get('summary')
    except Exception:
        return None


def write_agg_csv(rows, outdir: Path):
    # Decide whether to show buffer columns: hide if all rows are 0 or missing
    has_nonzero_buf = (
        any([(r.get('buf_fsru') or 0.0) != 0.0 for r in rows]) or
        any([(r.get('buf_port') or 0.0) != 0.0 for r in rows])
    )

    columns = [
        'tag','opt_runtime_sec','draws','seed','recourse','tardy_tol',
        'feasible_rate_strict','feasible_rate_tol','avg_on_time_leg_rate',
        'on_time_leg_rate_p50','on_time_leg_rate_p90',
        'late_leg_count_p50','late_leg_count_p90','late_leg_count_p95',
        'avg_tardy_per_late_leg','p95_tardy_unload_sum',
        'avg_wait_fsru','avg_wait_port',
        'avg_speedup_out','avg_speedup_ret','avg_legs',
    ]
    if has_nonzero_buf:
        columns += ['buf_fsru','buf_port']
    columns += [
        # Added: total cost & emission statistics (mean and 95% CI)
        'total_cost_mean','total_cost_ci95_low','total_cost_ci95_high',
        'total_emission_mean','total_emission_ci95_low','total_emission_ci95_high',
        # Added: makespan statistics (mean and 95% CI)
        'final_completion_time_mean','final_completion_time_ci95_low','final_completion_time_ci95_high',
        # Added: optimized total cost (from result.json objective)
        'opt_total_cost',
        # Added: optimized total emissions (from result.json aggregation.total_emission)
        'opt_total_emission'
    ]
    # Sort before writing: ascending by numeric P, S, M, g
    def _psmg_from_tag(tag: str):
        try:
            t = str(tag)
            m_psm = re.search(r"P(\d+)S(\d+)M(\d+)", t)
            p = int(m_psm.group(1)) if m_psm else 10**9
            s = int(m_psm.group(2)) if m_psm else 10**9
            m = int(m_psm.group(3)) if m_psm else 10**9
            m_g = re.search(r"g(\d+)", t)
            g = int(m_g.group(1)) if m_g else 10**9
            return (p, s, m, g)
        except Exception:
            return (10**9, 10**9, 10**9, 10**9)

    rows = sorted(rows, key=lambda r: _psmg_from_tag(r.get('tag')))

    csv_path = outdir / 'summary_agg_speed2.csv'
    with csv_path.open('w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        def _pct(x):
            try:
                return f"{float(x) * 100:.2f}%"
            except Exception:
                return x
        for r in rows:
            # Extract cost and emission metrics from nested statistics
            tc = (r.get('total_cost_mc') or {})
            te = (r.get('total_emission_mc') or {})
            mk = (r.get('final_completion_time_mc') or {})
            row_items = [
                r.get('tag'), r.get('opt_runtime_sec'), r.get('draws'), r.get('seed'), r.get('recourse'), r.get('tardy_tol'),
                _pct(r.get('feasible_rate_strict')), _pct(r.get('feasible_rate_tol')), _pct(r.get('avg_on_time_leg_rate')),
                _pct(r.get('on_time_leg_rate_p50')), _pct(r.get('on_time_leg_rate_p90')),
                r.get('late_leg_count_p50'), r.get('late_leg_count_p90'), r.get('late_leg_count_p95'),
                r.get('avg_tardy_per_late_leg'), r.get('p95_tardy_unload_sum'),
                r.get('avg_wait_fsru'), r.get('avg_wait_port'),
                r.get('avg_speedup_out'), r.get('avg_speedup_ret'), r.get('avg_legs'),
            ]
            if has_nonzero_buf:
                row_items += [r.get('buf_fsru'), r.get('buf_port')]
            row_items += [
                tc.get('mean'), tc.get('ci95_low'), tc.get('ci95_high'),
                te.get('mean'), te.get('ci95_low'), te.get('ci95_high'),
                mk.get('mean'), mk.get('ci95_low'), mk.get('ci95_high'),
                r.get('opt_total_cost'), r.get('opt_total_emission')
            ]
            writer.writerow(row_items)
    return csv_path


def verify_individual_run(schedule_path: Path, instance_rel: str, tag: str, args, expected_row: dict):
    # Build the same command and run, capturing stdout
    case_dir, report_csv, summary_json = build_paths(args.outdir, tag, schedule_path)
    cmd = [
        sys.executable,
        str(Path.cwd() / 'simulate_mc_windows_speed2.py'),
        '--instance', instance_rel,
        '--schedule', str(schedule_path),
        '--draws', str(args.draws),
        '--seed', str(args.seed),
        '--recourse', str(args.recourse),
        '--tardy-tol', str(args.tardy_tol),
        '--buf-fsru', str(args.buf_fsru),
        '--buf-port', str(args.buf_port),
        '--report', str(report_csv),
        '--out', str(summary_json)
    ]
    if args.ignore_fsru:
        cmd.append('--ignore-fsru')
    print(f"[RE-RUN CMD] {subprocess.list2cmdline(cmd)}")
    completed = subprocess.run(cmd, capture_output=True, text=True)
    summary = parse_summary_from_text(completed.stdout or '')
    if summary is None:
        print(f"[VERIFY] {tag}: summary not found in stdout")
        return False

    # Compare fields with tolerance for floats
    def eq(a, b, tol=1e-9):
        try:
            if isinstance(a, float) or isinstance(b, float):
                return abs(float(a) - float(b)) <= tol
            return a == b
        except Exception:
            return a == b

    keys = [
        'draws','tardy_tol','feasible_rate_strict','feasible_rate_tol','avg_on_time_leg_rate',
        'on_time_leg_rate_p50','on_time_leg_rate_p90','late_leg_count_p50','late_leg_count_p90','late_leg_count_p95',
        'avg_tardy_per_late_leg','p95_tardy_unload_sum','avg_wait_fsru','avg_wait_port',
        'avg_speedup_out','avg_speedup_ret','avg_legs'
    ]
    if (float(getattr(args, 'buf_fsru', 0.0)) != 0.0) or (float(getattr(args, 'buf_port', 0.0)) != 0.0):
        keys += ['buf_fsru','buf_port']
    ok = True
    for k in keys:
        if not eq(summary.get(k), expected_row.get(k)):
            print(f"[MISMATCH] {tag} field {k}: batch={expected_row.get(k)} vs rerun={summary.get(k)}")
            ok = False
    if ok:
        print(f"[VERIFY OK] {tag} matches aggregate row")
    return ok


def main():
    parser = argparse.ArgumentParser(
        description='Batch-run simulate_mc_windows_speed2.py for all schedule.json files in a folder'
    )
    parser.add_argument('--schedules-dir', required=True, help='Folder containing schedule JSON files')
    parser.add_argument('--schedule-pattern', default='*schedule.json', help='Glob to match schedules')
    parser.add_argument('--draws', type=int, default=2000, help='MC draws to run')
    parser.add_argument('--seed', type=int, default=2025, help='Random seed')
    parser.add_argument('--recourse', default='jit', help='Recourse policy, e.g., jit')
    parser.add_argument('--tardy-tol', type=float, default=0.2, help='Tolerance for tardy classification')
    parser.add_argument('--outdir', default=str(Path('out') / 'autoexp_mc_speed2_runs'), help='Base output directory')
    parser.add_argument('--buf-fsru', type=float, default=0.0, help='FSRU buffer beta0 (safety margin), passed to simulation')
    parser.add_argument('--buf-port', type=float, default=0.0, help='Port buffer betal (safety margin), passed to simulation')
    # Only pass --ignore-fsru when explicitly specified; default does not pass it
    parser.add_argument('--ignore-fsru', dest='ignore_fsru', action='store_true', help='Pass --ignore-fsru to simulation (not passed by default)')
    parser.set_defaults(ignore_fsru=False)
    parser.add_argument('--dry-run', action='store_true', help='Print commands without executing')

    args = parser.parse_args()
    schedules_dir = Path(args.schedules_dir)
    args.outdir = Path(args.outdir)
    ensure_dir(args.outdir)

    schedules = find_schedules(schedules_dir, args.schedule_pattern)
    if not schedules:
        print(f"No schedules matched in {schedules_dir} with pattern {args.schedule_pattern}")
        sys.exit(1)

    print(f"Found {len(schedules)} schedules. Output base: {args.outdir}")

    total = 0
    failed = 0
    aggregate_rows = []
    for sch in schedules:
        try:
            instance_rel, tag = read_instance_from_schedule(sch)
        except Exception as e:
            print(f"[SKIP] {sch.name} due to error reading instance: {e}")
            failed += 1
            total += 1
            continue

        rc = run_one(sch, instance_rel, tag, args)
        total += 1
        if rc != 0:
            print(f"[FAIL] {sch.name} rc={rc}")
            failed += 1
        else:
            print(f"[OK]   {sch.name}")
            # Collect summary for aggregate
            case_dir, _, _ = build_paths(args.outdir, tag, sch)
            summ = read_case_summary(case_dir)
            if summ is None:
                print(f"[WARN] No summary parsed for {tag}")
            else:
                # Flatten nested statistics (total cost/emission) for CSV output
                row = {**summ}
                tc = (summ.get('total_cost_mc') or {})
                te = (summ.get('total_emission_mc') or {})
                row['total_cost_mean'] = tc.get('mean')
                row['total_cost_ci95_low'] = tc.get('ci95_low')
                row['total_cost_ci95_high'] = tc.get('ci95_high')
                row['total_emission_mean'] = te.get('mean')
                row['total_emission_ci95_low'] = te.get('ci95_low')
                row['total_emission_ci95_high'] = te.get('ci95_high')
                row['tag'] = tag
                row['seed'] = args.seed
                row['recourse'] = args.recourse
                # Inject optimization runtime (from schedule.json runtime_sec, integer)
                row['opt_runtime_sec'] = read_opt_runtime_sec(sch)
                # Inject optimized total cost (from result.json alongside schedule)
                row['opt_total_cost'] = read_opt_total_cost(sch)
                # Inject optimized total emissions (from result.json -> aggregation.total_emission)
                row['opt_total_emission'] = read_opt_total_emission(sch)
                aggregate_rows.append(row)

    # Write aggregate CSV
    csv_path = write_agg_csv(aggregate_rows, args.outdir)
    print(f"Aggregate CSV written: {csv_path}")

    # Re-run individually and verify consistency
    verify_fail = 0
    for sch in schedules:
        try:
            instance_rel, tag = read_instance_from_schedule(sch)
        except Exception:
            continue
        # Find expected row
        expected = next((r for r in aggregate_rows if r.get('tag') == tag), None)
        if expected is None:
            print(f"[VERIFY SKIP] {tag} no aggregate row")
            continue
        ok = verify_individual_run(sch, instance_rel, tag, args, expected)
        if not ok:
            verify_fail += 1

    print(f"Done. Total: {total}, Failed: {failed}, Succeeded: {total - failed}, Verify mismatches: {verify_fail}")


if __name__ == '__main__':
    main()