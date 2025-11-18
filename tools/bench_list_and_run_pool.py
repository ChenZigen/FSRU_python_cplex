import argparse
import re
import sys
import json
import time
import csv
from pathlib import Path
import subprocess

try:
    import psutil  # optional, for CPU affinity
except Exception:
    psutil = None


def py_exe(root: Path) -> str:
    venv_py = root / ".venv" / "Scripts" / "python.exe"
    return str(venv_py) if venv_py.exists() else sys.executable


def parse_m_from_name(name: str) -> int | None:
    m = re.search(r"P\d+S\d+M(\d+)\.json$", name, re.IGNORECASE)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


def list_cases(data_dir: Path) -> list[Path]:
    files: list[Path] = []
    for p in sorted(data_dir.glob("*.json")):
        if re.match(r"^P\d+S\d+M\d+\.json$", p.name, re.IGNORECASE):
            files.append(p)
    files = sorted(files, key=lambda p: (parse_m_from_name(p.name) or 10**9, p.name))
    return files


def build_commands_for_case(root: Path, case: Path, max_cols: int, threads: int) -> tuple[list[str], list[str], Path, str]:
    stem = case.stem
    tag = f"{stem}_cg_mip"
    outdir = root / "out" / tag
    outdir.mkdir(parents=True, exist_ok=True)

    cmd_run_solver = [
        py_exe(root), str(root / "run_solver.py"),
        "--input", str(case),
        "--tag", tag,
        "--time-limit", "3600",
        "--max-iter", "1000",
        "--max-cols", str(max_cols),
        "--outdir", str(outdir),
        "--mip",
    ]

    export_path_fallback = outdir / f"{stem}_CMILP_result.json"
    cmd_compact = [
        py_exe(root), str(root / "compact_milp_cplex_indicator_export.py"),
        str(case),
        "--time_limit", "3600",
        "--gap", "1e-6",
        "--fallback_cost", "1000",
        "--threads", str(threads),
        "--export_solution", str(export_path_fallback),
    ]

    return cmd_run_solver, cmd_compact, outdir, tag


def set_affinity(pid: int, slot_index: int, cores_per_slot: int):
    """Bind process to a contiguous core block sized by cores_per_slot.
    If psutil not available, do nothing.
    """
    if psutil is None:
        return
    try:
        p = psutil.Process(pid)
        cpu_count = psutil.cpu_count(logical=True) or 1
        k = max(1, cores_per_slot)
        # contiguous block starting at slot_index * k, wrap around if exceeds
        start = (slot_index * k) % cpu_count
        cores = []
        for i in range(k):
            cores.append((start + i) % cpu_count)
        p.cpu_affinity(cores)
    except Exception:
        pass


def _find_solver_result_json(outdir: Path, tag: str) -> Path | None:
    """Find latest solver result JSON like {tag}_gamma*_carbon*_result.json"""
    best: tuple[float, Path] | None = None
    try:
        for p in outdir.glob(f"{tag}_gamma*_carbon*_result.json"):
            mtime = p.stat().st_mtime
            if best is None or mtime > best[0]:
                best = (mtime, p)
    except Exception:
        return None
    return best[1] if best else None


def _parse_objective_from_text(text: str) -> float | None:
    m = re.search(r"Objective\s*value\s*:\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)", text)
    if m:
        try:
            return float(m.group(1))
        except Exception:
            return None
    m2 = re.search(r"\"objective\"\s*:\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)", text)
    if m2:
        try:
            return float(m2.group(1))
        except Exception:
            return None
    return None


def run_case(root: Path, case: Path, max_cols: int, threads: int, slot_index: int, total_slots: int) -> dict:
    cmd1, cmd2, outdir, tag = build_commands_for_case(root, case, max_cols, threads)
    print("[PLAN]", " ".join(cmd1))
    print("[PLAN]", " ".join(cmd2))

    # 1) run_solver
    print("[RUN] ", " ".join(cmd1))
    t1 = time.perf_counter()
    p1 = subprocess.Popen(cmd1, cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    set_affinity(p1.pid, slot_index, threads)
    out1, _ = p1.communicate()
    rc1 = p1.returncode
    t1_elapsed = time.perf_counter() - t1
    if rc1 != 0:
        print(f"[ERR] run_solver failed for {case.name} (rc={rc1})")
        return {
            "file": case.stem,
            "rc_solver": rc1,
            "rc_compact": None,
            "solver_objective": None,
            "solver_runtime_sec": round(t1_elapsed, 3),
            "compact_objective": None,
            "compact_runtime_sec": None,
            "outdir": str(outdir),
        }

    # Try to compute export path from run_solver result
    export_path = outdir / f"{case.stem}_CMILP_result.json"
    try:
        # Prefer the latest solver result to inspect gamma/carbon and objective/runtime
        solver_json = _find_solver_result_json(outdir, tag)
        if solver_json and solver_json.exists():
            with solver_json.open("r", encoding="utf-8") as f:
                rs = json.load(f)
            def _fmt_num(x):
                try:
                    xf = float(x)
                    return str(int(xf)) if abs(xf - int(xf)) < 1e-9 else f"{xf}"
                except Exception:
                    return "0"
            gamma_s = _fmt_num((rs.get("robust_settings") or {}).get("gamma"))
            carbon_s = _fmt_num(rs.get("carbon_price"))
            export_path = outdir / f"{case.stem}_CMILP_gamma{gamma_s}_carbon{carbon_s}_result.json"
    except Exception:
        pass

    # 2) compact MILP
    cmd2[-1] = str(export_path)
    print("[RUN] ", " ".join(cmd2))
    t2 = time.perf_counter()
    p2 = subprocess.Popen(cmd2, cwd=str(root), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    set_affinity(p2.pid, slot_index, threads)
    out2, _ = p2.communicate()
    rc2 = p2.returncode
    t2_elapsed = time.perf_counter() - t2
    if rc2 != 0:
        print(f"[ERR] compact MILP failed for {case.name} (rc={rc2})")
        return {
            "file": case.stem,
            "rc_solver": rc1,
            "rc_compact": rc2,
            "solver_objective": None,
            "solver_runtime_sec": None,
            "compact_objective": None,
            "compact_runtime_sec": round(t2_elapsed, 3),
            "outdir": str(outdir),
        }

    # Collect metrics
    solver_json = _find_solver_result_json(outdir, tag)
    solver_obj = None
    solver_rt = round(t1_elapsed, 3)
    if solver_json and solver_json.exists():
        try:
            with solver_json.open("r", encoding="utf-8") as f:
                j = json.load(f)
            solver_obj = j.get("objective")
            rt_json = j.get("runtime_sec")
            if isinstance(rt_json, (int, float)):
                solver_rt = float(rt_json)
        except Exception:
            pass

    compact_obj = _parse_objective_from_text(out2 or "")
    compact_rt = None
    try:
        if export_path.exists():
            with export_path.open("r", encoding="utf-8") as f:
                comp_j = json.load(f)
            meta = comp_j.get("meta") or {}
            rt2 = meta.get("runtime_sec")
            if isinstance(rt2, (int, float)):
                compact_rt = float(rt2)
    except Exception:
        compact_rt = None
    if compact_rt is None:
        compact_rt = round(t2_elapsed, 3)

    print(f"[OK] {case.name} solver_obj={solver_obj if solver_obj is not None else 'NA'} compact_obj={compact_obj if compact_obj is not None else 'NA'}")
    return {
        "file": case.stem,
        "rc_solver": rc1,
        "rc_compact": rc2,
        "solver_objective": solver_obj,
        "solver_runtime_sec": solver_rt,
        "compact_objective": compact_obj,
        "compact_runtime_sec": compact_rt,
        "outdir": str(outdir),
    }


def main():
    ap = argparse.ArgumentParser(description="List commands and run cases with process-level concurrency")
    ap.add_argument("--data-dir", default="data", help="Directory containing input JSON files")
    ap.add_argument("--concurrency", type=int, default=8, help="Max concurrent cases")
    ap.add_argument("--threads", type=int, default=8, help="Threads for compact MILP")
    ap.add_argument("--max-cols", type=int, default=16, help="Max columns per CG iteration for run_solver")
    ap.add_argument("--dry-run", action="store_true", help="Only list commands, do not execute")
    args = ap.parse_args()

    root = Path(__file__).resolve().parents[1]
    data_dir = Path(args.data_dir)
    if not data_dir.is_absolute():
        data_dir = root / data_dir
    cases = list_cases(data_dir)
    if not cases:
        print(f"[WARN] No JSON cases found under {data_dir}")
        return 0

    # List commands for all cases
    print(f"[INFO] Total cases: {len(cases)}")
    for case in cases:
        cmd1, cmd2, outdir, tag = build_commands_for_case(root, case, args.max_cols, args.threads)
        print("[CASE]", case.name)
        print("  run_solver:", " ".join(cmd1))
        print("  compact:   ", " ".join(cmd2))

    if args.dry_run:
        print("[DRY] Finished listing commands. No execution.")
        return 0
    # Concurrency over cases: each case runs two processes sequentially inside its worker
    import concurrent.futures as cf
    results: list[dict] = []
    rc_sum = 0
    futures: list[cf.Future] = []
    with cf.ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as ex:
        for i, case in enumerate(cases):
            slot_index = i % max(1, args.concurrency)
            fut = ex.submit(run_case, root, case, args.max_cols, args.threads, slot_index, max(1, args.concurrency))
            futures.append(fut)
        for fut in cf.as_completed(futures):
            try:
                res = fut.result()
                results.append(res)
                # Count non-zero return codes as 1
                if isinstance(res.get("rc_solver"), int) and res["rc_solver"] != 0:
                    rc_sum += 1
                if isinstance(res.get("rc_compact"), int) and res["rc_compact"] != 0:
                    rc_sum += 1
            except Exception:
                rc_sum += 1

    # Write CSV summary
    out_csv_dir = root / "out"
    out_csv_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_csv_dir / "bench_pool_summary.csv"
    fieldnames = [
        "file",
        "solver_objective",
        "solver_runtime_sec",
        "compact_objective",
        "compact_runtime_sec",
        "rc_solver",
        "rc_compact",
    ]
    try:
        with csv_path.open("w", newline="", encoding="utf-8") as fo:
            w = csv.DictWriter(fo, fieldnames=fieldnames)
            w.writeheader()
            for r in sorted(results, key=lambda x: x.get("file", "")):
                row = {k: r.get(k) for k in fieldnames}
                w.writerow(row)
        print(f"[OK] Wrote CSV summary: {csv_path}")
    except Exception as e:
        print(f"[WARN] Failed to write CSV: {e}")

    print(f"[DONE] rc_sum={rc_sum}")
    return 0


if __name__ == "__main__":
    sys.exit(main())