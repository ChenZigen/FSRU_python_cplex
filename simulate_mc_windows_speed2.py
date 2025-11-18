# -*- coding: utf-8 -*-
# Event-driven Monte Carlo for MIRP with time windows.
# Adds leg-level on-time rate, tolerant feasibility, mission stats, and resource knobs.

import json
import argparse
import random
import heapq
from dataclasses import dataclass
from typing import Dict, List, Tuple, Optional
import pandas as pd
import math

# -------------------- data classes --------------------
@dataclass
class Mission:
    mid: str
    port: str
    load_tw: Tuple[float, float]
    unload_tw: Tuple[float, float]
    h1: float; dh1: float
    h2: float; dh2: float
    rt1: List[float]; drt1: List[float]
    rt2: List[float]; drt2: List[float]
    # Emergency transport one-off cost (for unexecuted missions)
    em_price: float = 0.0
    # Loading quantity (used for FSRU bucket aggregation and prefix inventory checks)
    qty: float = 0.0

@dataclass
class VesselPlan:
    vessel: str
    sequence: List[str]
    start_time: float = 0.0
    # Planned speed index map: per mission (outbound speed_index, return speed_index)
    speed_idx_by_mid: Optional[Dict[str, Tuple[int, int]]] = None
    # Vessel daily hire rate (per-time cost), from schedule if available
    rent_day: float = 0.0
    # Charter start time (solver uses first task TL as charter_start_time to start rent)
    charter_start_time: float = 0.0
    # Vessel type: 'rent' or 'own' (infer from rent_day if missing)
    vtype: str = "own"

@dataclass
class LegResult:
    mid: Optional[str] = None
    vid: Optional[str] = None
    feasible: bool = True
    cause: Optional[str] = None
    wait_fsru: float = 0.0
    wait_port: float = 0.0
    tardy_load: float = 0.0
    tardy_unload: float = 0.0
    sped_up_out: bool = False
    sped_up_ret: bool = False
    # For cost/emissions: per-stage durations and speed indices
    load_op_dur: float = 0.0
    unload_op_dur: float = 0.0
    sail_out_dur: float = 0.0
    sail_ret_dur: float = 0.0
    speed_out_idx: Optional[int] = None
    speed_ret_idx: Optional[int] = None
    # Whether this is the vessel's first mission (exempt pre-load wait from rent)
    is_first: bool = False

# -------------------- utils --------------------
def sample_one_sided(nom: float, delta: float, rng: random.Random) -> float:
    return float(nom) + (rng.random() * float(delta) if delta and delta > 0 else 0.0)

def speeds_slow_to_fast(durs: List[float]) -> List[int]:
    return sorted(range(len(durs)), key=lambda k: float(durs[k]), reverse=True)

def speeds_fast_to_slow(durs: List[float]) -> List[int]:
    return sorted(range(len(durs)), key=lambda k: float(durs[k]))

# -------------------- resources --------------------
class MultiServer:
    """Shared FIFO resource with limited parallel servers."""
    def __init__(self, capacity: int):
        self.capacity = max(int(capacity), 1)
        self.heap: List[float] = []
    def _release_up_to(self, t: float):
        while self.heap and self.heap[0] <= t:
            heapq.heappop(self.heap)
    def book(self, earliest_start: float, duration: float) -> Tuple[float, float]:
        self._release_up_to(earliest_start)
        if len(self.heap) < self.capacity:
            start = earliest_start
        else:
            start = heapq.heappop(self.heap)
        finish = start + duration
        heapq.heappush(self.heap, finish)
        return start, finish
    def peek_wait_time(self, earliest_start: float) -> float:
        busy = [f for f in self.heap if f > earliest_start]
        if len(busy) < self.capacity:
            return 0.0
        return max(0.0, min(busy) - earliest_start)

class NoQueueServer:
    """No queuing: always start at earliest_start."""
    def book(self, earliest_start: float, duration: float) -> Tuple[float, float]:
        return earliest_start, earliest_start + duration
    def peek_wait_time(self, earliest_start: float) -> float:
        return 0.0

# -------------------- loaders --------------------
def load_instance(path: str) -> Tuple[
    Dict[str, Mission],
    Dict[str, int],
    int,
    Dict[str, List[float]],
    Dict[str, float],
    Dict[str, List[float]],
    Dict[str, Dict[str, List[float]]],
]:
    with open(path, "r", encoding="utf-8") as f:
        inst = json.load(f)

    # ports: list[{id, berth_count}] or dict
    port_caps: Dict[str, int] = {}
    ports_raw = inst.get("ports", []) or []
    if isinstance(ports_raw, list):
        for i, p in enumerate(ports_raw):
            if not isinstance(p, dict): continue
            pid = p.get("id", i); cap = int(p.get("berth_count", 1))
            port_caps[str(pid)] = cap
    elif isinstance(ports_raw, dict):
        for _, pdata in ports_raw.items():
            pid = (pdata or {}).get("id")
            cap = int((pdata or {}).get("berth_count", 1))
            port_caps[str(pid)] = cap

    # FSRU berths (fallback to params.load_berth_count)
    fsru_caps = inst.get("fsru_berths") or inst.get("n_b0") or inst.get("n_fsru")
    if fsru_caps is None:
        fsru_caps = (inst.get("params") or {}).get("load_berth_count", 1)
    fsru_caps = max(int(fsru_caps or 1), 1)

    # missions
    missions: Dict[str, Mission] = {}
    for m in inst.get("missions", []):
        mid = str(m.get("id"))
        if not mid: continue
        port_key = str(m.get("unload_port_id", m.get("port_id", 0)))
        L_l = float(m.get("twl_pick_up", 0.0)); L_u = float(m.get("twu_pick_up", 1e9))
        U_l = float(m.get("twl_deliver", 0.0)); U_u = float(m.get("twu_deliver", 1e9))
        h1  = float(m.get("ht1", 0.0));        dh1 = float(m.get("delta_ht1", 0.0) or 0.0)
        h2  = float(m.get("ht2", 0.0));        dh2 = float(m.get("delta_ht2", 0.0) or 0.0)
        rt1  = list(map(float, m.get("rt1", [6,7,8])))
        drt1 = list(map(float, m.get("delta_rt1", [0,0,0]) or [0,0,0]))
        rt2  = list(map(float, m.get("rt2", [6,7,8])))
        drt2 = list(map(float, m.get("delta_rt2", [0,0,0]) or [0,0,0]))
        em_price = float(m.get("em_price", 0.0) or 0.0)
        qty = float(m.get("quantity", m.get("demand", 0.0)) or 0.0)
        missions[mid] = Mission(
            mid=mid, port=port_key, load_tw=(L_l, L_u), unload_tw=(U_l, U_u),
            h1=h1, dh1=dh1, h2=h2, dh2=dh2, rt1=rt1, drt1=drt1, rt2=rt2, drt2=drt2,
            em_price=em_price, qty=qty
        )
        if port_key not in port_caps: port_caps[port_key] = 1

    # Parse cost/carbon-related parameters (from instance.params)
    params = inst.get("params", {}) or {}
    speed_cost = list(map(float, params.get("speed_cost", []))) or []
    speed_carbon = list(map(float, params.get("speed_carbon", []))) or []
    carbon_price = float(params.get("carbon_price", 0.0) or 0.0)
    carbon_piecewise = int(1 if (params.get("carbon_piecewise") not in [None, 0, "0", "", False]) else 0)
    carbon_tiers = list(map(float, params.get("carbon_tiers", []))) or []
    carbon_caps_raw = params.get("carbon_caps", []) or []
    carbon_caps: List[float] = []
    try:
        for c in carbon_caps_raw:
            if c in [None, "inf", "INF", "infty", "infinity"]:
                carbon_caps.append(float("inf"))
            else:
                carbon_caps.append(float(c))
    except Exception:
        carbon_caps = []

    rates = {"speed_cost": speed_cost, "speed_carbon": speed_carbon}
    prices = {"carbon_price": carbon_price, "carbon_piecewise": float(carbon_piecewise)}
    piecewise = {"tiers": carbon_tiers, "caps": carbon_caps}
    # Per-vessel rates: read from instance.vessels when available, used to compute sailing costs and emissions per vessel
    vessel_rates: Dict[str, Dict[str, List[float]]] = {}
    try:
        vlist = inst.get("vessels", []) or []
        for v in vlist:
            name = str(v.get("name", v.get("id", "")))
            vid = str(v.get("id", ""))
            sp_cost = list(map(float, (v.get("speedrent", []) or [])))
            sp_carbon = list(map(float, (v.get("speed_carbon", []) or [])))
            if sp_cost or sp_carbon:
                payload = {"speed_cost": sp_cost, "speed_carbon": sp_carbon}
                if name:
                    vessel_rates[name] = payload
                if vid and vid != name:
                    vessel_rates[vid] = payload
    except Exception:
        pass

    return missions, port_caps, fsru_caps, rates, prices, piecewise, vessel_rates

# -------------------- FSRU unified parameters and bucket utilities --------------------
def _get_horizon_len_from_cfg(cfg: Dict[str, object]) -> int:
    try:
        params = cfg.get("params") or {}
        H = int((params or {}).get("horizon_length", 0) or 0)
        return int(H if H > 0 else 0)
    except Exception:
        return 0

def get_fsru_setup_unified(cfg: Dict[str, object]) -> Dict[str, object]:
    """Align with solver_core_unified.py:
    - Bucket length = 1 (consistent with Param.fsru_bucket_hours)
    - Number of buckets = horizon length H
    - Rmax/I0/Imax/s read from params.fsru with same keys
    - Supply vector S = [s] * H (s defaults to 0)
    """
    params = cfg.get("params") or {}
    H = _get_horizon_len_from_cfg(cfg)
    fsru = params.get("fsru") or {}
    rmax = float(fsru.get("Rmax", 0.0) or 0.0)
    i0 = float(fsru.get("I0", 0.0) or 0.0)
    imax = float(fsru.get("Imax", float("inf")))
    s = float(fsru.get("s", 0.0) or 0.0)
    S = [s] * (H if H > 0 else 0)
    return {
        "horizon_length": H,
        "bucket_hours": 1.0,
        "Rmax": rmax,
        "I0": i0,
        "Imax": imax,
        "S": S,
        # Unified enable flag: enabled if any of Rmax/Imax/I0/S are non-default; also respects fsru_enable
        "enable": int(1 if ((params.get("fsru_enable") not in [None, 0, "0", False]) or rmax or i0 or (imax != float("inf")) or any(S)) else 0)
    }

def _overlap_amount(st: float, dur: float, bucket_idx: int, bucket_len: float = 1.0) -> float:
    """Compute overlap length between [st, st+dur] and bucket [b*len, (b+1)*len] (in steps)."""
    a0 = float(st); a1 = float(st + dur)
    b0 = float(bucket_idx * bucket_len); b1 = float((bucket_idx + 1) * bucket_len)
    lo = max(a0, b0); hi = min(a1, b1)
    return float(max(0.0, hi - lo))

def load_schedule(path: str) -> List[VesselPlan]:
    with open(path, "r", encoding="utf-8") as f:
        sch = json.load(f)

    vessels: List[VesselPlan] = []
    if isinstance(sch, dict) and "schedules" in sch:
        for it in sch["schedules"]:
            vinfo = it.get("vessel", {}) or {}
            vid = str(vinfo.get("name", vinfo.get("id", "V?")))
            vstart = float(vinfo.get("start_time", vinfo.get("charter_start_time", 0.0)))
            rent_day = float(vinfo.get("rent_day", 0.0) or 0.0)
            cstart = float(vinfo.get("charter_start_time", 0.0) or 0.0)
            vtype = str(vinfo.get("type", "")) or ("rent" if rent_day > 0 else "own")
            seq = []
            sp_map: Dict[str, Tuple[int, int]] = {}
            for mm in it.get("missions", []):
                if isinstance(mm, dict) and "mission_id" in mm: seq.append(str(mm["mission_id"]))
                else: seq.append(str(mm))
                # Parse per-mission stage speed indices when available
                try:
                    mid_key = str(mm.get("mission_id", mm.get("id"))) if isinstance(mm, dict) else None
                    stages = mm.get("stages") if isinstance(mm, dict) else None
                    if mid_key and isinstance(stages, list):
                        out_si = None; ret_si = None
                        for st in stages:
                            t = st.get("type")
                            if t == "sail_to_unload":
                                si = st.get("speed_index")
                                if isinstance(si, (int, float)):
                                    out_si = int(si)
                            elif t == "sail_return":
                                si = st.get("speed_index")
                                if isinstance(si, (int, float)):
                                    ret_si = int(si)
                        if (out_si is not None) or (ret_si is not None):
                            sp_map[mid_key] = (out_si if out_si is not None else -1,
                                               ret_si if ret_si is not None else -1)
                except Exception:
                    pass
            vessels.append(VesselPlan(vid, seq, vstart, sp_map if sp_map else None, rent_day, cstart, vtype))
        return vessels

    if isinstance(sch, dict) and "vessels" in sch:
        for v in sch["vessels"]:
            vid = str(v.get("id", v.get("vessel", "V?")))
            seq = [str(x) for x in v.get("sequence", v.get("missions", [])) or []]
            vessels.append(VesselPlan(vid, seq, 0.0, None, float(v.get("rent_day", 0.0) or 0.0), float(v.get("charter_start_time", 0.0) or 0.0)))
        return vessels

    if isinstance(sch, dict) and "plans" in sch:
        for v in sch["plans"]:
            vid = str(v.get("vessel", "V?"))
            seq = [str(x) for x in v.get("sequence", v.get("missions", [])) or []]
            vessels.append(VesselPlan(vid, seq, 0.0, None, float(v.get("rent_day", 0.0) or 0.0), float(v.get("charter_start_time", 0.0) or 0.0)))
        return vessels

    # fallback
    if isinstance(sch, dict):
        seq = [str(x) for x in sch.get("sequence", sch.get("missions", [])) or []]
    elif isinstance(sch, list):
        seq = [str(x) for x in sch]
    else:
        seq = []
    vessels.append(VesselPlan(
        "V1",
        seq,
        0.0,
        None,
        float((sch.get("vessel", {}) or {}).get("rent_day", 0.0) if isinstance(sch, dict) else 0.0),
        float((sch.get("vessel", {}) or {}).get("charter_start_time", 0.0) if isinstance(sch, dict) else 0.0),
        str((sch.get("vessel", {}) or {}).get("type", "")) if isinstance(sch, dict) else ("rent" if float((sch.get("vessel", {}) or {}).get("rent_day", 0.0) if isinstance(sch, dict) else 0.0) > 0 else "own")
    ))
    return vessels

# -------------------- queue-aware JIT --------------------
def choose_speed_with_queue(durs: List[float], now_t: float,
                            win_l: float, win_u: float,
                            res_or_none, mode: str = "jit") -> Tuple[int, bool]:
    order = speeds_slow_to_fast(durs)  # slow -> fast
    slowest = order[0]
    for k in order:
        arr_nom = now_t + durs[k]
        est = max(arr_nom, win_l)
        wait_pred = 0.0 if (res_or_none is None) else res_or_none.peek_wait_time(est)
        if est + wait_pred <= win_u + 1e-9:
            return k, (k != slowest)
    if mode == "panic":
        fastest = speeds_fast_to_slow(durs)[0]
        return fastest, (fastest != slowest)
    return slowest, False

# -------------------- event-driven simulation --------------------
def simulate_once(
    missions: Dict[str, Mission],
    plans: List[VesselPlan],
    port_caps: Dict[str, int],
    fsru_caps: int,
    rng: random.Random,
    recourse: str = "jit",
    ignore_fsru: bool = False,
    fsru_cap_override: int = -1,
    ignore_ports: bool = False,
    port_cap_override: int = -1,
    buf_fsru: float = 0.0,
    buf_port: float = 0.0,
    fsru_setup: Optional[Dict[str, object]] = None,
    # Added: gamma semantics (each vessel has gamma stage delays within the planning horizon)
    gamma_delays: int = 0,
) -> Tuple[bool, List[LegResult], float, bool, bool, bool, bool]:

    # FSRU resource
    if ignore_fsru:
        fsru = NoQueueServer(); fsru_for_peek = None
    else:
        cap = fsru_caps if fsru_caps else 1
        if fsru_cap_override and fsru_cap_override > 0: cap = int(fsru_cap_override)
        fsru = MultiServer(cap); fsru_for_peek = fsru

    # ports
    ports: Dict[str, object] = {}
    for k, v in port_caps.items():
        if ignore_ports:
            ports[k] = NoQueueServer()
        else:
            cap = int(v)
            if port_cap_override and port_cap_override > 0: cap = int(port_cap_override)
            ports[k] = MultiServer(cap)

    # vessel states
    # Logical redundancy: rent starts at charter_start_time (if provided) to avoid counting initial pre-load wait in rent
    vessel_time = {p.vessel: float(max(p.start_time or 0.0, getattr(p, "charter_start_time", 0.0) or 0.0)) for p in plans}
    vessel_idx  = {p.vessel: 0 for p in plans}
    vessel_seq  = {p.vessel: p.sequence[:] for p in plans}

    # -------------------- Gamma delay flags (each vessel has exactly gamma delayed stages within the horizon) --------------------
    # Rules:
    # - Candidate stages include: load_op, sail_to_unload, unload_op, sail_return (only if that stage's delta > 0)
    # - Sea leg delta uses the planned speed index (schedule.speed_index); if missing, fall back to the slowest speed's delta
    # - Each vessel independently samples min(gamma, number of candidates) stages to apply delay; remaining stages are not delayed (delta=0)
    gamma_k = max(0, int(gamma_delays or 0))
    delay_flags: set = set()  # key: (vessel_id, mission_id, stage_tag)
    if gamma_k > 0:
        for p in plans:
            cand: List[Tuple[str, str, str]] = []
            for mid in p.sequence:
                m = missions.get(mid)
                if not m:
                    continue
                # load_op candidate
                try:
                    if float(getattr(m, "dh1", 0.0) or 0.0) > 1e-9:
                        cand.append((p.vessel, mid, "load"))
                except Exception:
                    pass
                # sail_to_unload candidate (check delta feasibility against planned speed index)
                try:
                    planned_out_idx = None
                    sp_map = p.speed_idx_by_mid if isinstance(p.speed_idx_by_mid, dict) else None
                    if isinstance(sp_map, dict):
                        tup = sp_map.get(mid)
                        if isinstance(tup, tuple) and len(tup) >= 1:
                            if isinstance(tup[0], int) and tup[0] >= 0:
                                planned_out_idx = int(tup[0])
                    delta_out_cand = 0.0
                    if (planned_out_idx is not None) and (0 <= planned_out_idx < len(m.drt1)):
                        delta_out_cand = float(m.drt1[planned_out_idx])
                    elif m.drt1:
                        idx_fb = speeds_slow_to_fast(m.rt1)[0] if m.rt1 else 0
                        if 0 <= idx_fb < len(m.drt1):
                            delta_out_cand = float(m.drt1[idx_fb])
                    if delta_out_cand > 1e-9:
                        cand.append((p.vessel, mid, "out"))
                except Exception:
                    pass
                # unload_op candidate
                try:
                    if float(getattr(m, "dh2", 0.0) or 0.0) > 1e-9:
                        cand.append((p.vessel, mid, "unload"))
                except Exception:
                    pass
                # sail_return candidate
                try:
                    planned_ret_idx = None
                    sp_map = p.speed_idx_by_mid if isinstance(p.speed_idx_by_mid, dict) else None
                    if isinstance(sp_map, dict):
                        tup = sp_map.get(mid)
                        if isinstance(tup, tuple) and len(tup) >= 2:
                            if isinstance(tup[1], int) and tup[1] >= 0:
                                planned_ret_idx = int(tup[1])
                    delta_ret_cand = 0.0
                    if (planned_ret_idx is not None) and (0 <= planned_ret_idx < len(m.drt2)):
                        delta_ret_cand = float(m.drt2[planned_ret_idx])
                    elif m.drt2:
                        idx_fb = speeds_slow_to_fast(m.rt2)[0] if m.rt2 else 0
                        if 0 <= idx_fb < len(m.drt2):
                            delta_ret_cand = float(m.drt2[idx_fb])
                    if delta_ret_cand > 1e-9:
                        cand.append((p.vessel, mid, "ret"))
                except Exception:
                    pass
            if cand:
                k = min(gamma_k, len(cand))
                try:
                    picks = rng.sample(cand, k) if k > 0 else []
                except Exception:
                    # If random sampling fails, fall back to the first k
                    picks = cand[:k]
                for key in picks:
                    delay_flags.add(key)

    # If FSRU bucket logic is enabled, initialize per-bucket send aggregation (aligned with unified: bucket length=1)
    send_by_bucket: List[float] = []
    H_fsru = 0
    bucket_hours = 1.0
    rate_max = 0.0; inv0 = 0.0; invmax = float("inf"); inflow: List[float] = []
    fsru_enabled = False
    if (not ignore_fsru) and isinstance(fsru_setup, dict):
        try:
            H_fsru = int(fsru_setup.get("horizon_length", 0) or 0)
            bucket_hours = float(fsru_setup.get("bucket_hours", 1.0) or 1.0)
            rate_max = float(fsru_setup.get("Rmax", 0.0) or 0.0)
            inv0 = float(fsru_setup.get("I0", 0.0) or 0.0)
            invmax = float(fsru_setup.get("Imax", float("inf")))
            inflow = list(fsru_setup.get("S", []) or [])
            send_by_bucket = [0.0] * (H_fsru if H_fsru > 0 else 0)
            fsru_enabled = bool(fsru_setup.get("enable", 0)) and (H_fsru > 0)
        except Exception:
            send_by_bucket = []
            fsru_enabled = False

    # global events: (earliest_time, serial, vessel_id, 'load'|'unload', mission_id)
    events: List[Tuple[float, int, str, str, str]] = []
    serial = 0
    for p in plans:
        if not p.sequence: continue
        mid = p.sequence[0]; m = missions[mid]
        # Align first event start with charter_start_time when provided; consistent with solver behavior
        book_from = max(max(p.start_time, getattr(p, "charter_start_time", None) or m.load_tw[0]), m.load_tw[0])
        heapq.heappush(events, (book_from, serial, p.vessel, "load", mid)); serial += 1

    legs: Dict[Tuple[str, str], LegResult] = {}
    feasible_all = True
    # Track per-draw makespan: latest unload finish time among all vessels
    final_completion_time: float = 0.0

    while events:
        time, _, vid, etype, mid = heapq.heappop(events)
        i = vessel_idx[vid]; seq = vessel_seq[vid]
        if i >= len(seq) or seq[i] != mid: continue
        m = missions[mid]; t = vessel_time[vid]

        if etype == "load":
            L_l, L_u = m.load_tw
            # If this stage is not flagged delayed, set delta=0
            dh1_eff = float(m.dh1 or 0.0) if ((vid, mid, "load") in delay_flags) else 0.0
            d_h1 = sample_one_sided(m.h1, dh1_eff, rng) + float(buf_fsru)
            req = max(t, L_l)
            s, f = fsru.book(req, d_h1)
            tardyL = max(0.0, s - L_u); wait_fsru = max(0.0, s - req)

            # Mark whether this is the vessel's first mission
            is_first = (i == 0)
            legs[(vid, mid)] = LegResult(mid=mid, vid=vid, feasible=(tardyL <= 1e-9),
                                         wait_fsru=wait_fsru, tardy_load=tardyL,
                                         load_op_dur=d_h1, is_first=is_first)
            if tardyL > 0: feasible_all = False

            # outbound
            t = f; vessel_time[vid] = t

            # ---------- Aggregate FSRU send volume by bucket (unified: bucket length=1; u_{pb} = qty/ht1 * overlap) ----------
            if fsru_enabled and send_by_bucket and (m.qty > 0.0) and (d_h1 > 1e-9):
                rate_units = float(m.qty) / float(d_h1)  # Per-step loading quantity (consistent with constant rate in unified)
                b0 = max(0, int(math.floor(s)))
                b1 = min(H_fsru - 1, int(math.floor(f - 1e-9))) if H_fsru > 0 else -1
                for b in range(b0, (b1 + 1) if b1 >= b0 else b0):
                    if 0 <= b < len(send_by_bucket):
                        ov = _overlap_amount(s, d_h1, b, bucket_hours)
                        if ov > 0:
                            send_by_bucket[b] += rate_units * ov
            U_l, U_u = m.unload_tw; port_res = ports[m.port]
            if recourse == "none":
                k_out = speeds_slow_to_fast(m.rt1)[0]; sped_out = False
            elif recourse == "plan":
                # Strictly follow the schedule-specified planned speed
                planned_out_idx = None
                sp_map = plans[[p.vessel for p in plans].index(vid)].speed_idx_by_mid if isinstance(plans, list) else None
                if isinstance(sp_map, dict):
                    tup = sp_map.get(mid)
                    if isinstance(tup, tuple) and len(tup) >= 1:
                        planned_out_idx = tup[0] if isinstance(tup[0], int) and tup[0] >= 0 else None
                if (planned_out_idx is not None) and (0 <= planned_out_idx < len(m.rt1)):
                    k_out = int(planned_out_idx)
                else:
                    # If plan is missing or out-of-range, conservatively fall back to the slowest speed
                    k_out = speeds_slow_to_fast(m.rt1)[0]
                sped_out = False
            else:
                k_out, sped_out = choose_speed_with_queue(m.rt1, t, U_l, U_u, port_res, recourse)
            legs[(vid, mid)].sped_up_out = sped_out

            # Use the planned speed's random range (if available), rather than the chosen speed's random range
            planned_out_idx = None
            sp_map = plans[[p.vessel for p in plans].index(vid)].speed_idx_by_mid if isinstance(plans, list) else None
            if isinstance(sp_map, dict):
                tup = sp_map.get(mid)
                if isinstance(tup, tuple) and len(tup) >= 1:
                    planned_out_idx = tup[0] if isinstance(tup[0], int) and tup[0] >= 0 else None
            delta_out = 0.0
            try:
                if planned_out_idx is not None and 0 <= planned_out_idx < len(m.drt1):
                    delta_out = float(m.drt1[planned_out_idx])
                elif m.drt1:
                    # Conservative fallback: if planned index unavailable, use chosen speed index or 0
                    idx_fallback = k_out if (0 <= k_out < len(m.drt1)) else 0
                    delta_out = float(m.drt1[idx_fallback])
            except Exception:
                delta_out = 0.0
            # If this sea leg stage is not flagged delayed, set delta=0
            if (vid, mid, "out") not in delay_flags:
                delta_out = 0.0
            d_rt1 = sample_one_sided(m.rt1[k_out], delta_out, rng)
            arrive_port = t + d_rt1
            # Record sea leg 1
            legs[(vid, mid)].sail_out_dur = d_rt1
            legs[(vid, mid)].speed_out_idx = int(k_out)
            heapq.heappush(events, (max(arrive_port, U_l), serial, vid, "unload", mid)); serial += 1

        elif etype == "unload":
            U_l, U_u = m.unload_tw
            dh2_eff = float(m.dh2 or 0.0) if ((vid, mid, "unload") in delay_flags) else 0.0
            d_h2 = sample_one_sided(m.h2, dh2_eff, rng) + float(buf_port)
            s, f = ports[m.port].book(time, d_h2)
            tardyU = max(0.0, s - U_u); wait_port = max(0.0, s - time)
            # Update makespan at each unload finish
            if f > final_completion_time:
                final_completion_time = float(f)

            leg = legs.get((vid, mid), LegResult(mid=mid, vid=vid))
            leg.wait_port = wait_port; leg.tardy_unload = tardyU
            leg.unload_op_dur = d_h2
            leg.feasible = leg.feasible and (tardyU <= 1e-9)
            legs[(vid, mid)] = leg
            if tardyU > 0: feasible_all = False

            # return & next load
            t = f; vessel_time[vid] = t
            i += 1; vessel_idx[vid] = i
            # Return leg: always execute return sailing even for the last mission (fix missing return leg)
            # When a next mission exists, JIT/PANIC still considers next mission load time window and queues; otherwise follow plan or slowest.
            # Choose return speed index k_ret
            next_mid = None; mnext = None
            has_next = (i < len(seq))
            if has_next:
                next_mid = seq[i]; mnext = missions[next_mid]
            if recourse == "none":
                k_ret = speeds_slow_to_fast(m.rt2)[0]; sped_ret = False
            elif recourse == "plan":
                # Strictly follow the schedule-specified planned return speed
                planned_ret_idx = None
                sp_map = plans[[p.vessel for p in plans].index(vid)].speed_idx_by_mid if isinstance(plans, list) else None
                if isinstance(sp_map, dict):
                    tup = sp_map.get(mid)
                    if isinstance(tup, tuple) and len(tup) >= 2:
                        planned_ret_idx = tup[1] if isinstance(tup[1], int) and tup[1] >= 0 else None
                if (planned_ret_idx is not None) and (0 <= planned_ret_idx < len(m.rt2)):
                    k_ret = int(planned_ret_idx)
                else:
                    k_ret = speeds_slow_to_fast(m.rt2)[0]
                sped_ret = False
            else:
                if has_next and mnext is not None:
                    k_ret, sped_ret = choose_speed_with_queue(m.rt2, t, mnext.load_tw[0], mnext.load_tw[1], fsru_for_peek, recourse)
                else:
                    # When no next mission exists, JIT/PANIC does not consider queues; conservatively choose the slowest return speed
                    k_ret = speeds_slow_to_fast(m.rt2)[0]
                    sped_ret = False
            legs[(vid, mid)].sped_up_ret = sped_ret

            # Use the planned return speed's random range (if available)
            planned_ret_idx = None
            sp_map = plans[[p.vessel for p in plans].index(vid)].speed_idx_by_mid if isinstance(plans, list) else None
            if isinstance(sp_map, dict):
                tup = sp_map.get(mid)
                if isinstance(tup, tuple) and len(tup) >= 2:
                    planned_ret_idx = tup[1] if isinstance(tup[1], int) and tup[1] >= 0 else None
            delta_ret = 0.0
            try:
                if planned_ret_idx is not None and 0 <= planned_ret_idx < len(m.drt2):
                    delta_ret = float(m.drt2[planned_ret_idx])
                elif m.drt2:
                    idx_fallback = k_ret if (0 <= k_ret < len(m.drt2)) else 0
                    delta_ret = float(m.drt2[idx_fallback])
            except Exception:
                delta_ret = 0.0
            # If the return stage is not flagged delayed, set delta=0
            if (vid, mid, "ret") not in delay_flags:
                delta_ret = 0.0
            d_rt2 = sample_one_sided(m.rt2[k_ret], delta_ret, rng)
            t = t + d_rt2; vessel_time[vid] = t
            # Record sea leg 2
            legs[(vid, mid)].sail_ret_dur = d_rt2
            legs[(vid, mid)].speed_ret_idx = int(k_ret)
            # If a next mission exists, push the next load event
            if has_next and mnext is not None:
                heapq.heappush(events, (max(t, mnext.load_tw[0]), serial, vid, "load", next_mid)); serial += 1

    # -------------------- FSRU constraint checks (aligned with unified) --------------------
    fsru_rate_ok = True
    fsru_inv_ok = True
    fsru_overflow_ok = True
    if fsru_enabled and send_by_bucket and (H_fsru > 0):
        # (FSRU‑rate) Per-bucket rate upper limit
        for b in range(H_fsru):
            if send_by_bucket[b] > rate_max * bucket_hours + 1e-9:
                fsru_rate_ok = False
                feasible_all = False
                break
        # (FSRU‑prefix) Upper bound: ∑u_{τ≤b} ≤ I0 + ∑S_{τ≤b}
        cum_send = 0.0; cum_in = 0.0
        for b in range(H_fsru):
            cum_send += send_by_bucket[b]
            cum_in += inflow[b] if b < len(inflow) else 0.0
            if cum_send > (inv0 + cum_in) + 1e-9:
                fsru_inv_ok = False
                feasible_all = False
                break
        # Optional capacity overflow protection: I0 + ∑S − ∑u ≤ Imax → ∑u ≥ ∑S − Imax
        # Check only when Imax is finite; skip otherwise
        if invmax != float("inf"):
            cum_send = 0.0; cum_in = 0.0
            for b in range(H_fsru):
                cum_send += send_by_bucket[b]
                cum_in += inflow[b] if b < len(inflow) else 0.0
                lb = cum_in - invmax
                if lb > 0 and (cum_send + 1e-9) < lb:
                    fsru_overflow_ok = False
                    feasible_all = False
                    break
    # -------------------- Horizon check: whether final completion time is within params.horizon_length --------------------
    horizon_ok = True
    if H_fsru and (H_fsru > 0):
        horizon_ok = (final_completion_time <= (H_fsru + 1e-9))

    return feasible_all, list(legs.values()), float(final_completion_time), bool(fsru_rate_ok), bool(fsru_inv_ok), bool(fsru_overflow_ok), bool(horizon_ok)

# -------------------- MC driver --------------------
def run_mc(instance_path, schedule_path, draws=200, seed=2025, recourse="jit",
           report=None,
           ignore_fsru=False, fsru_cap_override=-1,
           ignore_ports=False, port_cap_override=-1,
           tardy_tol: float = 0.0, buf_fsru: float = 0.0, buf_port: float = 0.0,
            report_mission: Optional[str] = None,
           out: Optional[str] = None,
           debug_plan: bool = False):
    missions, port_caps, fsru_caps, rates, prices, pw, vessel_rates = load_instance(instance_path)
    plans = load_schedule(schedule_path)
    rng_master = random.Random(seed)

    # Read schedule.meta (gamma, carbon) to apply "gamma delays per vessel" and carbon pricing in simulation
    gamma_from_schedule: int = 0
    carbon_from_schedule: float = 0.0
    # Read schedule to extract gamma/carbon and planned metrics/summary (for comparison)
    sch: Dict[str, object] = {}
    try:
        with open(schedule_path, "r", encoding="utf-8") as f:
            sch = json.load(f)
        if isinstance(sch, dict):
            meta = sch.get("meta", {}) or {}
            gv = meta.get("gamma", 0)
            # Convert to integer (negative values treated as 0)
            try:
                gamma_from_schedule = max(0, int(float(gv or 0)))
            except Exception:
                gamma_from_schedule = 0
            # Parse carbon price flag (carbon in schedule; 0 means no carbon pricing)
            try:
                carbon_from_schedule = float(meta.get("carbon", 0.0) or 0.0)
            except Exception:
                carbon_from_schedule = 0.0
    except Exception:
        gamma_from_schedule = 0
        carbon_from_schedule = 0.0

    # Extract planned speed indices and expected cost/emissions from schedule (for debugging comparison only)
    planned_speed_idx_by_vidmid: Dict[Tuple[str, str], Tuple[Optional[int], Optional[int]]] = {}
    schedule_ops_cost_total: float = 0.0
    schedule_emission_total: float = 0.0
    schedule_rent_stage_total: float = 0.0
    schedule_total_cost_summary: float = 0.0
    try:
        if isinstance(sch, dict) and isinstance(sch.get("schedules"), list):
            for item in sch["schedules"]:
                vinfo = item.get("vessel", {}) or {}
                vid = str(vinfo.get("name", vinfo.get("id", "")))
                for mm in item.get("missions", []) or []:
                    mid_key = str(mm.get("mission_id", mm.get("id", "")))
                    out_si = None; ret_si = None
                    for st in mm.get("stages", []) or []:
                        t = st.get("type")
                        if t == "sail_to_unload":
                            si = st.get("speed_index")
                            if isinstance(si, (int, float)):
                                out_si = int(si)
                            schedule_ops_cost_total += float(st.get("sailing_cost", 0.0) or 0.0)
                            schedule_emission_total += float(st.get("sailing_emission", 0.0) or 0.0)
                        elif t == "sail_return":
                            si = st.get("speed_index")
                            if isinstance(si, (int, float)):
                                ret_si = int(si)
                            schedule_ops_cost_total += float(st.get("sailing_cost", 0.0) or 0.0)
                            schedule_emission_total += float(st.get("sailing_emission", 0.0) or 0.0)
                        # Rent is aggregated across all stages via stage_cost_rent, for comparison with simulation rent
                        rent_stage = st.get("stage_cost_rent", 0.0)
                        schedule_rent_stage_total += float(rent_stage or 0.0)
                    if vid and mid_key:
                        planned_speed_idx_by_vidmid[(vid, mid_key)] = (out_si, ret_si)
                # Vessel-level total cost (sum of schedule.summary.total_cost)
                try:
                    summary_v = item.get("summary", {}) or {}
                    schedule_total_cost_summary += float(summary_v.get("total_cost", 0.0) or 0.0)
                except Exception:
                    pass
    except Exception:
        # If schedule parsing fails, keep defaults as 0
        pass

    speed_cost = list(rates.get("speed_cost", []) or [])
    speed_carbon = list(rates.get("speed_carbon", []) or [])
    carbon_price = float(prices.get("carbon_price", 0.0) or 0.0)
    carbon_piecewise = int(1 if (prices.get("carbon_piecewise", 0.0) not in [None, 0, 0.0]) else 0)
    carbon_tiers = list(pw.get("tiers", []) or [])
    carbon_caps = list(pw.get("caps", []) or [])

    # Build per-vessel rate mapping; prefer instance-level vessel rates, otherwise fall back to global params
    speed_cost_by_vid: Dict[str, List[float]] = {}
    speed_carbon_by_vid: Dict[str, List[float]] = {}
    for p in plans:
        vid = str(p.vessel)
        vr = vessel_rates.get(vid) or {}
        if not vr and isinstance(p.vessel, str):
            # Avoid id/name key mismatch causing misses; try case-insensitive matching
            for k in vessel_rates.keys():
                if str(k).lower() == vid.lower():
                    vr = vessel_rates.get(k) or {}
                    break
        speed_cost_by_vid[vid] = list(vr.get("speed_cost", []) or [])
        speed_carbon_by_vid[vid] = list(vr.get("speed_carbon", []) or [])

    # Executed vs unexecuted missions in schedule (unexecuted charged emergency one-off cost)
    scheduled_missions: set = set()
    for p in plans:
        for mid in p.sequence:
            scheduled_missions.add(str(mid))
    emergency_cost_total = 0.0
    for mid, m in missions.items():
        if str(mid) not in scheduled_missions:
            emergency_cost_total += float(getattr(m, "em_price", 0.0) or 0.0)

    def piecewise_carbon_cost(E: float) -> float:
        try:
            if carbon_piecewise and carbon_tiers:
                remain = float(E or 0.0)
                total = 0.0
                for s, tau_s in enumerate(carbon_tiers):
                    cap_s = carbon_caps[s] if s < len(carbon_caps) else float("inf")
                    take = min(remain, cap_s)
                    total += float(tau_s) * float(take)
                    remain -= take
                    if remain <= 1e-9:
                        break
                if remain > 1e-9 and len(carbon_caps) > 0 and (carbon_caps[-1] == float("inf")):
                    total += float(carbon_tiers[-1]) * float(remain)
                return total
            else:
                return carbon_price * float(E or 0.0)
        except Exception:
            return carbon_price * float(E or 0.0)

    # per-mission aggregators
    ms_n: Dict[str, int] = {mid: 0 for mid in missions.keys()}
    ms_ok: Dict[str, int] = {mid: 0 for mid in missions.keys()}
    ms_tardy_sum: Dict[str, float] = {mid: 0.0 for mid in missions.keys()}

    # Constraint and horizon probability counters
    fsru_rate_ok_count = 0
    fsru_inv_ok_count = 0
    horizon_ok_count = 0

    rows = []
    for r in range(draws):
        rng = random.Random(rng_master.randint(0, 10**9))
        # Read and build unified FSRU parameters (only when not ignoring FSRU)
        fsru_setup = None
        if not ignore_fsru:
            try:
                with open(instance_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                fsru_setup = get_fsru_setup_unified(cfg)
            except Exception:
                fsru_setup = None
        feasible_engine, legs, final_completion_time, ok_rate, ok_inv, ok_overflow, ok_horizon = simulate_once(
            missions, plans, port_caps, fsru_caps, rng, recourse,
            ignore_fsru=ignore_fsru, fsru_cap_override=fsru_cap_override,
            ignore_ports=ignore_ports, port_cap_override=port_cap_override,
            buf_fsru=buf_fsru, buf_port=buf_port,
            fsru_setup=fsru_setup,
            gamma_delays=gamma_from_schedule
        )

        # Debug output: in plan mode with gamma=0, print detailed comparison for the first sample
        if debug_plan and (recourse == "plan") and (int(gamma_from_schedule) == 0) and (r == 0):
            print("[Debug] Recourse=plan, gamma=0 → Expect no randomness; durations should be nominal")
            print(f"[Debug] Schedule summary (expected): ops_cost={schedule_ops_cost_total}, emission={schedule_emission_total}, rent_stage_sum={schedule_rent_stage_total}, total_cost_summary={schedule_total_cost_summary}")
            # Leg-by-leg comparison: planned vs simulated speed indices; nominal vs simulated durations; wait times
            for l in legs:
                tup = planned_speed_idx_by_vidmid.get((str(l.vid), str(l.mid)), (None, None))
                p_out, p_ret = tup
                nom_h1 = missions[str(l.mid)].h1 if str(l.mid) in missions else None
                nom_h2 = missions[str(l.mid)].h2 if str(l.mid) in missions else None
                # Sea leg nominal duration by planned index (fallback to simulation-chosen index if missing)
                nom_rt1 = None; nom_rt2 = None
                m = missions.get(str(l.mid))
                if m:
                    idx_out = p_out if (p_out is not None and 0 <= int(p_out) < len(m.rt1)) else (l.speed_out_idx if l.speed_out_idx is not None else None)
                    idx_ret = p_ret if (p_ret is not None and 0 <= int(p_ret) < len(m.rt2)) else (l.speed_ret_idx if l.speed_ret_idx is not None else None)
                    try:
                        nom_rt1 = m.rt1[int(idx_out)] if idx_out is not None else None
                    except Exception:
                        nom_rt1 = None
                    try:
                        nom_rt2 = m.rt2[int(idx_ret)] if idx_ret is not None else None
                    except Exception:
                        nom_rt2 = None
                print(
                    f"[Leg] vid={l.vid} mid={l.mid} | plan(out,ret)=({p_out},{p_ret}) vs sim({l.speed_out_idx},{l.speed_ret_idx}); "
                    f"dur(load,rt1,unload,rt2) plan≈({nom_h1},{nom_rt1},{nom_h2},{nom_rt2}) vs sim=({l.load_op_dur},{l.sail_out_dur},{l.unload_op_dur},{l.sail_ret_dur}); "
                    f"wait(fsru,port)=({l.wait_fsru},{l.wait_port})"
                )

        # Strict/tolerant feasibility: only based on mission time windows, ignoring final completion time
        strict_ok = True
        # tolerant feasibility (all legs within Δ)
        on_time_flags = []
        late_tardy = []
        for l in legs:
            # Strict time windows (Δ=0)
            strict_leg_ok = (l.tardy_load <= 1e-9) and (l.tardy_unload <= 1e-9)
            strict_ok = strict_ok and strict_leg_ok
            ok = (l.tardy_load <= tardy_tol + 1e-9) and (l.tardy_unload <= tardy_tol + 1e-9)
            on_time_flags.append(1 if ok else 0)
            if not ok:
                late_tardy.append(l.tardy_load + l.tardy_unload)

            # mission aggregators
            ms_n[l.mid] += 1
            ms_ok[l.mid] += int(ok)
            ms_tardy_sum[l.mid] += (l.tardy_load + l.tardy_unload)

        leg_count = len(legs)
        on_time_leg_rate = (sum(on_time_flags) / leg_count) if leg_count > 0 else 0.0
        feasible_strict = int(strict_ok)
        feasible_tol = int(on_time_leg_rate == 1.0)  # all legs ≤ Δ

        # Aggregate FSRU and horizon probabilities
        if ok_rate:
            fsru_rate_ok_count += 1
        if ok_inv:
            fsru_inv_ok_count += 1
        if ok_horizon:
            horizon_ok_count += 1

        # Compute cost and emissions for this simulation
        # Aggregate rent per vessel (by stage durations)
        rent_cost_total = 0.0
        ops_cost_total = 0.0
        emission_total = 0.0
        # For rent calculation, get each leg's vessel rent rate and type
        rent_rate_by_vid = {p.vessel: float(getattr(p, "rent_day", 0.0) or 0.0) for p in plans}
        vtype_by_vid = {p.vessel: (getattr(p, "vtype", "own") or ("rent" if (getattr(p, "rent_day", 0.0) or 0.0) > 0 else "own")) for p in plans}
        for l in legs:
            rent_rate = rent_rate_by_vid.get(l.vid, 0.0)
            # First mission on rented vessel: pre-load FSRU wait not charged to rent
            wait_fsru_charge = float(l.wait_fsru or 0.0)
            if str(vtype_by_vid.get(l.vid, "own")) == "rent" and bool(getattr(l, "is_first", False)):
                wait_fsru_charge = 0.0
            rent_cost_total += rent_rate * float(
                wait_fsru_charge + (l.load_op_dur or 0.0) +
                (l.wait_port or 0.0) + (l.unload_op_dur or 0.0) +
                (l.sail_out_dur or 0.0) + (l.sail_ret_dur or 0.0)
            )
            # Sea leg operating cost and emissions: prefer per-vessel rates; otherwise fall back to global params
            sp_cost_arr = speed_cost_by_vid.get(str(l.vid), []) or speed_cost
            sp_carbon_arr = speed_carbon_by_vid.get(str(l.vid), []) or speed_carbon
            if l.speed_out_idx is not None and 0 <= int(l.speed_out_idx) < len(sp_cost_arr):
                ops_cost_total += float(sp_cost_arr[int(l.speed_out_idx)]) * float(l.sail_out_dur or 0.0)
            if l.speed_ret_idx is not None and 0 <= int(l.speed_ret_idx) < len(sp_cost_arr):
                ops_cost_total += float(sp_cost_arr[int(l.speed_ret_idx)]) * float(l.sail_ret_dur or 0.0)
            if l.speed_out_idx is not None and 0 <= int(l.speed_out_idx) < len(sp_carbon_arr):
                emission_total += float(sp_carbon_arr[int(l.speed_out_idx)]) * float(l.sail_out_dur or 0.0)
            if l.speed_ret_idx is not None and 0 <= int(l.speed_ret_idx) < len(sp_carbon_arr):
                emission_total += float(sp_carbon_arr[int(l.speed_ret_idx)]) * float(l.sail_ret_dur or 0.0)

        carbon_cost_total = piecewise_carbon_cost(emission_total)
        # In plan mode, if the schedule declares carbon=0 (and instance carbon price is also 0), strictly align with the schedule: no carbon cost
        try:
            if (str(recourse) == "plan") and (float(carbon_from_schedule or 0.0) <= 1e-9) and (float(carbon_price or 0.0) <= 1e-9):
                carbon_cost_total = 0.0
        except Exception:
            pass
        total_cost = rent_cost_total + ops_cost_total + carbon_cost_total + emergency_cost_total

        rows.append({
            "draw": r,
            "feasible_strict": int(feasible_strict),
            "feasible_tol": feasible_tol,
            "on_time_leg_rate": on_time_leg_rate,
            "late_leg_count": leg_count - sum(on_time_flags),
            "avg_tardy_per_late_leg": (sum(late_tardy)/len(late_tardy)) if late_tardy else 0.0,
            "tardy_load_sum": sum(l.tardy_load for l in legs),
            "tardy_unload_sum": sum(l.tardy_unload for l in legs),
            "wait_fsru_sum": sum(l.wait_fsru for l in legs),
            "wait_port_sum": sum(l.wait_port for l in legs),
            "sped_out_cnt": sum(1 for l in legs if l.sped_up_out),
            "sped_ret_cnt": sum(1 for l in legs if l.sped_up_ret),
            "legs": leg_count,
            # Added: final completion time (makespan) of this simulation
            "final_completion_time": float(final_completion_time),
            # Cost/Emission
            "total_rent_cost": float(rent_cost_total),
            "total_ops_cost": float(ops_cost_total),
            "total_emission": float(emission_total),
            "total_carbon_cost": float(carbon_cost_total),
            "emergency_cost_total": float(emergency_cost_total),
            "total_cost": float(total_cost),
        })

    df = pd.DataFrame(rows)
    # Statistics: mean and 95% confidence interval (normal approx, z=1.96)
    n = max(1, int(df.shape[0]))
    def _ci95(mean: float, var: float, n: int) -> Tuple[float, float]:
        try:
            import math
            se = math.sqrt(max(var, 0.0)) / math.sqrt(max(n, 1))
            d = 1.96 * se
            return float(mean - d), float(mean + d)
        except Exception:
            return float(mean), float(mean)

    # Cost and emission statistics
    cost_mean = float(df["total_cost"].mean())
    cost_var = float(df["total_cost"].var(ddof=1)) if n > 1 else 0.0
    cost_lo, cost_hi = _ci95(cost_mean, cost_var, n)

    emis_mean = float(df["total_emission"].mean())
    emis_var = float(df["total_emission"].var(ddof=1)) if n > 1 else 0.0
    emis_lo, emis_hi = _ci95(emis_mean, emis_var, n)
    # Makespan statistics
    mk_mean = float(df["final_completion_time"].mean()) if "final_completion_time" in df.columns else 0.0
    mk_var = float(df["final_completion_time"].var(ddof=1)) if (n > 1 and "final_completion_time" in df.columns) else 0.0
    mk_lo, mk_hi = _ci95(mk_mean, mk_var, n) if "final_completion_time" in df.columns else (mk_mean, mk_mean)
    summary = {
        "draws": draws,
        "tardy_tol": float(tardy_tol),
        "feasible_rate_strict": float(df["feasible_strict"].mean()),
        "prob_feasible_strict": float(df["feasible_strict"].mean()),
        "feasible_rate_tol": float(df["feasible_tol"].mean()),
        "avg_on_time_leg_rate": float(df["on_time_leg_rate"].mean()),
        "on_time_leg_rate_p50": float(df["on_time_leg_rate"].quantile(0.50)),
        "on_time_leg_rate_p90": float(df["on_time_leg_rate"].quantile(0.90)),
        "late_leg_count_p50": float(df["late_leg_count"].quantile(0.50)),
        "late_leg_count_p90": float(df["late_leg_count"].quantile(0.90)),
        "late_leg_count_p95": float(df["late_leg_count"].quantile(0.95)),
        "avg_tardy_per_late_leg": float(df["avg_tardy_per_late_leg"].mean()),
        "p95_tardy_unload_sum": float(df["tardy_unload_sum"].quantile(0.95)),
        "avg_wait_fsru": float(df["wait_fsru_sum"].mean()),
        "avg_wait_port": float(df["wait_port_sum"].mean()),
        "avg_speedup_out": float(df["sped_out_cnt"].mean()),
        "avg_speedup_ret": float(df["sped_ret_cnt"].mean()),
        "avg_legs": float(df["legs"].mean()),
        "buf_fsru": float(buf_fsru),
        "buf_port": float(buf_port),
        # Cost/Emission summary
        "avg_total_rent_cost": float(df["total_rent_cost"].mean()),
        "avg_total_ops_cost": float(df["total_ops_cost"].mean()),
        "avg_total_emission": float(df["total_emission"].mean()),
        "avg_total_carbon_cost": float(df["total_carbon_cost"].mean()),
        "emergency_cost_total": float(df["emergency_cost_total"].mean()),
        "avg_total_cost": float(df["total_cost"].mean()),
        # Added: mean/variance/95% CI for total cost and total emission
        "total_cost_mc": {
            "mean": cost_mean,
            "var": cost_var,
            "ci95_low": cost_lo,
            "ci95_high": cost_hi,
        },
        "total_emission_mc": {
            "mean": emis_mean,
            "var": emis_var,
            "ci95_low": emis_lo,
            "ci95_high": emis_hi,
        },
        # Added: mean/variance/95% CI for final completion time (makespan)
        "final_completion_time_mc": {
            "mean": mk_mean,
            "var": mk_var,
            "ci95_low": mk_lo,
            "ci95_high": mk_hi,
        },
        # Added: FSRU rate/inventory and horizon probabilities
        "prob_fsru_rate": fsru_rate_ok_count / max(1, draws),
        "prob_fsru_inv": fsru_inv_ok_count / max(1, draws),
        "prob_horizon": horizon_ok_count / max(1, draws),
    }
    # Friendly display: format rate fields as percentage with two decimals (JSON values unchanged)
    def _fmt_pct(x):
        try:
            return f"{float(x) * 100:.2f}%"
        except Exception:
            return x
    rate_keys = [
        "feasible_rate_strict",
        "feasible_rate_tol",
        "avg_on_time_leg_rate",
        "on_time_leg_rate_p50",
        "on_time_leg_rate_p90",
    ]
    summary_print = dict(summary)
    for rk in rate_keys:
        if rk in summary_print:
            summary_print[rk] = _fmt_pct(summary_print[rk])
    print("MC summary:", summary_print)

    # Write summary JSON (for batch processing without relying on stdout)
    if out:
        try:
            payload = {
                "config": {
                    "draws": draws,
                    "seed": seed,
                    "recourse": recourse,
                    "tardy_tol": float(tardy_tol),
                    "ignore_fsru": bool(ignore_fsru),
                    "fsru_cap_override": int(fsru_cap_override),
                    "ignore_ports": bool(ignore_ports),
                    "port_cap_override": int(port_cap_override),
                    "buf_fsru": float(buf_fsru),
                    "buf_port": float(buf_port),
                    "schedule_path": str(schedule_path),
                    "instance_path": str(instance_path),
                    "report_path": str(report) if report else None,
                    "report_mission_path": str(report_mission) if report_mission else None,
                    # Record gamma source and semantics
                    "gamma_from_schedule": int(gamma_from_schedule),
                    "gamma_semantics": "per_vessel_stage_delays",
                },
                "summary": summary,
            }
            with open(out, "w", encoding="utf-8") as jf:
                json.dump(payload, jf, ensure_ascii=False, indent=2)
            print(f"[OK] Summary JSON -> {out}")
        except Exception as e:
            print(f"[Warn] Failed to write summary JSON: {e}")

    if report:
        df.to_csv(report, index=False)

    if report_mission:
        ms_rows = []
        for mid in missions.keys():
            n = ms_n[mid] if ms_n[mid] > 0 else 1
            ms_rows.append({
                "mission_id": mid,
                "on_time_rate_tol": ms_ok[mid] / n,
                "avg_tardy": ms_tardy_sum[mid] / n
            })
        pd.DataFrame(ms_rows).to_csv(report_mission, index=False)

    return df, summary

# -------------------- CLI --------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", required=True)
    ap.add_argument("--schedule", required=True)
    ap.add_argument("--draws", type=int, default=200)
    ap.add_argument("--seed", type=int, default=2025)
    ap.add_argument("--recourse", choices=["none","jit","panic","plan"], default="jit",
                    help="none=fixed slowest; jit=slowest feasible (consider queue); panic=if infeasible choose fastest")
    ap.add_argument("--report", default=None)
    ap.add_argument("--out", default=None, help="Write this MC summary to a JSON file")

    ap.add_argument("--ignore-fsru", action="store_true", help="Disable FSRU queueing (infinite berths)")
    ap.add_argument("--fsru-cap-override", type=int, default=-1,
                    help="Override FSRU berths (>0 effective; ignored when --ignore-fsru is set)")
    ap.add_argument("--ignore-ports", action="store_true", help="Disable port queueing (infinite berths)")
    ap.add_argument("--port-cap-override", type=int, default=-1,
                    help="Override all port berths (>0 effective; ignored when --ignore-ports is set)")

    ap.add_argument("--tardy-tol", type=float, default=0.0,
                    help="Tardy tolerance Δ (per load/unload leg); used for leg-level tolerance feasibility stats")
    ap.add_argument("--buf-fsru", type=float, default=0.0,
                    help="FSRU loading occupancy expansion beta0 (safety margin)")
    ap.add_argument("--buf-port", type=float, default=0.0,
                    help="Port unloading occupancy expansion betal (safety margin)")

    ap.add_argument("--report-mission", default=None,
                    help="Write tolerant on-time rate and average tardiness per mission to CSV")
    ap.add_argument("--debug-plan", action="store_true",
                    help="In recourse=plan with gamma=0, print detailed comparison logs")

    args = ap.parse_args()
    run_mc(args.instance, args.schedule, args.draws, args.seed, args.recourse,
           args.report,
           ignore_fsru=args.ignore_fsru, fsru_cap_override=args.fsru_cap_override,
           ignore_ports=args.ignore_ports, port_cap_override=args.port_cap_override,
           tardy_tol=args.tardy_tol, buf_fsru=args.buf_fsru, buf_port=args.buf_port,
           report_mission=args.report_mission,
           out=args.out,
           debug_plan=args.debug_plan)

if __name__ == "__main__":
    main()
