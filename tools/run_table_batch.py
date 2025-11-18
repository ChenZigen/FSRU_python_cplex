import argparse
import os
import sys
import subprocess
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor, as_completed
from typing import List, Tuple, Optional


DEFAULT_INSTANCES = [
    # Small scale (fixed)
    "P30S3M4", "P30S6M8", "P30S9M12",
    # Medium scale (fixed)
    "P30S15M20", "P30S18M24", "P30S21M28",
    # Large scale (fixed)
    "P30S33M44", "P30S36M48", "P30S39M52",
]

DEFAULT_GROUP_SIZES = [2, 4, 8, 16, 32, 64]


def find_python(provided: Optional[str]) -> str:
    if provided:
        return provided
    venv_py = Path(".venv") / "Scripts" / "python.exe"
    if venv_py.exists():
        return str(venv_py)
    return "python"


def build_result_path(outdir: Path, tag: str, gamma: int) -> Path:
    return outdir / f"{tag}_gamma{gamma}_carbon0_result.json"


def find_existing_result(outdir: Path, tag: str, gamma: int) -> Optional[Path]:
    """Find any existing result for given tag/gamma regardless of carbon price suffix.

    Matches files like: <tag>_gamma<gamma>_carbon*_result.json
    """
    patt = f"{tag}_gamma{gamma}_carbon*_result.json"
    matches = sorted(outdir.glob(patt))
    return matches[0] if matches else None


def instance_input_path(data_dir: Path, inst: str) -> Path:
    """Resolve instance path using provided data_dir directly.

    This allows running arbitrary datasets, e.g., frsu_data/.
    """
    return data_dir / f"{inst}.json"


def build_cmd(python: str, inst: str, input_path: Path, outdir: Path, tag: str,
              grouping: str, gamma: int, size: Optional[int], epoch: int, anchor: int, stall: int,
              time_limit: Optional[int]) -> List[str]:
    cmd = [python, "run_solver.py",
           "--input", str(input_path),
           "--outdir", str(outdir),
           "--tag", tag,
           "--mip",
           "--rp-tol", "1e-5",
           "--max-iter", "10000",
           "--max-cols", "20"]
    if time_limit and time_limit > 0:
        cmd += ["--time-limit", str(time_limit)]
    if grouping == "all":
        cmd += ["--grouping", "all"]
    elif grouping == "dynamic":
        cmd += [
            "--grouping", "dynamic",
            "--group-size", str(size or 6),
            "--group-epoch", str(epoch),
            "--group-anchor", str(anchor),
            "--group-stall", str(stall),
        ]
    else:
        raise ValueError(f"Unknown grouping: {grouping}")
    cmd += ["--gamma", str(gamma)]
    return cmd


def run_one(cmd: List[str], cwd: Path) -> Tuple[int, str]:
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True)
        code = proc.returncode
        out = proc.stdout[-2000:] if proc.stdout else ""
        err = proc.stderr[-2000:] if proc.stderr else ""
        msg = out or err
        return code, msg
    except Exception as e:
        return 1, f"Exception: {e}"


def _parse_instances_arg(val: Optional[str]) -> List[str]:
    if not val:
        return DEFAULT_INSTANCES.copy()
    parts: List[str] = []
    for tok in val.replace(";", ",").split(","):
        tok = tok.strip()
        if tok:
            parts.append(tok)
    return parts or DEFAULT_INSTANCES.copy()


def _parse_group_sizes(val: Optional[str]) -> List[int]:
    if not val:
        return DEFAULT_GROUP_SIZES.copy()
    out: List[int] = []
    for tok in str(val).split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            out.append(int(tok))
        except Exception:
            pass
    return out or DEFAULT_GROUP_SIZES.copy()


def main():
    parser = argparse.ArgumentParser(description="Run all combinations from the system table concurrently; fill in missing runs")
    parser.add_argument("--instances", default=",".join(DEFAULT_INSTANCES),
                        help="Instance names to run (comma-separated, without .json), defaults to preset list")
    parser.add_argument("--gammas", default="0,1,2,3", help="Comma-separated gamma list")
    parser.add_argument("--group-sizes", default=",".join(str(x) for x in DEFAULT_GROUP_SIZES),
                        help="Dynamic grouping size list, comma-separated (default: 2,4,8,16,32,64)")
    parser.add_argument("--data-dir", default=str(Path("data")), help="Data directory")
    parser.add_argument("--outdir", default=str(Path("out") / "experiments" / "system"), help="Output directory")
    parser.add_argument("--python", default=None, help="Python interpreter path; defaults to .venv\\Scripts\\python.exe if present")
    parser.add_argument("--max-workers", type=int, default=64, help="Max concurrent processes (cap 64)")
    parser.add_argument("--epoch", type=int, default=20)
    parser.add_argument("--anchor", type=int, default=4)
    parser.add_argument("--stall", type=int, default=2)
    parser.add_argument("--time-limit", type=int, default=0, help="Optional solver time limit (seconds); 0 = unlimited")
    parser.add_argument("--dry-run", action="store_true", help="Print the plan only; do not execute")
    args = parser.parse_args()

    project_root = Path.cwd()
    data_dir = Path(args.data_dir)
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    python = find_python(args.python)
    # Windows Python ProcessPoolExecutor has an upper bound (typically 61)
    MAX_CAP = 61
    max_workers = min(max(args.max_workers, 1), MAX_CAP)

    gammas = []
    for g in str(args.gammas).split(","):
        g = g.strip()
        if g:
            try:
                gammas.append(int(g))
            except Exception:
                pass
    if not gammas:
        gammas = [0, 1, 2, 3]
    group_sizes = _parse_group_sizes(args.group_sizes)

    tasks = []  # (cmd, expected_result_path, tag)
    for inst in _parse_instances_arg(args.instances):
        input_path = instance_input_path(data_dir, inst)
        if not input_path.exists():
            print(f"[Skip] Data file not found: {input_path}")
            continue
        for g in gammas:
            # only grouping=all
            tag = f"{inst}_all_g{g}"
            # skip if any result for this tag/gamma already exists (regardless of carbon value)
            if not find_existing_result(outdir, tag, g):
                cmd = build_cmd(python, inst, input_path, outdir, tag, "all", g, None,
                                args.epoch, args.anchor, args.stall, args.time_limit)
                # expected_result_path kept for compatibility in dry-run printing
                tasks.append((cmd, build_result_path(outdir, tag, g), tag))

    if args.dry_run:
        print(f"Planned tasks: {len(tasks)} (max_workers={max_workers})")
        for cmd, _, tag in tasks[:50]:
            print("CMD:", " ".join(cmd), " TAG:", tag)
        if len(tasks) > 50:
            print("... remaining commands omitted")
        return

    print(f"Tasks to backfill: {len(tasks)}, concurrency: {max_workers}")
    if not tasks:
        print("No tasks to backfill.")
        return

    ok, fail = 0, 0
    with ProcessPoolExecutor(max_workers=max_workers) as ex:
        futs = {ex.submit(run_one, cmd, project_root): (cmd, tag) for cmd, _, tag in tasks}
        for fut in as_completed(futs):
            cmd, tag = futs[fut]
            try:
                code, msg = fut.result()
            except Exception as e:
                print(f"[Fail] {tag}: Exception {e}")
                fail += 1
                continue
            if code == 0:
                print(f"[Done] {tag}")
                ok += 1
            else:
                print(f"[Fail] {tag}: returncode={code}\n{msg}")
                fail += 1

    print(f"Done: {ok}, Fail: {fail}")


if __name__ == "__main__":
    main()