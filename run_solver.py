
# -*- coding: utf-8 -*-
"""
run_solver.py — Unified MIRP Runner with Pool‑RMP Baseline (Windows/GBK safe)

Additions over the original:
  - Baseline selector: --baseline {cg,pool-rmp}
  - Pool‑RMP baseline params: --pool-max-len / --pool-top-per-vessel / --pool-limit
  - All other features remain identical (robustness, piecewise carbon, FSRU, grouping, exports)

Pool‑RMP baseline idea:
  1) Ignore duals, build a “dual‑free column pool” via greedy expansion (make_seed_columns → greedy_extend → finalize_and_dedupe)
  2) Load the pool to the RMP at once (core.load_new_column) and solve LP
  3) Optionally convert to MIP and solve to get an integer solution

Note: Column‑pool functions, BnBGCCore, _build_schedules, piecewise carbon, and FSRU all come from solver_core_unified.py.
"""

import argparse
import sys
import time
import json
import traceback
from pathlib import Path
import os

# Import unified solver core and column‑pool utilities
__QUIET__ = False

try:
    from solver_core_unified import (
        Param, BnBGCTree, OptimizeType, _build_schedules,
        make_seed_columns, greedy_extend, finalize_and_dedupe
    )  # noqa: E402
    import solver_core_unified as scu  # obtain module object to toggle quiet mode
except Exception as e:
    print("Failed to import unified solver core (solver_core_unified.py). Error:", e)
    sys.exit(1)


# ---------------- Safe output & small helpers ----------------

def _safe_str(x):
    try:
        return str(x)
    except Exception:
        try:
            return repr(x)
        except Exception:
            return "<unprintable>"


def _safe_print(*args, **kwargs):
    if __QUIET__:
        return
    text = " ".join(_safe_str(a) for a in args)
    try:
        print(text, **kwargs)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "utf-8"
        sys.stdout.write(text.encode(enc, errors="ignore").decode(enc, errors="ignore") + "\n")


def _safe_get_objective(tree):
    """Multi‑channel objective retrieval: try trajectory, then CPLEX model, then tree bound."""
    obj_series = []
    obj_val = None
    try:
        if getattr(tree.core, "objvalues", None):
            obj_series = list(tree.core.objvalues)
            if obj_series:
                obj_val = obj_series[-1]
    except Exception:
        pass
    if obj_val is None:
        try:
            mdl = getattr(tree.core, "model", None)
            if mdl is not None and hasattr(mdl, "solution"):
                obj_val = mdl.solution.get_objective_value()
        except Exception:
            pass
    if obj_val is None:
        try:
            obj_val = getattr(tree, "bound", None)
        except Exception:
            pass
    return obj_val, obj_series


def _aggregate_emission(tree):
    """
    Aggregate total emissions across selected columns (skip em*/zC*), for result JSON summary.
    """
    try:
        decision_vals = getattr(tree.core, "decision_vals", []) or []
        pattern = getattr(tree.core, "pattern", []) or []
        plans = getattr(tree.core, "plans", []) or []
        val_values = getattr(tree.core, "val_values", []) or []

        total_emission = 0.0
        used_columns = 0
        plan_ptr = 0

        for pos, var_index in enumerate(decision_vals):
            tag = pattern[pos] if pos < len(pattern) else ""
            tag_s = str(tag)

            # Skip non‑column variables: mission slack em*, piecewise‑carbon zC*,
            # FSRU overflow O_fsru_b*, and pipeline flow Qpipe*
            if (
                tag_s.startswith("em")
                or tag_s.startswith("zC")
                or tag_s.startswith("O_fsru_b")
                or tag_s.startswith("Qpipe")
            ):
                continue

            if plan_ptr >= len(plans):
                break

            plan = plans[plan_ptr]
            plan_ptr += 1

            x = 0.0
            if isinstance(var_index, int) and var_index >= 0:
                if var_index < len(val_values):
                    try:
                        x = float(val_values[var_index])
                    except Exception:
                        x = 0.0

            em = getattr(plan, "total_carbon_emission", 0.0) or 0.0
            total_emission += em * x
            used_columns += 1

        return {
            "total_emission": float(total_emission),
            "col_count": int(used_columns),
            "var_count": int(len(val_values))
        }
    except Exception:
        return {"total_emission": None, "col_count": None, "var_count": None}


def _fmt_num(x):
    try:
        xf = float(x)
        return str(int(xf)) if abs(xf - int(xf)) < 1e-9 else f"{xf}"
    except Exception:
        return _safe_str(x)


# ---------------- Main flow ----------------

def main():
    parser = argparse.ArgumentParser(description="Unified MIRP Runner (with Pool‑RMP Baseline)")

    # 1) Basic parameters
    parser.add_argument("--input", required=True, help="Path to JSON instance file")
    parser.add_argument("--outdir", default="results", help="Output directory (default: results)")
    parser.add_argument("--tag", default="", help="A short tag for output file name (optional)")
    parser.add_argument("--time-limit", type=int, default=3600, help="Time limit in seconds (default: 3600)")
    parser.add_argument("--mip", action="store_true", help="After solving LP, convert to MILP and solve")
    parser.add_argument("--rp-tol", type=float, default=1e-6, help="Reduced cost tolerance (CG only)")
    parser.add_argument("--quiet", action="store_true", help="Silence console output and core logs")

    # 2) Baseline selection
    parser.add_argument("--baseline", choices=["cg", "pool-rmp"], default="cg",
                        help="cg: column generation (default); pool-rmp: dual‑free column pool → one‑shot RMP")

    # 3) CG‑specific parameters (same as original)
    parser.add_argument("--max-iter", type=int, default=1000, help="Max iterations for column generation")
    parser.add_argument("--max-cols", type=int, default=8, help="Max new columns per CG iteration")

    # 4) Pool‑RMP parameters
    parser.add_argument("--pool-max-len", type=int, default=4, help="Column pool: max tasks per single-vessel column")
    parser.add_argument("--pool-top-per-vessel", type=int, default=50, help="Column pool: top seed columns per vessel")
    parser.add_argument("--pool-limit", type=int, default=0, help="Column pool: max columns loaded into RMP (0 = no limit)")

    # 5) Robustness parameters
    parser.add_argument("--gamma", type=float, default=None, help="BS-Γ budget (unified)")
    parser.add_argument("--gamma-sea", type=float, default=None, help="BS-Γ budget for sea legs")
    parser.add_argument("--gamma-port", type=float, default=None, help="BS-Γ budget for port ops")
    parser.add_argument("--robust-charter", action="store_true", help="Charge charter on robust span")
    parser.add_argument("--no-robust-charter", action="store_true", help="Charge charter on nominal span")

    # 6) Carbon price (linear)
    parser.add_argument("--carbon", type=float, default=None, help="Carbon price (e.g., 0/100/200/300/1100)")

    # 7) Linear/piecewise carbon CLI (same as original)
    parser.add_argument("--no-carbon-piecewise", action="store_true",
                        help="Disable piecewise carbon pricing; force linear pricing by Param.carbon_price")
    parser.add_argument("--carbon-piecewise", action="store_true",
                        help="Enable piecewise carbon pricing; tiers/caps can be overridden via CLI")
    parser.add_argument("--carbon-tiers", type=str, default=None,
                        help="Comma-separated tier prices (USD/tCO2), e.g., 0.15,0.17,0.3")
    parser.add_argument("--carbon-caps", type=str, default=None,
                        help="Comma-separated tier caps (tCO2). 'inf' for open-ended last block, e.g., 400,600,inf")

    # 8) Pricing grouping parameters (compatibility with CG, for speedup)
    parser.add_argument("--grouping", choices=["all", "static", "dynamic"], default="all",
                        help="Pricing grouping strategy: all|static|dynamic (default: all)")
    parser.add_argument("--group-size", type=int, default=None, help="Number of vessels priced per round (default: all)")
    parser.add_argument("--group-full-every", type=int, default=0, help="Force full pricing every F rounds (0 = disabled)")
    parser.add_argument("--group-epoch", type=int, default=20, help="Dynamic grouping rotation period (round‑robin)")
    parser.add_argument("--group-anchor", type=int, default=4, help="Anchor top‑A vessels with the most negative recent reduced price")
    parser.add_argument("--group-stall", type=int, default=2, help="Stall threshold: S rounds with no negative reduced price")

    args = parser.parse_args()

    # Enable quiet mode: silence run_solver console output and core logs
    __QUIET__ = bool(getattr(args, "quiet", False))
    try:
        # Silence core debug_log via module switch; set env var for submodules
        if __QUIET__:
            os.environ["MIRP_QUIET"] = "1"
        scu.set_quiet(__QUIET__)
    except Exception:
        pass

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    json_path = Path(args.input)
    if not json_path.exists():
        _safe_print("Input file does not exist:", json_path)
        sys.exit(2)

    # Load JSON
    _safe_print("Loading JSON instance ...")
    ok = Param.param_jsoninit(str(json_path))
    if not ok:
        _safe_print("Failed to parse JSON; please check format/content.")
        sys.exit(3)

    # Override robustness settings
    if args.gamma is not None:
        Param.gamma = args.gamma
    if args.gamma_sea is not None:
        Param.gamma_sea = args.gamma_sea
    if args.gamma_port is not None:
        Param.gamma_port = args.gamma_port
    if args.robust_charter and args.no_robust_charter:
        _safe_print("Both --robust-charter and --no-robust-charter specified; ignore override (use JSON config)")
    elif args.robust_charter:
        Param.use_robust_charter = True
    elif args.no_robust_charter:
        Param.use_robust_charter = False
    else:
        Param.use_robust_charter = True

    # Carbon price / piecewise carbon CLI overrides
    if args.carbon is not None:
        try:
            Param.carbon_price = float(args.carbon)
        except Exception:
            pass
    if getattr(args, "no_carbon_piecewise", False):
        try:
            Param.carbon_piecewise = 0
            Param.carbon_tiers = []
            Param.carbon_caps = []
            _safe_print("[Carbon] Piecewise pricing disabled; forcing linear carbon price.")
        except Exception:
            _safe_print("[Carbon] Failed to disable piecewise pricing; continuing with current settings.")
    else:
        if getattr(args, "carbon_piecewise", False) or (args.carbon_tiers or args.carbon_caps):
            Param.carbon_piecewise = 1
        if args.carbon_tiers:
            try:
                Param.carbon_tiers = [float(x.strip()) for x in str(args.carbon_tiers).split(",") if x.strip()]
            except Exception:
                _safe_print("[Carbon] Failed to parse --carbon-tiers; keeping original JSON config.")
        if args.carbon_caps:
            try:
                caps = []
                for tok in str(args.carbon_caps).split(","):
                    t = tok.strip().lower()
                    if not t:
                        continue
                    caps.append(float('inf') if t in ("inf", "infinity") else float(t))
                Param.carbon_caps = caps
            except Exception:
                _safe_print("[Carbon] Failed to parse --carbon-caps; keeping original JSON config.")

    try:
        if int(getattr(Param, 'carbon_piecewise', 0)) != 0:
            _safe_print(f"[Carbon] Piecewise pricing ON, tiers={getattr(Param,'carbon_tiers',[])}, caps={getattr(Param,'carbon_caps',[])}")
        else:
            _safe_print(f"[Carbon] Linear pricing, price={getattr(Param,'carbon_price',0.0)}")
    except Exception:
        pass

    # Grouping configuration (preserved)
    try:
        Param.group_mode = args.grouping
        Param.group_size = (None if args.group_size is None else int(args.group_size))
        Param.group_full_every = int(args.group_full_every)
        Param.group_stall = int(args.group_stall)
        Param.group_epoch = int(args.group_epoch)
        Param.group_anchor = int(args.group_anchor)
    except Exception:
        pass

    _safe_print(
        "Effective robust settings:",
        f"gamma={getattr(Param,'gamma',None)},",
        f"gamma_sea={getattr(Param,'gamma_sea',None)},",
        f"gamma_port={getattr(Param,'gamma_port',None)},",
        f"use_robust_charter={getattr(Param,'use_robust_charter',None)}"
    )
    _safe_print("Carbon price (USD per unit emission):", getattr(Param, "carbon_price", None))
    _safe_print("Grouping settings:",
                f"mode={getattr(Param,'group_mode','none')},",
                f"k={getattr(Param,'group_size',0)},",
                f"full_every={getattr(Param,'group_full_every',0)},",
                f"stall={getattr(Param,'group_stall',0)},",
                f"anchor={getattr(Param,'group_anchor',0)}")

    # Run solve (two baseline branches)
    tree = BnBGCTree()
    tree.opr_type = OptimizeType.MIN
    tree.time_limit = args.time_limit

    # Pass grouping settings to solver tree (same as original; Pool‑RMP also calls get_root() to initialize the master problem)
    try:
        tree.set_grouping_from_args(args)
    except Exception:
        tree.grouping_mode = args.grouping
        tree.group_size = args.group_size
        tree.group_full_every = args.group_full_every
        tree.group_epoch = args.group_epoch
        tree.group_anchor = args.group_anchor
        tree.group_stall = args.group_stall

    status = "ok"
    error_text = None
    t0 = time.time()

    mip_info = {"objective": None, "status": None, "solve_time_sec": None}
    try:
        _safe_print("Initialize root node and build master problem (RMP) ...")
        tree.get_root()

        if args.baseline == "pool-rmp":
            _safe_print("[Baseline=Pool‑RMP] Start generating dual‑free column pool ...")
            seeds = make_seed_columns(verbose=False)
            extra = greedy_extend(seeds, max_len=args.pool_max_len,
                                  top_per_vessel=args.pool_top_per_vessel, verbose=False)
            pool = finalize_and_dedupe(seeds + extra, verbose=False)
            n_all = len(pool)
            _safe_print(f"[Baseline=Pool‑RMP] Column pool size (deduped): {n_all}")

            # Optional: truncate by ascending total cost (avoid huge pools affecting CPLEX memory/solve time)
            if args.pool_limit and args.pool_limit > 0 and n_all > args.pool_limit:
                try:
                    pool.sort(key=lambda p: float(getattr(p, "total_cost", float("inf"))))
                except Exception:
                    pass
                pool = pool[:args.pool_limit]
                _safe_print(f"[Baseline=Pool‑RMP] Truncated by ascending cost to {len(pool)} columns (pool-limit={args.pool_limit})")

            _safe_print("[Baseline=Pool‑RMP] Load column pool into RMP in one shot ...")
            tree.core.load_new_column(pool)

            _safe_print("[Baseline=Pool‑RMP] Solve LP ...")
            tree.core.solve()

            if args.mip:
                _safe_print("[Baseline=Pool‑RMP] Switch to MILP and continue solving ...")
                try:
                    tree.core.convert_to_mip()
                    t_mip0 = time.time()
                    tree.core.solve(relax_lp=False)
                    mip_time = time.time() - t_mip0
                    try:
                        Param.is_integer_solution = True
                    except Exception:
                        pass
                    # Output and record MIP results
                    try:
                        st_code = tree.core.model.solution.get_status()
                        st_str = tree.core.model.solution.get_status_string(st_code)
                    except Exception:
                        st_code = None; st_str = None
                    try:
                        obj_mip = tree.core.model.solution.get_objective_value()
                    except Exception:
                        obj_mip = None
                    _safe_print("[MIP] Status:", st_str, "| Objective:", obj_mip, "| Elapsed(s):", f"{mip_time:.2f}")
                    mip_info = {"objective": obj_mip, "status": st_str, "solve_time_sec": mip_time}
                    
                except Exception as e:
                    status = "mip_fail"
                    error_text = _safe_str(e)

        else:
            # baseline == "cg": use original column generation (preserve all params/grouping/accelerations)
            _safe_print("[CG] Start column generation iterations ...")
            tree.iterate(max_iterations=args.max_iter,
                         max_columns_per_iter=args.max_cols,
                         rp_tol=args.rp_tol)

            if args.mip:
                _safe_print("[CG] Switch to MILP and continue solving ...")
                try:
                    tree.core.convert_to_mip()
                    t_mip0 = time.time()
                    tree.core.solve(relax_lp=False)
                    mip_time = time.time() - t_mip0
                    try:
                        Param.is_integer_solution = True
                    except Exception:
                        pass
                    # Output and record MIP results
                    try:
                        st_code = tree.core.model.solution.get_status()
                        st_str = tree.core.model.solution.get_status_string(st_code)
                    except Exception:
                        st_code = None; st_str = None
                    try:
                        obj_mip = tree.core.model.solution.get_objective_value()
                    except Exception:
                        obj_mip = None
                    _safe_print("[MIP] Status:", st_str, "| Objective:", obj_mip, "| Elapsed(s):", f"{mip_time:.2f}")
                    mip_info = {"objective": obj_mip, "status": st_str, "solve_time_sec": mip_time}
                    
                except Exception as e:
                    status = "mip_fail"
                    error_text = _safe_str(e)

    except Exception as e:
        status = "crash"
        error_text = _safe_str(e) + "\n" + traceback.format_exc()

    elapsed = time.time() - t0

    # Objective value and series
    obj_val, obj_series = _safe_get_objective(tree)
    if obj_series:
        _safe_print("Objective series (recent):", obj_series[-10:])
    else:
        _safe_print("Objective series: none")

    _safe_print("Runtime (sec):", f"{elapsed:.2f}")

    # Aggregate emissions (for statistics only)
    agg = _aggregate_emission(tree)

    tag = args.tag.strip() or "run"
    gamma_s = _fmt_num(getattr(Param, "gamma", "NA"))
    carbon_s = _fmt_num(getattr(Param, "carbon_price", "NA"))
    out_name = f"{tag}_gamma{gamma_s}_carbon{carbon_s}_result.json"
    out_path = outdir / out_name

    # Write result JSON
    result_payload = {
        "status": status,
        "error": error_text,
        "baseline": args.baseline,
        "input": str(json_path),
        "output_file": str(out_path),
        "mip": bool(args.mip),
        "mip_result": mip_info,
        "time_limit_sec": args.time_limit,
        # Key metrics common to CG/Pool‑RMP
        "objective": obj_val,
        "objective_series_tail": obj_series[-50:] if obj_series else [],
        "runtime_sec": elapsed,
        "aggregation": agg,  # total_emission / col_count / var_count
        # Parameter echo
        "robust_settings": {
            "gamma": getattr(Param, "gamma", None),
            "gamma_sea": getattr(Param, "gamma_sea", None),
            "gamma_port": getattr(Param, "gamma_port", None),
            "use_robust_charter": getattr(Param, "use_robust_charter", None)
        },
        "carbon_price": getattr(Param, "carbon_price", None),
        "piecewise_carbon": {
            "active": int(getattr(Param, "carbon_piecewise", 0) or 0),
            "tiers": list(getattr(Param, "carbon_tiers", []) or []),
            "caps": list(getattr(Param, "carbon_caps", []) or []),
        },
        # Efficiency statistics (keep original field names)
        "columns_total": int(getattr(tree.core, "val_count", 0)),
        "iterations": int(len(getattr(tree.core, "objvalues", []) or [])),
        "grouping": {
            "mode": args.grouping,
            "group_size": args.group_size,
            "group_full_every": args.group_full_every,
            "group_epoch": args.group_epoch,
            "group_anchor": args.group_anchor,
            "group_stall": args.group_stall
        }
    }

    # Write schedule JSON (if available)
    schedule_path = outdir / f"{tag}_gamma{gamma_s}_carbon{carbon_s}_schedule.json"
    try:
        schedules = _build_schedules(tree)

        # Build vessel attribute map (id -> {rent_day, speedrent}) to fill schedule fields
        _vid_attr = {}
        try:
            for v in getattr(Param, "vessels", []) or []:
                vid = getattr(v, "id", None)
                if vid is None:
                    continue
                _vid_attr[vid] = {
                    "rent_day": float(getattr(v, "rent_day", 0.0) or 0.0),
                    "speedrent": list(getattr(v, "speedrent", []) or [])
                }
        except Exception:
            _vid_attr = {}

        # Add cost fields to each stage for comparison; also populate vessel.rent_day and bp_rate
        for sch in schedules or []:
            vinfo = sch.get("vessel", {}) or {}
            vid = vinfo.get("id")
            vattr = _vid_attr.get(vid, {"rent_day": 0.0, "speedrent": []})
            # Populate vessel hire rate (for stage-level costs and summary)
            if "rent_day" not in vinfo:
                vinfo["rent_day"] = vattr.get("rent_day", 0.0)
            try:
                rent_day = float(vinfo.get("rent_day", 0.0) or 0.0)
            except Exception:
                rent_day = 0.0

            total_hire = 0.0
            total_ops = 0.0
            total_ops_new = 0.0  # Sailing cost equivalent sum based on bp_rate * duration (for MILP alignment)
            min_rd_sr_total = 0.0

            for mis in sch.get("missions", []) or []:
                for st in mis.get("stages", []) or []:
                    t = st.get("type")
                    try:
                        dur = float(st.get("duration", 0.0) or 0.0)
                    except Exception:
                        dur = 0.0
                    if t in ("sail_to_unload", "sail_return"):
                        # Sailing stages: B&P core records cost in ops (speedrent) and not rent
                        ops = float(st.get("sailing_cost", 0.0) or 0.0)
                        carbon = float(st.get("sailing_carbon_cost", 0.0) or 0.0)
                        st["stage_cost_ops"] = round(ops, 6)
                        st["stage_cost_carbon"] = round(carbon, 6)
                        st["stage_cost_rent"] = round(rent_day * dur, 6)
                        st["stage_cost_total"] = round(ops + carbon+rent_day * dur, 6)

                        # Add bp_rate (map speed_index to vessel.speedrent)
                        try:
                            sp_idx = int(st.get("speed_index", -1))
                        except Exception:
                            sp_idx = -1
                        sp_list = vattr.get("speedrent", []) or []
                        bp_rate = float(sp_list[sp_idx]) if (sp_idx >= 0 and sp_idx < len(sp_list)) else None
                        if bp_rate is not None:
                            st["bp_rate"] = round(bp_rate, 6)
                            total_ops_new += float(bp_rate) * dur
                            min_rd_sr_total += min(rent_day, float(bp_rate)) * dur

                        total_ops += ops
                    else:
                        # Port waiting/operation stages: rent charged, typically no sailing ops/carbon cost
                        rent_cost = rent_day * dur
                        st.setdefault("stage_cost_ops", 0.0)
                        st.setdefault("stage_cost_carbon", 0.0)
                        st["stage_cost_rent"] = round(rent_cost, 6)
                        st["stage_cost_total"] = round(rent_cost, 6)
                        total_hire += rent_cost

            # Add alignment fields in summary
            summ = sch.setdefault("summary", {})
            summ.setdefault("total_cost", None)  # Keep original total cost (provided by core)
            summ.setdefault("total_emission", None)
            summ.setdefault("total_carbon_cost", None)
            summ["hire_cost"] = round(total_hire, 6)
            summ["ops_cost"] = round(total_ops, 6)
            summ["bp_equiv_sail_cost"] = round(total_ops_new, 6)
            # For MILP export alignment, add ops_cost_new (equals sum(speedrent*duration), same as bp_equiv_sail_cost)
            summ["ops_cost_new"] = round(total_ops_new, 6)
            summ["min_rd_sr_total"] = round(min_rd_sr_total, 6)
            # Align with identity used in MILP export (may be non-zero under B&P):
            # identity_epsilon = bp_equiv_sail_cost - ops_cost - min_rd_sr_total
            summ["identity_epsilon"] = round(total_ops_new - total_ops - min_rd_sr_total, 6)
        schedule_payload = {
            "meta": {
                "tag": tag,
                "gamma": getattr(Param, "gamma", None),
                "carbon": getattr(Param, "carbon_price", None),
                "speed_count": getattr(Param, "speed_count", None),
                "input": str(json_path),
                "runtime_sec": elapsed,
            },
            "schedules": schedules,
        }
        with open(schedule_path, "w", encoding="utf-8") as f:
            json.dump(schedule_payload, f, indent=2, ensure_ascii=False)
        _safe_print("Wrote schedule:", schedule_path)
        result_payload["schedule_file"] = str(schedule_path)
        try:
            result_payload["schedule_summary"] = {
                "selected_columns": int(len(schedules)),
                "total_vessels": int(len({s.get("vessel", {}).get("id") for s in schedules})),
            }
        except Exception:
            pass
    except Exception as e:
        _safe_print("Failed to write schedule:", e)

    try:
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(result_payload, f, indent=2, ensure_ascii=False)
        _safe_print("Wrote result:", out_path)
    except Exception as e:
        _safe_print("Failed to write result:", e)
        sys.exit(4)

    _safe_print("Solve finished.")


if __name__ == "__main__":
    main()







