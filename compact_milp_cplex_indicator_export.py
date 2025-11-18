# -*- coding: utf-8 -*-
"""
Compact arc-flow MILP baseline (Γ=0), indicator-gated, NO Big-M for berths,
with schedule JSON exporter for head-to-head baseline/B&P comparison.

Key fixes & features
--------------------
1) Feasibility/stability:
   - Capacity:        d_i * z_{iv} <= w_v  (avoid d_i <= 0 when z_{iv}=0)
   - Hire span ub:    H_span = max(horizon_length, max_bU + max_t_ret)
   - Time windows:    IND(alpha_i): aL<=TL<=bL, aU<=TU<=bU (presolve-safe)
   - Timing links:    IND(z/x) activate within/cross-mission timing
   - Berth non-overlap: AND + indicators (no Big-M) at FSRU/ports
   - Optional FSRU buckets: --no_fsru_buckets to disable quickly

2) Exporter:
   --export_solution path.json  -> dump schedules in the structure the user wants:
   meta + schedules (per vessel, per mission stages) + summary.

Notes
-----
- Model corresponds to Γ=0 compact baseline with continuous time & discrete speeds,
  multi-berth non-overlap, and linear carbon cost; aligned with manuscript baseline.  # see paper
"""

import argparse
import json
import os
import time
from typing import Dict, List, Tuple, Any

from docplex.mp.model import Model

# =============================== Constants ===============================
SRC = "SRC"
SNK = "SNK"

SPEED_TIERS = {
    0: {"tier": "low",    "label": "低速"},
    1: {"tier": "medium", "label": "中速"},
    2: {"tier": "high",   "label": "高速"},
}

def _speed_tier_and_label_from_durations(k: int, durations: List[float]) -> Dict[str, str]:
    """Map speed tier/label based on sorted stage durations (shorter → faster).
    - k: chosen speed index
    - durations: list of durations for all speed indices of the current stage
    """
    try:
        k = int(k)
        if durations is None:
            return {"tier": "medium", "label": "中速"}
        spc = len(durations)
        if spc <= 1:
            return {"tier": "medium", "label": "中速"}
        pairs = []
        for i, d in enumerate(durations):
            try:
                dd = float(d)
            except Exception:
                dd = float('inf')
            pairs.append((dd, i))
        pairs.sort(key=lambda x: x[0])
        rank_map = {idx: rank for rank, (_, idx) in enumerate(pairs)}
        rank = int(rank_map.get(k, 0))
        denom = float(spc - 1) if spc > 1 else 1.0
        r = max(0.0, min(1.0, rank / denom))
        if r <= 1.0 / 3.0:
            return {"tier": "high", "label": "高速"}
        elif r <= 2.0 / 3.0:
            return {"tier": "medium", "label": "中速"}
        else:
            return {"tier": "low", "label": "低速"}
    except Exception:
        return {"tier": "medium", "label": "中速"}

# DOcplex conflict refiner helper (older versions)
try:
    from docplex.mp.conflict_refiner import ConflictRefiner
    HAS_CR = True
except Exception:
    HAS_CR = False


# =============================== Build & Solve ===============================
def build_and_solve(json_path: str,
                    time_limit: int = 600,
                    enable_fsru_buckets: bool = True,
                    use_op_cost_equals_speedrent: bool = False,
                    log_output: bool = True,
                    mip_gap: float = None,
                    allow_fallback: bool = True,
                    fallback_cost_override: float = None,
                    presolve_off: bool = False,
                    threads: int = None,
                    export_lp: str = None,
                    export_mps: str = None,
                    hire_port_only: bool = False,
                    export_vars_nonzero: str = None):
    t0 = time.time()

    # ---------------------------- Load data ----------------------------
    with open(json_path, 'r', encoding='utf-8') as f:
        dat = json.load(f)

    missions = dat['missions']
    vessels  = dat['vessels']
    ports    = dat.get('ports', [])
    params   = dat.get('params', {})

    # sets & sizes
    H_nom = float(params.get('horizon_length', 100.0))
    K = list(range(int(params.get('speed_count', 3))))

    # FSRU berths
    nb0 = int(params.get('load_berth_count', 1))

    # receiver ports & berths
    ports_by_id = {p['id']: p for p in ports}
    L = sorted(ports_by_id.keys())

    # FSRU buckets (optional)
    fsru = params.get('fsru', None)
    enable_fsru_buckets = enable_fsru_buckets and (fsru is not None)

    # carbon price
    tau = float(params.get('carbon_price', 0.0))

    # indices, maps
    I = [m['id'] for m in missions]
    V = [v['id'] for v in vessels]
    M_by_id = {m['id']: m for m in missions}
    V_by_id = {v['id']: v for v in vessels}

    # mission data
    l_of = {i: int(M_by_id[i]['unload_port_id']) for i in I}
    d  = {i: float(M_by_id[i]['demand']) for i in I}
    hL = {i: float(M_by_id[i]['ht1']) for i in I}
    hU = {i: float(M_by_id[i]['ht2']) for i in I}
    aL = {i: float(M_by_id[i]['twl_pick_up']) for i in I}
    bL = {i: float(M_by_id[i]['twu_pick_up']) for i in I}
    aU = {i: float(M_by_id[i]['twl_deliver']) for i in I}
    bU = {i: float(M_by_id[i]['twu_deliver']) for i in I}

    # sailing durations (mission-based per speed)
    t_out = {(i,k): float(M_by_id[i]['rt1'][k]) for i in I for k in K}
    t_ret = {(i,k): float(M_by_id[i]['rt2'][k]) for i in I for k in K}
    max_tret = max(t_ret.values()) if t_ret else 0.0
    max_hu = max(hU.values()) if hU else 0.0
    max_bU = max(bU.values()) if bU else H_nom

    # vessel data
    w       = {v: float(V_by_id[v]['capacity']) for v in V}
    rent    = {v: float(V_by_id[v]['rent_day']) for v in V}
    start_t = {v: float(V_by_id[v].get('start_time', 0.0)) for v in V}
    v_name  = {v: V_by_id[v].get('name', f"V{v}") for v in V}
    v_type  = {v: ("rent" if V_by_id[v].get('vt', 1) == 1 else "own") for v in V}

    # per-time cost & emission rate per speed
    speedrent     = {(v,k): float(V_by_id[v]['speedrent'][k])    for v in V for k in K}
    emission_rate = {(v,k): float(V_by_id[v]['speed_carbon'][k]) for v in V for k in K}

    # operational cost rate used in objective
    # Unified to use pure speedrent as op-cost (aligns with B&P):
    # c_ops = speedrent
    c_ops = {(v,k): speedrent[(v,k)] for v in V for k in K}

    c_out = {(i,v,k): c_ops[(v,k)] * t_out[(i,k)] for i in I for v in V for k in K}
    c_ret = {(i,v,k): c_ops[(v,k)] * t_ret[(i,k)] for i in I for v in V for k in K}
    e_out = {(i,v,k): emission_rate[(v,k)] * t_out[(i,k)] for i in I for v in V for k in K}
    e_ret = {(i,v,k): emission_rate[(v,k)] * t_ret[(i,k)] for i in I for v in V for k in K}

    # berths
    B_l = {l: list(range(int(ports_by_id[l].get('berth_count', 1)))) for l in L}
    B0 = list(range(nb0))

    # feasible pairs by capacity
    feasible_vessels_for_i = {i: [v for v in V if w[v] + 1e-9 >= d[i]] for i in I}

    # time bounds
    H_t = H_nom
    # Safe upper bound for hire span should include unload duration as well
    H_span = max(H_nom, max_bU + max_hu + max_tret)

    # fallback costs
    c_fb = {}
    if allow_fallback:
        cand_keys_mission = ['fallback_cost', 'pipeline_cost', 'pipe_cost', 'alt_cost', 'gamma_cost']
        unit_keys_params  = ['pipeline_unit_cost', 'fallback_unit_cost']
        scalar_keys_params= ['fallback_cost', 'pipeline_cost']
        for i in I:
            if fallback_cost_override is not None:
                c_fb[i] = float(fallback_cost_override); continue
            used = False
            for k in cand_keys_mission:
                if k in M_by_id[i]: c_fb[i] = float(M_by_id[i][k]); used = True; break
            if used: continue
            for k in scalar_keys_params:
                if k in params: c_fb[i] = float(params[k]); used = True; break
            if used: continue
            for k in unit_keys_params:
                if k in params: c_fb[i] = float(params[k]) * d[i]; used = True; break
            if used: continue
            c_fb[i] = 1e6 * d[i]

    # ---------------------------- Build model ----------------------------
    mdl = Model(name="Compact_MILP_Gamma0_IND_NoBigM_EXPORT", log_output=log_output)
    if mip_gap is not None:
        mdl.parameters.mip.tolerances.mipgap = mip_gap
    if time_limit is not None and time_limit > 0:
        mdl.parameters.timelimit = time_limit
    if threads is not None and threads > 0:
        try:
            mdl.parameters.threads = int(threads)
        except Exception:
            pass
    if presolve_off:
        mdl.parameters.preprocessing.presolve = 0
        mdl.parameters.preprocessing.boundstrength = 0

    # vars
    z   = {(i,v): mdl.binary_var(name=f"z_{i}_{v}") for i in I for v in feasible_vessels_for_i[i]}
    y_v = {v: mdl.binary_var(name=f"y_{v}") for v in V}

    if allow_fallback:
        gamma = {i: mdl.binary_var(name=f"gamma_{i}") for i in I}
        alpha = {i: mdl.binary_var(name=f"alpha_{i}") for i in I}  # 1=shipped; 0=fallback
    else:
        gamma = {}
        alpha = {i: mdl.binary_var(name=f"alpha_{i}") for i in I}  # fixed to 1 by constraints below

    node_set_out = [SRC] + I
    node_set_in  = I + [SNK]

    x = {}
    for v in V:
        for i in node_set_out:
            for j in node_set_in:
                if i == j: continue
                if i == SRC and j == SNK: continue
                x[(i,j,v)] = mdl.binary_var(name=f"x_{i}_{j}_{v}")

    TL = {i: mdl.continuous_var(lb=0, ub=H_t, name=f"TL_{i}") for i in I}
    TU = {i: mdl.continuous_var(lb=0, ub=H_t, name=f"TU_{i}") for i in I}

    y_out = {(i,v,k): mdl.binary_var(name=f"yout_{i}_{v}_{k}") for i in I for v in feasible_vessels_for_i[i] for k in K}
    y_ret = {(i,v,k): mdl.binary_var(name=f"yret_{i}_{v}_{k}") for i in I for v in feasible_vessels_for_i[i] for k in K}
    Hv   = {v: mdl.continuous_var(lb=0, ub=H_span, name=f"H_{v}") for v in V}

    # berth vars
    r = {(i,b0): mdl.binary_var(name=f"r_{i}_{b0}") for i in I for b0 in B0}
    eta = {(i,j,b0): mdl.binary_var(name=f"eta_{i}_{j}_{b0}")
           for b0 in B0 for idx_i,i in enumerate(I) for j in I[idx_i+1:]}

    q = {(i,l,b): mdl.binary_var(name=f"q_{i}_{l}_{b}") for i in I for l in L for b in B_l.get(l, [])}
    xi = {}
    for l in L:
        Ii = [i for i in I if l_of[i] == l]
        for idx_i, i in enumerate(Ii):
            for j in Ii[idx_i+1:]:
                for b in B_l[l]:
                    xi[(i,j,l,b)] = mdl.binary_var(name=f"xi_{i}_{j}_{l}_{b}")

    # FSRU buckets
    if enable_fsru_buckets:
        edges = [float(x_) for x_ in fsru['bucket_edges']]
        B = list(range(len(edges)-1))
        o = {(i,b): mdl.continuous_var(lb=0, ub=edges[b+1]-edges[b], name=f"o_{i}_{b}") for i in I for b in B}
        u = {(i,b): mdl.binary_var(name=f"u_{i}_{b}") for i in I for b in B}
        S_b = {b: float(fsru['S'][b]) for b in B}
        R_max = float(fsru.get('Rmax', 1e9))
        I0 = float(fsru.get('I0', 0.0))
        Imax_raw = fsru.get('Imax', 'inf')
        I_max = None if (isinstance(Imax_raw, str) and Imax_raw.lower() == 'inf') else float(Imax_raw)
        r_rate = {i: (d[i] / max(hL[i], 1e-6)) for i in I}
        tau_b = {b: edges[b] for b in B}
        len_b = {b: edges[b+1] - edges[b] for b in B}
    else:
        o = {}
        u = {}
        S_b = {}
        R_max = None
        I0 = None
        I_max = None
        r_rate = {}
        tau_b = {}
        len_b = {}
        B = []

    # ---------------------------- Objective ----------------------------
    # Hire (charter) cost: default counts full hire span; optional port-only (load/unload) hire to align with B&P
    if hire_port_only:
        obj_hire = mdl.sum(rent[v] * hL[i] * z[(i,v)] for i in I for v in V if (i,v) in z) \
                 + mdl.sum(rent[v] * hU[i] * z[(i,v)] for i in I for v in V if (i,v) in z)
    else:
        obj_hire = mdl.sum(rent[v]*Hv[v] for v in V)
    obj_ops  = mdl.sum(c_out[(i,v,k)]*y_out[(i,v,k)] for i in I for v in feasible_vessels_for_i[i] for k in K) \
             + mdl.sum(c_ret[(i,v,k)]*y_ret[(i,v,k)] for i in I for v in feasible_vessels_for_i[i] for k in K)
    obj_co2  = tau * ( mdl.sum(e_out[(i,v,k)]*y_out[(i,v,k)] for i in I for v in feasible_vessels_for_i[i] for k in K)
                     + mdl.sum(e_ret[(i,v,k)]*y_ret[(i,v,k)] for i in I for v in feasible_vessels_for_i[i] for k in K) )
    obj_fb = 0
    if allow_fallback:
        obj_fb = mdl.sum((c_fb[i]) * (1 - alpha[i]) for i in I)
    mdl.minimize(obj_hire + obj_ops + obj_co2 + obj_fb)

    # ---------------------------- Constraints ----------------------------
    # coverage & link alpha/gamma
    for i in I:
        sumz_i = mdl.sum(z.get((i,v), 0) for v in V)
        if allow_fallback:
            mdl.add_constraint(sumz_i == alpha[i], ctname=f"alpha_eq_sumz_{i}")
            mdl.add_constraint(alpha[i] + (gamma[i]) == 1, ctname=f"alpha_gamma_{i}")
        else:
            mdl.add_constraint(sumz_i == 1, ctname=f"assign_sum_{i}")
            mdl.add_constraint(alpha[i] == 1, ctname=f"alpha_fix_{i}")

    # arc flow per vessel
    for v in V:
        for i in I:
            mdl.add_constraint(mdl.sum(x.get((i,j,v), 0) for j in node_set_in if j != i) == z.get((i,v), 0),
                               ctname=f"outdeg_{i}_{v}")
            mdl.add_constraint(mdl.sum(x.get((j,i,v), 0) for j in node_set_out if j != i) == z.get((i,v), 0),
                               ctname=f"indeg_{i}_{v}")

    # start/end equals y_v; link y_v with z
    for v in V:
        mdl.add_constraint(mdl.sum(x.get((SRC,j,v), 0) for j in I) == y_v[v], ctname=f"start_{v}")
        mdl.add_constraint(mdl.sum(x.get((i,SNK,v), 0) for i in I) == y_v[v], ctname=f"end_{v}")
        mdl.add_constraint(y_v[v] <= mdl.sum(z.get((i,v),0) for i in I), ctname=f"yv_le_sumz_{v}")
        for i in I:
            if (i,v) in z:
                mdl.add_constraint(y_v[v] >= z[(i,v)], ctname=f"yv_ge_z_{i}_{v}")

    # capacity (fixed)
    for i in I:
        for v in V:
            if (i,v) in z:
                mdl.add_constraint(d[i] * z[(i,v)] <= w[v], ctname=f"cap_{i}_{v}")

    # speed choice
    for i in I:
        for v in V:
            if (i,v) in z:
                mdl.add_constraint(mdl.sum(y_out[(i,v,k)] for k in K) == z[(i,v)], ctname=f"yout1_{i}_{v}")
                mdl.add_constraint(mdl.sum(y_ret[(i,v,k)] for k in K) == z[(i,v)],  ctname=f"yret1_{i}_{v}")

    # time windows (indicators)
    for i in I:
        mdl.add_indicator(alpha[i], TL[i] >= aL[i])
        mdl.add_indicator(alpha[i], TL[i] <= bL[i])
        mdl.add_indicator(alpha[i], TU[i] >= aU[i])
        mdl.add_indicator(alpha[i], TU[i] <= bU[i])

    # within-mission timing
    for i in I:
        for v in V:
            if (i,v) in z:
                mdl.add_indicator(z[(i,v)], TU[i] >= TL[i] + hL[i] + mdl.sum(t_out[(i,k)] * y_out[(i,v,k)] for k in K))

    # cross-mission timing
    for v in V:
        for i in I:
            for j in I:
                if i == j: continue
                mdl.add_indicator(x[(i,j,v)],
                    TL[j] >= TU[i] + hU[i] + mdl.sum(t_ret[(i,k)] * y_ret.get((i,v,k), 0) for k in K))

    # availability for first task
    for v in V:
        for j in I:
            mdl.add_indicator(x[(SRC,j,v)], TL[j] >= start_t[v])

    # hire span (with safe upper bound)
    for v in V:
        # Anchor hire span at TL of first mission (exclude pre-load wait from start_time)
        for j in I:
            for i in I:
                s_ji_v = mdl.binary_var(name=f"s_hire_{j}_{i}_{v}")
                # s_ji_v is AND of start arc (SRC->j) and end arc (i->SNK) for vessel v
                mdl.add_constraint(s_ji_v <= x.get((SRC, j, v), 0))
                mdl.add_constraint(s_ji_v <= x.get((i, SNK, v), 0))
                mdl.add_constraint(s_ji_v >= x.get((SRC, j, v), 0) + x.get((i, SNK, v), 0) - 1)
                # When s_ji_v = 1, hire span must cover [TL[j], TU[i] + unload(i) + return(i)]
                mdl.add_indicator(s_ji_v,
                    Hv[v] >= TU[i] + hU[i] + mdl.sum(t_ret[(i,k)] * y_ret.get((i,v,k), 0) for k in K) - TL[j])
        mdl.add_constraint(Hv[v] <= H_span * y_v[v], ctname=f"Hcap_{v}")

    # berth assignment: exactly 1 berth if alpha=1
    for i in I:
        mdl.add_constraint(mdl.sum(r[(i,b0)] for b0 in B0) == alpha[i], ctname=f"r_assign_{i}")

    # FSRU non-overlap (AND + indicators, no Big-M)
    for b0 in B0:
        for idx, i in enumerate(I):
            for j in I[idx+1:]:
                s_ijb = mdl.binary_var(name=f"s_fsru_{i}_{j}_{b0}")
                w_ijb = mdl.binary_var(name=f"w_fsru_{i}_{j}_{b0}")  # j after i
                u_ijb = mdl.binary_var(name=f"u_fsru_{i}_{j}_{b0}")  # i after j
                mdl.add_constraint(s_ijb <= r[(i,b0)])
                mdl.add_constraint(s_ijb <= r[(j,b0)])
                mdl.add_constraint(s_ijb >= r[(i,b0)] + r[(j,b0)] - 1)
                mdl.add_constraint(w_ijb <= s_ijb)
                mdl.add_constraint(w_ijb <= eta[(i,j,b0)])
                mdl.add_constraint(w_ijb >= s_ijb + eta[(i,j,b0)] - 1)
                mdl.add_constraint(u_ijb <= s_ijb)
                mdl.add_constraint(u_ijb <= 1 - eta[(i,j,b0)])
                mdl.add_constraint(u_ijb >= s_ijb - eta[(i,j,b0)])
                mdl.add_indicator(w_ijb, TL[j] >= TL[i] + hL[i])
                mdl.add_indicator(u_ijb, TL[i] >= TL[j] + hL[j])

    # port berth assignment & non-overlap
    for i in I:
        l = l_of[i]
        mdl.add_constraint(mdl.sum(q[(i,l,b)] for b in B_l.get(l, [])) == alpha[i], ctname=f"q_assign_{i}_{l}")

    for l in L:
        Ii = [i for i in I if l_of[i] == l]
        for idx, i in enumerate(Ii):
            for j in Ii[idx+1:]:
                for b in B_l[l]:
                    s_ijb = mdl.binary_var(name=f"s_port_{i}_{j}_{l}_{b}")
                    w_ijb = mdl.binary_var(name=f"w_port_{i}_{j}_{l}_{b}")
                    u_ijb = mdl.binary_var(name=f"u_port_{i}_{j}_{l}_{b}")
                    mdl.add_constraint(s_ijb <= q[(i,l,b)])
                    mdl.add_constraint(s_ijb <= q[(j,l,b)])
                    mdl.add_constraint(s_ijb >= q[(i,l,b)] + q[(j,l,b)] - 1)
                    mdl.add_constraint(w_ijb <= s_ijb)
                    mdl.add_constraint(w_ijb <= xi[(i,j,l,b)])
                    mdl.add_constraint(w_ijb >= s_ijb + xi[(i,j,l,b)] - 1)
                    mdl.add_constraint(u_ijb <= s_ijb)
                    mdl.add_constraint(u_ijb <= 1 - xi[(i,j,l,b)])
                    mdl.add_constraint(u_ijb >= s_ijb - xi[(i,j,l,b)])
                    mdl.add_indicator(w_ijb, TU[j] >= TU[i] + hU[i])
                    mdl.add_indicator(u_ijb, TU[i] >= TU[j] + hU[j])

    # FSRU buckets (optional)
    if enable_fsru_buckets:
        edges = fsru['bucket_edges']
        B = list(range(len(edges)-1))
        for i in I:
            mdl.add_constraint(mdl.sum(o[(i,b)] for b in B) == hL[i] * alpha[i], ctname=f"bucket_cover_{i}")
            for b in B:
                mdl.add_constraint(o[(i,b)] <= len_b[b] * u[(i,b)], ctname=f"bucket_cap_{i}_{b}")
                mdl.add_indicator(u[(i,b)], TL[i] <= tau_b[b] + len_b[b])
                mdl.add_indicator(u[(i,b)], TL[i] + hL[i] >= tau_b[b])
        for b in B:
            mdl.add_constraint(mdl.sum(r_rate[i] * o[(i,b)] for i in I) <= R_max * len_b[b], ctname=f"fsru_ratecap_{b}")
        for b_end in B:
            buckets_up_to = [b for b in B if b <= b_end]
            lhs = mdl.sum(r_rate[i] * o[(i,b)] for i in I for b in buckets_up_to)
            rhs_supply = I0 + sum(S_b[b] for b in buckets_up_to)
            mdl.add_constraint(lhs <= rhs_supply, ctname=f"inv_prefix_upper_{b_end}")
            if I_max is not None:
                mdl.add_constraint(sum(S_b[b] for b in buckets_up_to) - lhs <= I_max,
                                   ctname=f"inv_prefix_cap_{b_end}")

    # optional export model
    if export_lp:
        try:
            mdl.export_as_lp(export_lp)
            print(f"[INFO] Exported LP to: {export_lp}")
        except Exception as e:
            print("[WARN] LP export failed:", e)
    if export_mps:
        try:
            mdl.export_as_mps(export_mps)
            print(f"[INFO] Exported MPS to: {export_mps}")
        except Exception as e:
            print("[WARN] MPS export failed:", e)

    # ---------------------------- Solve ----------------------------
    sol = mdl.solve()
    if not sol:
        print("No solution found. Status:", mdl.solve_details.status)
        if HAS_CR:
            try:
                cr = ConflictRefiner()
                cref = cr.refine_conflict(mdl)
                print("[Conflict] Found conflict; sample constraints:")
                for ct, ctype in cref.iter_constraints():
                    try:
                        print("  -", ct.name, ctype)
                    except Exception:
                        print("  -", str(ct), ctype)
            except Exception as e:
                print("[Conflict] Refiner failed:", e)
        else:
            print("[Hint] Consider upgrading DOcplex or using conflict_refiner module.")
        return None

    runtime_sec = time.time() - t0
    print("Status:", mdl.solve_details.status)
    print("Objective value:", mdl.objective_value)

    # ---------------------------- Export Solution JSON ----------------------------
    result_json = export_solution_json(
        dat=dat,
        I=I, V=V, K=K,
        ports_by_id=ports_by_id, V_by_id=V_by_id, l_of=l_of,
        hL=hL, hU=hU, t_out=t_out, t_ret=t_ret,
        tau=tau,
        z=z, x=x, TL=TL, TU=TU, y_out=y_out, y_ret=y_ret, Hv=Hv, y_v=y_v,
        rent=rent, speedrent=speedrent, c_ops=c_ops, emission_rate=emission_rate, start_t=start_t,
        sol=sol, runtime_sec=runtime_sec, input_path=json_path,
        tag=params.get("tag", "")
    )

    # ---------------------------- Export Non-zero Variables JSON ----------------------------
    if export_vars_nonzero:
        try:
            eps = 1e-9
            vars_nonzero = []
            for v in mdl.iter_variables():
                try:
                    val = mdl.solution.get_value(v)
                except Exception:
                    val = None
                if val is None:
                    continue
                if abs(val) > eps:
                    vars_nonzero.append({"name": v.name, "value": val})
            payload = {
                "instance": dat.get("params", {}).get("tag", ""),
                "objective": mdl.objective_value,
                "status": str(mdl.solve_details.status),
                "runtime_sec": runtime_sec,
                "variables_nonzero": vars_nonzero
            }
            import json as _json
            os.makedirs(os.path.dirname(export_vars_nonzero), exist_ok=True)
            with open(export_vars_nonzero, "w", encoding="utf-8") as fo:
                _json.dump(payload, fo, ensure_ascii=False, indent=2)
            print(f"[OK] Exported non-zero variables JSON to: {export_vars_nonzero}")
        except Exception as e:
            print(f"[WARN] Failed to export non-zero variables JSON: {e}")
    return result_json


# =============================== Exporter ===============================
def export_solution_json(dat, I, V, K,
                         ports_by_id, V_by_id, l_of,
                         hL, hU, t_out, t_ret,
                         tau,
                         z, x, TL, TU, y_out, y_ret, Hv, y_v,
                         rent, speedrent, c_ops, emission_rate, start_t,
                         sol, runtime_sec, input_path, tag="") -> Dict[str, Any]:
    """Build JSON similar to user's example (per-vessel schedule with stages)."""

    def vval(dic, key, default=0.0):
        """get value from decision var or default"""
        var = dic.get(key, None)
        return float(sol.get_value(var)) if var is not None else float(default)

    missions = dat["missions"]
    params   = dat.get("params", {})
    speed_count = int(params.get("speed_count", len(K)))

    # meta
    meta = {
        "tag": tag or os.path.splitext(os.path.basename(input_path))[0],
        "gamma": float(params.get("gamma", 0.0)),   # keep as provided if needed
        "carbon": float(tau),
        "speed_count": speed_count,
        "input": str(input_path),
        "runtime_sec": float(runtime_sec),
    }

    schedules: List[Dict[str, Any]] = []

    # Per used vessel
    for v in V:
        if vval(y_v, v, 0.0) < 0.5:
            continue

        # find first mission on v
        first_list = [j for j in I if vval(x, (SRC, j, v), 0.0) > 0.5]
        if not first_list:
            continue
        cur = first_list[0]

        # walk sequence
        order = []
        seen = set()
        while True:
            if cur in seen:
                break
            seen.add(cur)
            order.append(cur)
            nxt_list = [j for j in I + [SNK] if j != cur and vval(x, (cur, j, v), 0.0) > 0.5]
            if not nxt_list:
                break
            nxt = nxt_list[0]
            if nxt == SNK:
                break
            cur = nxt

        if not order:
            continue

        vessel_header = {
            "id": v,
            "name": V_by_id[v].get("name", f"V{v}"),
            "type": "rent",
            "start_time": float(start_t[v]),
            "charter_start_time": float(vval(TL, order[0], start_t[v])),  # choose TL of first mission
            "rent_day": float(rent[v])
        }

        vessel_missions: List[Dict[str, Any]] = []
        total_ops_cost = 0.0
        total_emis = 0.0
        total_carbon_cost = 0.0

        prev_end = vessel_header["charter_start_time"]

        for i in order:
            if vval(z, (i, v), 0.0) < 0.5:
                continue

            # chosen speeds
            k_out = max(K, key=lambda kk: vval(y_out, (i, v, kk), 0.0))
            k_ret = max(K, key=lambda kk: vval(y_ret, (i, v, kk), 0.0))

            tL = float(vval(TL, i, 0.0))
            tU = float(vval(TU, i, 0.0))
            hl = float(hL[i]); hu = float(hU[i])
            tout = float(t_out[(i, k_out)]); tret = float(t_ret[(i, k_ret)])

            stages: List[Dict[str, Any]] = []

            # wait before loading (if any)
            if prev_end + 1e-9 < tL:
                stages.append({
                    "type": "load_wait",
                    "start": prev_end,
                    "end": tL,
                    "duration": round(tL - prev_end, 6),
                    "stage_cost_rent": round(float(rent[v]) * (tL - prev_end), 6),
                    "stage_cost_ops": 0.0,
                    "stage_cost_carbon": 0.0,
                    "stage_cost_total": round(float(rent[v]) * (tL - prev_end), 6),
                })
                prev_end = tL

            # load
            stages.append({
                "type": "load_op",
                "start": tL,
                "end": tL + hl,
                "duration": float(hl),
                "stage_cost_rent": round(float(rent[v]) * float(hl), 6),
                "stage_cost_ops": 0.0,
                "stage_cost_carbon": 0.0,
                "stage_cost_total": round(float(rent[v]) * float(hl), 6),
            })
            prev_end = tL + hl

            # sail to unload (use nominal tout for cost/emission)
            # Dynamically map speed labels by duration (shorter → faster)
            try:
                out_durations = [float(t_out[(i, kk)]) for kk in K]
            except Exception:
                out_durations = [float(tout)]
            tier_out = _speed_tier_and_label_from_durations(k_out, out_durations)
            sail_out_cost = float(c_ops[(v, k_out)] * tout)
            sail_out_emis = float(emission_rate[(v, k_out)] * tout)
            sail_out_carbon = float(tau * sail_out_emis)

            stages.append({
                "type": "sail_to_unload",
                "start": prev_end,
                "end": prev_end + tout,
                "duration": float(tout),
                "speed_index": int(k_out),
                "speed_tier": tier_out["tier"],
                "speed_label": tier_out["label"],
                "sailing_cost": round(sail_out_cost, 6),
                "sailing_emission": round(sail_out_emis, 6),
                "sailing_carbon_cost": round(sail_out_carbon, 6),
                "stage_cost_rent": round(float(rent[v]) * float(tout), 6),
                "stage_cost_ops": round(sail_out_cost, 6),
                "stage_cost_carbon": round(sail_out_carbon, 6),
                "stage_cost_total": round(sail_out_cost + sail_out_carbon+float(rent[v]) * float(tout), 6),
                # analysis fields for strict identity verification
                "rent_day": float(rent[v]),
                "speedrent_used": float(speedrent[(v, k_out)]),
                "milp_ops_rate": float(c_ops[(v, k_out)]),
                "bp_rate": float(speedrent[(v, k_out)]),
                "delta_rate_bp_minus_ops": float(speedrent[(v, k_out)] - c_ops[(v, k_out)]),
                "delta_total_bp_minus_ops": float((speedrent[(v, k_out)] - c_ops[(v, k_out)]) * tout),
                "min_rd_sr_rate": float(min(rent[v], speedrent[(v, k_out)])),
                "min_rd_sr_total": float(min(rent[v], speedrent[(v, k_out)]) * tout),
                "clipped_zero": bool(c_ops[(v, k_out)] == 0.0)
            })
            prev_end = prev_end + tout

            # wait-for-unload if needed (tU could be later than arrival)
            if prev_end + 1e-9 < tU:
                stages.append({
                    "type": "wait_unload",
                    "start": prev_end,
                    "end": tU,
                    "duration": round(tU - prev_end, 6),
                    "stage_cost_rent": round(float(rent[v]) * (tU - prev_end), 6),
                    "stage_cost_ops": 0.0,
                    "stage_cost_carbon": 0.0,
                    "stage_cost_total": round(float(rent[v]) * (tU - prev_end), 6)
                })
                prev_end = tU

            # unload
            stages.append({
                "type": "unload_op",
                "start": prev_end,
                "end": prev_end + hu,
                "duration": float(hu),
                "stage_cost_rent": round(float(rent[v]) * float(hu), 6),
                "stage_cost_ops": 0.0,
                "stage_cost_carbon": 0.0,
                "stage_cost_total": round(float(rent[v]) * float(hu), 6)
            })
            prev_end = prev_end + hu

            # sail return
            # Dynamically map speed labels by duration (shorter → faster)
            try:
                ret_durations = [float(t_ret[(i, kk)]) for kk in K]
            except Exception:
                ret_durations = [float(tret)]
            tier_ret = _speed_tier_and_label_from_durations(k_ret, ret_durations)
            sail_ret_cost = float(c_ops[(v, k_ret)] * tret)
            sail_ret_emis = float(emission_rate[(v, k_ret)] * tret)
            sail_ret_carbon = float(tau * sail_ret_emis)

            stages.append({
                "type": "sail_return",
                "start": prev_end,
                "end": prev_end + tret,
                "duration": float(tret),
                "speed_index": int(k_ret),
                "speed_tier": tier_ret["tier"],
                "speed_label": tier_ret["label"],
                "sailing_cost": round(sail_ret_cost, 6),
                "sailing_emission": round(sail_ret_emis, 6),
                "sailing_carbon_cost": round(sail_ret_carbon, 6),
                "stage_cost_rent": round(float(rent[v]) * float(tret), 6),
                "stage_cost_ops": round(sail_ret_cost, 6),
                "stage_cost_carbon": round(sail_ret_carbon, 6),
                "stage_cost_total": round(sail_ret_cost + sail_ret_carbon+float(rent[v]) * float(tret), 6),
                # analysis fields for strict identity verification
                "rent_day": float(rent[v]),
                "speedrent_used": float(speedrent[(v, k_ret)]),
                "milp_ops_rate": float(c_ops[(v, k_ret)]),
                "bp_rate": float(speedrent[(v, k_ret)]),
                "delta_rate_bp_minus_ops": float(speedrent[(v, k_ret)] - c_ops[(v, k_ret)]),
                "delta_total_bp_minus_ops": float((speedrent[(v, k_ret)] - c_ops[(v, k_ret)]) * tret),
                "min_rd_sr_rate": float(min(rent[v], speedrent[(v, k_ret)])),
                "min_rd_sr_total": float(min(rent[v], speedrent[(v, k_ret)]) * tret),
                "clipped_zero": bool(c_ops[(v, k_ret)] == 0.0)
            })
            prev_end = prev_end + tret

            total_ops_cost += (sail_out_cost + sail_ret_cost)
            total_emis     += (sail_out_emis + sail_ret_emis)
            total_carbon_cost += (sail_out_carbon + sail_ret_carbon)

            vessel_missions.append({
                "mission_id": int(i),
                "unload_port_id": int(l_of[i]),
                "stages": stages
            })

        hire_cost = float(rent[v] * vval(Hv, v, 0.0))
        # analysis aggregates per vessel
        bp_equiv_sail_cost = 0.0
        min_rd_sr_total_sum = 0.0
        for vm in vessel_missions:
            for st in vm["stages"]:
                if st.get("type") in ("sail_to_unload", "sail_return"):
                    bp_equiv_sail_cost += float(st["bp_rate"]) * float(st["duration"])
                    min_rd_sr_total_sum += float(st["min_rd_sr_total"])

        schedules.append({
            "x": 1.0,
            "vessel": vessel_header,
            "missions": vessel_missions,
            "summary": {
                "total_cost": round(hire_cost + total_ops_cost + total_carbon_cost, 6),
                "hire_cost": round(hire_cost, 6),
                "ops_cost": round(total_ops_cost, 6),
                # new: ops_cost under speedrent (no rent subtraction), equals sum(speedrent_used * duration)
                "ops_cost_new": round(bp_equiv_sail_cost, 6),
                "total_emission": round(total_emis, 6),
                "total_carbon_cost": round(total_carbon_cost, 6),
                # strict identity: sum(bp_rate*duration) - sum(c_ops*duration) == sum(min(rd, sr)*duration)
                "bp_equiv_sail_cost": round(bp_equiv_sail_cost, 6),
                "min_rd_sr_total": round(min_rd_sr_total_sum, 6),
                "identity_epsilon": round(bp_equiv_sail_cost - total_ops_cost - min_rd_sr_total_sum, 12)
            }
        })

    return {"meta": meta, "schedules": schedules}


# =============================== CLI ===============================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("json", help="Path to input JSON (e.g., P30S3M4.json)")
    ap.add_argument("--time_limit", type=int, default=600, help="Solver time limit (seconds)")
    ap.add_argument("--gap", type=float, default=None, help="Relative MIP gap tolerance (e.g., 0.01)")
    ap.add_argument("--no_fsru_buckets", action="store_true", help="Disable optional FSRU bucket constraints")
    ap.add_argument("--opcost_eq_speedrent", action="store_true",
                    help="Use 'speedrent' as pure op-cost (do NOT subtract rent_day)")
    ap.add_argument("--hire_port_only", action="store_true",
                    help="Count charter/hire only on port operations (load/unload), exclude sailing from hire.")
    ap.add_argument("--no_log", action="store_true", help="Disable CPLEX log output")

    # fallback
    ap.add_argument("--no_fallback", action="store_true",
                    help="Disable fallback (gamma_i). If disabled, all missions must be shipped by vessels.")
    ap.add_argument("--fallback_cost", type=float, default=None,
                    help="Override per-mission fallback absolute cost.")

    # debug/infra
    ap.add_argument("--presolve_off", action="store_true", help="Disable CPLEX presolve (debugging only)")
    ap.add_argument("--threads", type=int, default=None, help="CPLEX threads")
    ap.add_argument("--export_lp", type=str, default=None, help="Export LP to this path")
    ap.add_argument("--export_mps", type=str, default=None, help="Export MPS to this path")
    ap.add_argument("--export_vars_nonzero", type=str, default=None, help="Export non-zero variable assignments JSON to this path")

    # solution export
    ap.add_argument("--export_solution", type=str, default=None, help="Export schedule JSON to this path")

    args = ap.parse_args()

    result = build_and_solve(json_path=args.json,
                             time_limit=args.time_limit,
                             enable_fsru_buckets=not args.no_fsru_buckets,
                             use_op_cost_equals_speedrent=args.opcost_eq_speedrent,
                             log_output=not args.no_log,
                             mip_gap=args.gap,
                             allow_fallback=not args.no_fallback,
                             fallback_cost_override=args.fallback_cost,
                             presolve_off=args.presolve_off,
                             threads=args.threads,
                             export_lp=args.export_lp,
                             export_mps=args.export_mps,
                             hire_port_only=args.hire_port_only,
                             export_vars_nonzero=args.export_vars_nonzero)

    if result is None:
        return

    if args.export_solution:
        os.makedirs(os.path.dirname(args.export_solution), exist_ok=True)
        with open(args.export_solution, "w", encoding="utf-8") as fo:
            json.dump(result, fo, ensure_ascii=False, indent=2)
        print(f"[OK] Exported schedule JSON to: {args.export_solution}")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
