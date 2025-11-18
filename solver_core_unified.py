# -*- coding: utf-8 -*-
# NOTE (added by assistant): This copy is the reviewed version.
# It already supports per-vessel piecewise carbon pricing via Param.carbon_piecewise,
# Param.carbon_tiers, and Param.carbon_caps; calculation is performed in Plan.cal_total_time_n_cost.
# Other features remain unchanged from your original file.
"""
Unified solver core (auto-generated, enhanced with run_solver CLI)

Requires: IBM ILOG CPLEX (python package `cplex`).

New and strengthened features:
- §5.7 Dynamic/static vessel–mission grouping (Param.group_* + dual‑driven Top‑k candidates)
- Convergence fallback (force full pricing every q rounds; trigger full pricing after s rounds with no new columns) → preserves LP lower bound compared to no grouping
- FSRU key aliases/nested parsing (fsru_R_max / fsru_Rmax / params.fsru.*)
- Retains existing features: two linear FSRU constraint sets (rate buckets + prefix inventory), robust accumulation, and piecewise carbon
"""

################################################################################
# ===== BEGIN MERGED MODULE: attribute_utils.py =====
################################################################################

from typing import Any, Dict, Optional, List, Union
import heapq
import math
import json
from dataclasses import dataclass, field, fields


def get_attribute(obj: Any, attr_name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    return getattr(obj, attr_name, default)


def has_attribute(obj: Any, attr_name: str) -> bool:
    if obj is None:
        return False
    return hasattr(obj, attr_name)


def get_dict_value(d: Dict, key: str, default: Any = None) -> Any:
    if d is None:
        return default
    return d.get(key, default)


def safe_get_nested_attribute(obj: Any, attr_path: str, default: Any = None) -> Any:
    if obj is None:
        return default
    attrs = attr_path.split('.')
    current = obj
    for attr in attrs:
        current = get_attribute(current, attr)
        if current is None:
            return default
    return current


def safe_get_nested_dict(d: Dict, key_path: str, default: Any = None) -> Any:
    if d is None:
        return default
    keys = key_path.split('.')
    current = d
    for key in keys:
        if not isinstance(current, dict):
            return default
        current = get_dict_value(current, key)
        if current is None:
            return default
    return current


class AttributeAccessor:
    def __init__(self, obj: Any):
        self._obj = obj

    def get(self, attr_name: str, default: Any = None) -> Any:
        return get_attribute(self._obj, attr_name, default)

    def has(self, attr_name: str) -> bool:
        if self._obj is None: return False
        return hasattr(self._obj, attr_name)

    def __call__(self, attr_name: str, default: Any = None) -> Any:
        return self.get(attr_name, default)

    def __getattr__(self, name: str) -> Any:
        value = get_attribute(self._obj, name)
        return AttributeAccessor(value)


class DictAccessor:
    def __init__(self, d: Dict):
        self._dict = d

    def get(self, key: str, default: Any = None) -> Any:
        return get_dict_value(self._dict, key, default)

    def has(self, key: str) -> bool:
        if self._dict is None:
            return False
        return key in self._dict

    def __call__(self, key: str, default: Any = None) -> Any:
        return self.get(key, default)

    def __getitem__(self, key: str) -> Any:
        value = get_dict_value(self._dict, key)
        if isinstance(value, dict):
            return DictAccessor(value)
        return value

    def __getattr__(self, name: str) -> Any:
        value = get_dict_value(self._dict, name)
        if isinstance(value, dict):
            return DictAccessor(value)
        return value


################################################################################
# ===== BEGIN MERGED MODULE: doc.py =====
################################################################################

class BsPrefix:
    """Bertsimas–Sim Gamma budget prefix accumulator (keeps top‑k plus fractional part)."""

    def __init__(self, gamma: float):
        self.k = int(max(0.0, float(gamma)))
        self.frac = max(0.0, float(gamma) - self.k)
        self.h = []  # Min-heap storing current top‑k values
        self.sum_top = 0.0
        self.next_best = 0.0

    def push(self, delta: float):
        if delta is None: return
        delta = float(delta)
        if self.k <= 0:
            if delta > self.next_best: self.next_best = delta
            return
        if len(self.h) < self.k:
            heapq.heappush(self.h, delta)
            self.sum_top += delta
        else:
            if delta > self.h[0]:
                self.sum_top += delta - self.h[0]
                heapq.heapreplace(self.h, delta)
            else:
                if delta > self.next_best: self.next_best = delta

    def overhead(self) -> float:
        return self.sum_top + self.frac * self.next_best

    def is_within_budget(self) -> bool:
        return True

    def get_total_uncertainty(self) -> dict:
        return {
            'overhead': self.overhead(),
            'k': self.k,
            'frac': self.frac,
            'next_best': self.next_best,
            'sum_top': self.sum_top,
            'count': len(self.h)
        }


class Func:
    __slots__ = []

    @staticmethod
    def array_multi(a1: List[Union[int, float]], a2: List[Union[int, float]]) -> float:
        if len(a1) != len(a2):
            raise ValueError("Two arrays must have the same length")
        s = 0.0
        for i in range(len(a1)):
            s += a1[i] * a2[i]
        return s

    @staticmethod
    def array_multi_int_double(a1: List[int], a2: List[float]) -> float:
        return Func.array_multi(a2, a1)


class Mission:
    __slots__ = [
        'id', 'demand', 'twl_pick_up', 'twu_pick_up', 'twl_deliver', 'twu_deliver', 'unload_port_id',
        'rt1', 'rt2', 'ht1', 'ht2', 'em_price', 'delta_ht1', 'delta_ht2', 'delta_rt1', 'delta_rt2'
    ]

    def __init__(self):
        self.id: int = 0
        self.demand: float = 0.0
        self.twl_pick_up: int = 0
        self.twu_pick_up: int = 0
        self.twl_deliver: int = 0
        self.twu_deliver: int = 0
        self.unload_port_id: int = 0
        self.rt1: List[int] = []
        self.rt2: List[int] = []
        self.ht1: int = 0
        self.ht2: int = 0
        self.em_price: float = 0.0
        self.delta_ht1: float = 0.0
        self.delta_ht2: float = 0.0
        self.delta_rt1: List[float] = []
        self.delta_rt2: List[float] = []

    def __str__(self) -> str:
        return str(self.id)


class Port:
    __slots__ = ['id', 'name', 'berth_count']

    def __init__(self):
        self.id: int = 0
        self.name: str = ""
        self.berth_count: int = 1


class Vessel:
    __slots__ = [
        'id', 'name', 'rent_day', 'carbon_day', 'speedrent', 'speed_carbon',
        'service_time4_missions_p2', 'capacity', 'start_time', 'start_rent_time', 'end_time', 'vt'
    ]

    class Vtype: own = 0; rent = 1

    def __init__(self):
        self.id: int = 0
        self.name: str = ""
        self.rent_day: float = 0.0
        self.carbon_day: float = 0.0
        self.speedrent: List[float] = []
        self.speed_carbon: List[float] = []
        self.service_time4_missions_p2: List[int] = []
        self.capacity: float = 0.0
        self.start_time: int = 0
               # Hire start offset (only applies to the first voyage of a rented vessel)
        self.start_rent_time: int = 0
        self.end_time: int = 0
        self.vt: int = Vessel.Vtype.own

    def __str__(self) -> str:
        return f"Vessel(ID={self.id}, Capacity={self.capacity})"


class Plan:
    """Unified column (single‑vessel plan)."""
    __slots__ = [
        # Basics
        'vessel', 'before_rent_ideal', 'serve_order', 'pickup_wait', 'deliver_wait', 'match_string',
        'total_time', 'total_cost', 'total_carbon_emission', 'total_carbon_cost', 'speed_choice1', 'speed_choice2',
        # Computation
        'voyage_cost', 'wait_cost', 'if_serve_mission', 'if_use_vessel', 'if_berthing', 'if_load_berthing',
        'price_to_reduce',
        # Misc
        'extend_pool', 'pres_flag', 'complete_flag', 'min_slack_time', 'urgency_score',
        # Robust
        'nom_time', 'T_nom_span', 'T_rob_span', 'robust_extra_time', 'cost_robust_uplift', 'gamma_sea', 'gamma_port',
        # FSRU column attributes
        'fsru_send_profile', 'fsru_bucket_qty', 'fsru_prefix_qty'
    ]

    def __init__(self, i: Optional[int] = None):
        self.vessel: Optional[Vessel] = None
        self.before_rent_ideal: int = 0
        self.serve_order: List[Mission] = []
        self.pickup_wait: List[int] = []
        self.deliver_wait: List[int] = []
        self.match_string: str = ""
        self.total_time: int = 0
        self.total_cost: float = 0.0
        self.total_carbon_emission: float = 0.0
        self.total_carbon_cost: float = 0.0
        self.speed_choice1: List[int] = []
        self.speed_choice2: List[int] = []
        self.voyage_cost: float = 0.0
        self.wait_cost: float = 0.0
        self.if_serve_mission: List[int] = []
        self.if_use_vessel: List[int] = []
        self.if_berthing: List[int] = []
        self.if_load_berthing: List[int] = []
        self.price_to_reduce: float = 0.0
        self.extend_pool: List[Mission] = []
        self.pres_flag: bool = False
        self.complete_flag: bool = False
        self.min_slack_time: int = 0
        self.urgency_score: float = 0.0
        self.nom_time: int = 0
        self.gamma_sea: BsPrefix = BsPrefix(Param.gamma_sea if Param.gamma_sea else Param.gamma)
        self.gamma_port: BsPrefix = BsPrefix(Param.gamma_port if Param.gamma_port else Param.gamma)
        self.T_nom_span: int = 0
        self.T_rob_span: int = 0
        self.robust_extra_time: float = 0.0
        self.cost_robust_uplift: float = 0.0
        # FSRU attributes
        self.fsru_send_profile: List[float] = []
        self.fsru_bucket_qty: List[float] = []
        self.fsru_prefix_qty: List[float] = []
        if i is not None: self.get_all_pres()

    @property
    def reduced_price(self) -> float:
        return self.total_cost - self.price_to_reduce

    def __str__(self) -> str:
        if self.vessel is None: return "EM"
        run1time, run2time = [], []
        for i in range(len(self.speed_choice1)):
            run1time.append(self.serve_order[i].rt1[self.speed_choice1[i]])
            run2time.append(self.serve_order[i].rt2[self.speed_choice2[i]])
        sb = []
        sb.append(str(self.vessel))
        sb.append(";s:")
        sb.append(str(self.vessel.start_time + self.before_rent_ideal))
        time = self.vessel.start_time + self.before_rent_ideal
        for i in range(len(self.speed_choice1)):
            sb.append(f"; m:{self.serve_order[i]} Pw:{time}")
            time += self.pickup_wait[i]
            sb.append(f" h1t:{time}")
            time += self.serve_order[i].ht1
            sb.append(f" R1t:{time}")
            time += run1time[i]
            sb.append(f" Dw:{time}")
            time += self.deliver_wait[i]
            sb.append(f" h2t:{time}")
            time += self.serve_order[i].ht2
            sb.append(f" R2t:{time}")
            time += run2time[i]
        sb.append(f"; Cost:{self.total_cost}")
        sb.append(f"; CarbonCost:{self.total_carbon_cost}")
        sb.append(f"; CarbonEmission:{self.total_carbon_emission}")
        return "".join(sb)

    def to_pattern2(self) -> str:
        if self.vessel is None: return "EM"
        run1time, run2time = [], []
        for i in range(len(self.speed_choice1)):
            run1time.append(self.serve_order[i].rt1[self.speed_choice1[i]])
            run2time.append(self.serve_order[i].rt2[self.speed_choice2[i]])
        sb = []
        sb.append(str(self.vessel))
        sb.append(";s:")
        sb.append(str(self.vessel.start_time + self.before_rent_ideal))
        for i in range(len(self.speed_choice1)):
            sb.append(f"; m:{self.serve_order[i]} Pw:{self.pickup_wait[i]}")
            sb.append(f" h1t:{self.serve_order[i].ht1}")
            sb.append(f" R1t:{run1time[i]}")
            sb.append(f" SC1:{self.speed_choice1[i]}")
            sb.append(f" Dw:{self.deliver_wait[i]}")
            sb.append(f" h2t:{self.serve_order[i].ht2}")
            sb.append(f" R2t:{run2time[i]}")
            sb.append(f" SC2:{self.speed_choice2[i]}")
        sb.append(f"; Cost:{self.total_cost}")
        sb.append(f"; CarbonCost:{self.total_carbon_cost}")
        sb.append(f"; CarbonEmission:{self.total_carbon_emission}")
        return "".join(sb)

    def get_mission_by_index(self, i: int) -> Optional[Mission]:
        if self.serve_order is None: return None
        return self.serve_order[i] if i < len(self.serve_order) else None

    def cal_total_time_n_cost(self) -> None:
        """Accumulate BS ambiguity budget only via JSON/Excel delta_*; no extra gamma*nominal-time overlay."""
        if self.vessel is None: return
        if self.before_rent_ideal > 0:
            self.total_time = self.vessel.start_time + self.before_rent_ideal
            self.nom_time = self.vessel.start_time + self.before_rent_ideal
        else:
            self.total_time = self.vessel.start_time
            self.nom_time = self.vessel.start_time
        self.total_cost = 0.0
        self.total_carbon_emission = 0.0
        self.total_carbon_cost = 0.0
        self.cost_robust_uplift = 0.0

        # Reinitialize BS prefix accumulators (keep clean per recomputation)
        self.gamma_sea = BsPrefix(Param.gamma_sea if Param.gamma_sea else Param.gamma)
        self.gamma_port = BsPrefix(Param.gamma_port if Param.gamma_port else Param.gamma)

        start_time = self.nom_time

        for i in range(len(self.serve_order)):
            # Pickup waiting
            self.nom_time += self.pickup_wait[i]

            # Load duration + port delta
            _ = self.nom_time + self.gamma_port.overhead()
            self.nom_time += self.serve_order[i].ht1
            self.gamma_port.push(self.serve_order[i].delta_ht1)

            # Voyage leg 1 + sea delta
            _ = self.nom_time + self.gamma_sea.overhead()
            t1 = self.serve_order[i].rt1[self.speed_choice1[i]]
            self.nom_time += t1
            self.gamma_sea.push(self.serve_order[i].delta_rt1[self.speed_choice1[i]])

            # Unload waiting
            self.nom_time += self.deliver_wait[i]

            # Unload duration + port delta
            _ = self.nom_time + self.gamma_port.overhead()
            self.nom_time += self.serve_order[i].ht2
            self.gamma_port.push(self.serve_order[i].delta_ht2)

            # Voyage leg 2 + sea delta
            _ = self.nom_time + self.gamma_sea.overhead()
            t2 = self.serve_order[i].rt2[self.speed_choice2[i]]
            self.nom_time += t2
            self.gamma_sea.push(self.serve_order[i].delta_rt2[self.speed_choice2[i]])

            # Nominal cost accumulation
            if i > 0 or self.vessel.vt != self.vessel.Vtype.rent:
                self.total_cost += self.vessel.rent_day * self.pickup_wait[i]
            self.total_cost += self.vessel.rent_day * self.serve_order[i].ht1
            self.total_cost += self.vessel.speedrent[self.speed_choice1[i]] * t1
            self.total_cost += self.vessel.rent_day * t1
            self.total_carbon_emission += self.vessel.speed_carbon[self.speed_choice1[i]] * t1
            self.total_cost += self.vessel.rent_day * self.deliver_wait[i]
            self.total_cost += self.vessel.rent_day * self.serve_order[i].ht2
            self.total_cost += self.vessel.speedrent[self.speed_choice2[i]] * t2
            self.total_cost += self.vessel.rent_day * t2
            self.total_carbon_emission += self.vessel.speed_carbon[self.speed_choice2[i]] * t2

        # Carbon pricing: support piecewise tiers or linear mode
        if getattr(Param, 'carbon_piecewise', 0):
            tiers = list(getattr(Param, 'carbon_tiers', []) or [])
            caps = list(getattr(Param, 'carbon_caps', []) or [])

            if not tiers:
                tau = float(getattr(Param, 'carbon_price', 0.0) or 0.0)
                tiers = [tau]
                caps = [float('inf')]

            norm_caps = []
            for i in range(len(tiers)):
                if i < len(caps):
                    c = caps[i]
                    try:
                        if isinstance(c, str) and c.strip().lower() in ("inf", "infinity"):
                            norm_caps.append(float('inf'))
                        else:
                            norm_caps.append(float(c))
                    except Exception:
                        norm_caps.append(float('inf'))
                else:
                    norm_caps.append(float('inf'))
            caps = norm_caps

            remaining = float(self.total_carbon_emission)
            cost_pw = 0.0
            for i, tau in enumerate(tiers):
                cap = caps[i]
                take = remaining if math.isinf(cap) else min(remaining, cap)
                take = max(0.0, float(take))
                cost_pw += take * float(tau)
                remaining -= take
                if remaining <= 1e-12:
                    break
            if remaining > 0.0:
                last_tau = float(tiers[-1])
                cost_pw += remaining * last_tau

            self.total_carbon_cost = cost_pw
            self.total_cost += self.total_carbon_cost
        else:
            self.total_carbon_cost = self.total_carbon_emission * Param.carbon_price
            self.total_cost += self.total_carbon_cost

        # Time span: nominal vs robust
        self.T_nom_span = self.nom_time - start_time
        overhead_total = self.gamma_sea.overhead() + self.gamma_port.overhead()
        self.T_rob_span = int(self.T_nom_span + overhead_total)
        self.robust_extra_time = overhead_total

        # Robust charter uplift (rent vessels only)
        if Param.use_robust_charter and self.vessel and self.vessel.vt == self.vessel.Vtype.rent:
            self.cost_robust_uplift = self.vessel.rent_day * self.robust_extra_time
            self.total_cost += self.cost_robust_uplift

        self.total_time = self.T_rob_span + start_time

    def negative_reduced_price(self) -> bool:
        tol = getattr(Param, 'rp_tol', 1e-6)
        try:
            rp = float(self.reduced_price)
        except Exception:
            rp = (self.total_cost - self.price_to_reduce)
        return rp <= -float(tol)

    # ---------- FSRU: build column's FSRU send profile / bucket qty / prefix qty ----------
    def get_fsru_pres(self) -> None:
        self.fsru_send_profile = []
        self.fsru_bucket_qty = []
        self.fsru_prefix_qty = []

        if not bool(getattr(Param, 'fsru_active', False)):
            return

        H = int(getattr(Param, 'horizon_length', 0) or 0)
        B_len = int(getattr(Param, 'fsru_bucket_hours', 0) or 0)
        if H <= 0 or B_len <= 0:
            return

        send = [0.0] * H

        # Replicate robust advancement logic, consistent with get_berth_pres
        t = self.vessel.start_time + self.before_rent_ideal if self.vessel else 0
        gamma_sea = BsPrefix(Param.gamma_sea if Param.gamma_sea > 0 else Param.gamma)
        gamma_port = BsPrefix(Param.gamma_port if Param.gamma_port > 0 else Param.gamma)

        for i in range(len(self.serve_order)):
            m = self.serve_order[i]

            # Pre‑load waiting
            t += self.pickup_wait[i]

            # Load phase: allocate by more negative bucket dual first, capped per hour
            ht1 = int(getattr(m, 'ht1', 0) or 0)
            demand = float(getattr(m, 'demand', 0.0) or 0.0)
            rob_before = t + gamma_port.overhead()

            # Parameters: per‑hour cap (<=0 means default, rule off) and bucket duals
            Rmax = float(getattr(Param, 'fsru_R_max', 0.0) or 0.0)
            psi = list(getattr(Param, 'dp4_fsru_rate', []) or [])

            # Build hour indices occupied by the mission, with bucket id and dual
            hours = []  # (idx_hour, b_bucket, dual_value)
            start_idx = int(rob_before)
            for k in range(ht1):
                idx = start_idx + k
                if idx >= H:
                    break
                b = idx // B_len
                if b < 0:
                    b = 0
                if b >= (H + B_len - 1) // B_len:
                    b = (H + B_len - 1) // B_len - 1
                dual = float(psi[b]) if (psi and 0 <= b < len(psi)) else 0.0
                hours.append((idx, b, dual))

            # If valid duals and cap are given, allocate preferring more negative duals; otherwise keep uniform
            if (Rmax > 0.0) and hours and psi and len(psi) > 0:
                # Criterion: smaller (more negative) dual first; then smaller bucket id; then hour index
                hours.sort(key=lambda x: (x[2], x[1], x[0]))
                remaining = demand
                for (idx, _b, _dual) in hours:
                    if remaining <= 0.0:
                        break
                    # Remaining available capacity in this hour (considering previously occupied)
                    available = max(0.0, float(Rmax) - float(send[idx]))
                    if available <= 0.0:
                        continue
                    x = available if available < remaining else remaining
                    send[idx] += x
                    remaining -= x
                # If still remaining (e.g., D > ht1*Rmax), spread uniformly over available hours (respect cap)
                if remaining > 1e-12 and hours:
                    # Fallback: traverse hours again to fill remaining as much as possible
                    for (idx, _b, _dual) in hours:
                        if remaining <= 0.0:
                            break
                        available = max(0.0, float(Rmax) - float(send[idx]))
                        if available <= 0.0:
                            continue
                        x = available if available < remaining else remaining
                        send[idx] += x
                        remaining -= x
                # If still remaining, cannot satisfy within mission window — leave as is; do not exceed cap
            else:
                # Fallback: uniform split (same as original logic)
                r_i = (demand / ht1) if ht1 > 0 else 0.0
                cnt = 0
                rb = rob_before
                while cnt < ht1 and int(rb) < H:
                    idx = int(rb)
                    if 0 <= idx < H:
                        send[idx] += r_i
                    cnt += 1
                    rb += 1

            # Advance after loading + port uncertainty
            t += ht1
            if has_attribute(m, 'delta_ht1'):
                gamma_port.push(m.delta_ht1)

            # Voyage leg 1 + sea uncertainty
            s1 = int(self.speed_choice1[i]) if i < len(self.speed_choice1) else 0
            rt1_list = list(getattr(m, "rt1", []))
            run1 = int(rt1_list[s1]) if s1 < len(rt1_list) else 0
            t += run1
            if (has_attribute(m, 'delta_rt1') and s1 < len(m.delta_rt1)):
                gamma_sea.push(m.delta_rt1[s1])

            # Pre‑unload waiting
            t += self.deliver_wait[i]

            # Unload (FSRU does not send; not counted)
            ht2 = int(getattr(m, 'ht2', 0) or 0)
            t += ht2
            if has_attribute(m, 'delta_ht2'):
                gamma_port.push(m.delta_ht2)

            # Voyage leg 2 + sea uncertainty
            s2 = int(self.speed_choice2[i]) if i < len(self.speed_choice2) else 0
            rt2_list = list(getattr(m, "rt2", []))
            run2 = int(rt2_list[s2]) if s2 < len(rt2_list) else 0
            t += run2
            if (has_attribute(m, 'delta_rt2') and s2 < len(m.delta_rt2)):
                gamma_sea.push(m.delta_rt2[s2])

        # Aggregate into buckets
        B_cnt = (H + B_len - 1) // B_len
        bucket_qty = []
        for b in range(B_cnt):
            st = b * B_len
            ed = min((b + 1) * B_len, H)
            bucket_qty.append(sum(send[st:ed]))

        prefix_qty = []
        acc = 0.0
        for b in range(B_cnt):
            acc += bucket_qty[b]
            prefix_qty.append(acc)

        self.fsru_send_profile = send
        self.fsru_bucket_qty = bucket_qty
        self.fsru_prefix_qty = prefix_qty

    # --------------------------------------------------------------------------

    def cal_reduced_price(self) -> None:
        """Update reduced_price using master duals: reduced_price = total_cost - π·a"""
        self.cal_total_time_n_cost()
        self.get_all_pres()
        self.price_to_reduce = 0.0

        # Mission coverage dual
        if getattr(Param, 'dp4_missions', None):
            if self.if_serve_mission and len(Param.dp4_missions) == len(self.if_serve_mission):
                self.price_to_reduce += Func.array_multi(self.if_serve_mission, Param.dp4_missions)

        # Unload‑berth dual
        if getattr(Param, 'dp4_ports', None):
            if self.if_berthing and len(Param.dp4_ports) == len(self.if_berthing):
                self.price_to_reduce += Func.array_multi(self.if_berthing, Param.dp4_ports)

        # Load‑berth dual
        if getattr(Param, 'dp4_load_port', None):
            if self.if_load_berthing and len(Param.dp4_load_port) == len(self.if_load_berthing):
                self.price_to_reduce += Func.array_multi(self.if_load_berthing, Param.dp4_load_port)

        # Vessel‑usage dual
        if getattr(Param, 'dp4_vessels', None) and self.vessel is not None:
            if 0 <= self.vessel.id < len(Param.dp4_vessels):
                self.price_to_reduce += Param.dp4_vessels[self.vessel.id]

        # Carbon constraint dual (when piecewise carbon equality is enabled)
        if hasattr(Param, 'dp4_carbon_phi') and Param.dp4_carbon_phi:
            try:
                self.price_to_reduce += float(Param.dp4_carbon_phi) * float(self.total_carbon_emission)
            except Exception:
                pass

        # FSRU duals: rate buckets + prefix inventory
        if bool(getattr(Param, 'fsru_active', False)):
            if not self.fsru_bucket_qty or not self.fsru_prefix_qty:
                self.get_fsru_pres()

            if getattr(Param, 'dp4_fsru_rate', None) and self.fsru_bucket_qty:
                if len(Param.dp4_fsru_rate) == len(self.fsru_bucket_qty):
                    self.price_to_reduce += Func.array_multi(self.fsru_bucket_qty, Param.dp4_fsru_rate)

            if getattr(Param, 'dp4_fsru_prefix', None) and self.fsru_prefix_qty:
                if len(Param.dp4_fsru_prefix) == len(self.fsru_prefix_qty):
                    self.price_to_reduce += Func.array_multi(self.fsru_prefix_qty, Param.dp4_fsru_prefix)
            # Prefix lower‑bound dual contribution (if present)
            if getattr(Param, 'dp4_fsru_prefix_lo', None) and self.fsru_prefix_qty:
                if len(Param.dp4_fsru_prefix_lo) == len(self.fsru_prefix_qty):
                    self.price_to_reduce += Func.array_multi(self.fsru_prefix_qty, Param.dp4_fsru_prefix_lo)

    def extend(self) -> List['Plan']:
        self.cal_total_time_n_cost()
        rtn: List['Plan'] = []
        for i in range(len(self.extend_pool)):
            tmplist = self.extend_to(self.extend_pool[i])
            rtn.extend(tmplist)
        return rtn

    def extend_to(self, m: Mission) -> List['Plan']:
        tmp_list: List['Plan'] = []

        #hasnegtive = False

        for speed_index1 in range(Param.speed_count):
            # Baseline pre‑load waiting; reset to this for each return speed loop
            base_pickupwait = max(m.twl_pick_up - self.total_time, 0)
            for speed_index2 in range(Param.speed_count):
                # Reset pre‑load waiting per return speed to avoid cross‑speed accumulation
                pickupwait = base_pickupwait
                while (pickupwait + self.total_time < m.twu_pick_up and
                       (pickupwait < Param.max_wait or len(self.serve_order) == 0 or
                        (self.vessel and self.vessel.vt == self.vessel.Vtype.rent))):
                    deliverwait = max(m.twl_deliver - (self.total_time + pickupwait + m.ht1 + m.rt1[speed_index1]), 0)
                    arrivalTimeatDelivery = self.total_time + pickupwait + m.ht1 + m.rt1[speed_index1]
                    while (arrivalTimeatDelivery + deliverwait < m.twu_deliver
                           and deliverwait < Param.max_wait):

                        if arrivalTimeatDelivery  + deliverwait + m.ht2 +  m.rt2[speed_index2]< Param.horizon_length:
                            tmp_pp = Plan()
                            if len(self.serve_order) == 0 and self.vessel and self.vessel.vt == self.vessel.Vtype.rent:
                                tmp_pp.before_rent_ideal = pickupwait
                            tmp_pp.vessel = self.vessel
                            tmp_pp.extend_pool.extend(self.extend_pool)
                            tmp_pp.extend_pool.remove(m)
                            tmp_pp.serve_order.extend(self.serve_order)
                            tmp_pp.serve_order.append(m)
                            # First extend existing pre‑load waiting to keep in sync with serve_order
                            tmp_pp.pickup_wait.extend(self.pickup_wait)
                            if len(self.serve_order) == 0 and self.vessel and self.vessel.vt == self.vessel.Vtype.rent:
                                tmp_pp.pickup_wait.append(pickupwait - tmp_pp.before_rent_ideal)
                            else:
                                tmp_pp.pickup_wait.append(pickupwait)
                            tmp_pp.deliver_wait.extend(self.deliver_wait)
                            tmp_pp.deliver_wait.append(deliverwait)
                            tmp_pp.speed_choice1.extend(self.speed_choice1)
                            tmp_pp.speed_choice1.append(speed_index1)
                            tmp_pp.speed_choice2.extend(self.speed_choice2)
                            # Append current return speed index
                            tmp_pp.speed_choice2.append(speed_index2)
                            tmp_pp.cal_reduced_price()
                            tmp_list.append(tmp_pp)
                            
                            #hasnegtive = hasnegtive or tmp_pp.negative_reduced_price
                        deliverwait += 1
                    pickupwait += 1
        return tmp_list
    
    def fast_extend_to(self, m: Mission) -> List['Plan']:
        tmp_list: List['Plan'] = []
        hasnegtive = False
        for speed_index1 in range(Param.speed_count):
            # Baseline pre-load waiting; restart from this value for each return speed loop
           
            base_pickupwait = max(m.twl_pick_up - self.total_time, 0)
            for speed_index2 in range(Param.speed_count):
                # Reset pre-load waiting for each return speed to avoid cross-speed accumulation
                if not hasnegtive:
                    pickupwait = base_pickupwait
                while (pickupwait + self.total_time < m.twu_pick_up and
                       (pickupwait < Param.max_wait or len(self.serve_order) == 0 or
                        (self.vessel and self.vessel.vt == self.vessel.Vtype.rent))):
                    deliverwait = max(m.twl_deliver - (self.total_time + pickupwait + m.ht1 + m.rt1[speed_index1]), 0)
                    arrivalTimeatDelivery = self.total_time + pickupwait + m.ht1 + m.rt1[speed_index1]
                    while (arrivalTimeatDelivery + deliverwait < m.twu_deliver
                           and deliverwait < Param.max_wait):

                        if arrivalTimeatDelivery  + deliverwait + m.ht2 +  m.rt2[speed_index2]< Param.horizon_length:
                            tmp_pp = Plan()
                            if len(self.serve_order) == 0 and self.vessel and self.vessel.vt == self.vessel.Vtype.rent:
                                tmp_pp.before_rent_ideal = pickupwait
                            tmp_pp.vessel = self.vessel
                            tmp_pp.extend_pool.extend(self.extend_pool)
                            tmp_pp.extend_pool.remove(m)
                            tmp_pp.serve_order.extend(self.serve_order)
                            tmp_pp.serve_order.append(m)
                            # Extend existing pre-load waiting to keep in sync with serve_order
                            tmp_pp.pickup_wait.extend(self.pickup_wait)
                            if len(self.serve_order) == 0 and self.vessel and self.vessel.vt == self.vessel.Vtype.rent:
                                tmp_pp.pickup_wait.append(pickupwait - tmp_pp.before_rent_ideal)
                            else:
                                tmp_pp.pickup_wait.append(pickupwait)
                            tmp_pp.deliver_wait.extend(self.deliver_wait)
                            tmp_pp.deliver_wait.append(deliverwait)
                            tmp_pp.speed_choice1.extend(self.speed_choice1)
                            tmp_pp.speed_choice1.append(speed_index1)
                            tmp_pp.speed_choice2.extend(self.speed_choice2)
                            # Append current return speed index
                            tmp_pp.speed_choice2.append(speed_index2)
                            tmp_pp.cal_reduced_price()
                            tmp_list.append(tmp_pp)
                            hasnegtive = hasnegtive or tmp_pp.negative_reduced_price
                        deliverwait += 1
                    pickupwait += 1
        return tmp_list


    def get_vessel_pres(self) -> None:
        self.if_use_vessel = [0] * Param.vessel_count
        if self.vessel is not None:
            self.if_use_vessel[self.vessel.id] = 1

    def get_berth_pres(self) -> None:
        """Build load/unload berth occupancy (robust prefixes + timeline projection)."""
        self.if_berthing = [0] * (Param.port_count * Param.horizon_length)
        self.if_load_berthing = [0] * Param.horizon_length

        t = self.vessel.start_time + self.before_rent_ideal if self.vessel else 0
        gamma_sea = BsPrefix(Param.gamma_sea if Param.gamma_sea > 0 else Param.gamma)
        gamma_port = BsPrefix(Param.gamma_port if Param.gamma_port > 0 else Param.gamma)

        for i in range(len(self.serve_order)):
            # Pre‑load waiting
            t += self.pickup_wait[i]

            # Load berth occupancy (with robust lead time)
            rob_before = t + gamma_port.overhead()
            cnt = 0
            while cnt < self.serve_order[i].ht1 and rob_before < Param.horizon_length:
                self.if_load_berthing[int(rob_before)] = 1
                cnt += 1
                rob_before += 1

            # Advance by loading + port uncertainty
            t += self.serve_order[i].ht1
            if has_attribute(self.serve_order[i], 'delta_ht1'):
                gamma_port.push(self.serve_order[i].delta_ht1)

            # Voyage leg 1 + sea uncertainty
            t += self.serve_order[i].rt1[self.speed_choice1[i]]
            if (has_attribute(self.serve_order[i], 'delta_rt1') and
                    self.speed_choice1[i] < len(self.serve_order[i].delta_rt1)):
                gamma_sea.push(self.serve_order[i].delta_rt1[self.speed_choice1[i]])

            # Pre‑unload waiting
            t += self.deliver_wait[i]

            # Unload berth occupancy (with robust lead time)
            rob_before = t + gamma_port.overhead()
            cnt = 0
            while cnt < self.serve_order[i].ht2 and rob_before < Param.horizon_length:
                port_idx = self.serve_order[i].unload_port_id
                time_idx = int(rob_before)
                if port_idx < Param.port_count and time_idx < Param.horizon_length:
                    self.if_berthing[port_idx * Param.horizon_length + time_idx] = 1
                cnt += 1
                rob_before += 1

            # Advance by unloading + port uncertainty
            t += self.serve_order[i].ht2
            if has_attribute(self.serve_order[i], 'delta_ht2'):
                gamma_port.push(self.serve_order[i].delta_ht2)

            # Voyage leg 2 + sea uncertainty
            t += self.serve_order[i].rt2[self.speed_choice2[i]]
            if (has_attribute(self.serve_order[i], 'delta_rt2') and
                    self.speed_choice2[i] < len(self.serve_order[i].delta_rt2)):
                gamma_sea.push(self.serve_order[i].delta_rt2[self.speed_choice2[i]])

    def get_serve_mission_pres(self) -> None:
        self.if_serve_mission = [0] * Param.mission_count
        for i in range(len(self.serve_order)):
            self.if_serve_mission[self.serve_order[i].id] = 1

    def compute_additional_metrics(self) -> None:
        if not self.extend_pool:
            self.min_slack_time = float('inf')
            self.urgency_score = 0.0
        else:
            min_slack = float('inf')
            sum_urgency = 0.0
            current_time = self.total_time
            for m in self.extend_pool:
                slack = m.twu_pick_up - max(current_time, m.twl_pick_up)
                if slack < min_slack: min_slack = slack
                denominator = max(slack + 1.0, 0.1)
                sum_urgency += (m.demand / denominator)
            self.min_slack_time = min_slack
            self.urgency_score = sum_urgency / len(self.extend_pool)

    def get_all_pres(self) -> None:
        if not self.pres_flag:
            self.get_serve_mission_pres()
            self.get_berth_pres()
            self.get_vessel_pres()
            # FSRU column attributes
            if bool(getattr(Param, 'fsru_active', False)):
                self.get_fsru_pres()
            self.compute_additional_metrics()
            self.pres_flag = True

    @property
    def robust_cost(self) -> float:
        if not has_attribute(self, 'total_cost'):
            self.cal_total_time_n_cost()
        return self.total_cost

    @staticmethod
    def param_apply_cli(args):
        if has_attribute(args, 'gamma'):
            Param.gamma = args.gamma
        if has_attribute(args, 'gamma_sea') and args.gamma_sea is not None:
            Param.gamma_sea = args.gamma_sea
        if has_attribute(args, 'gamma_port') and args.gamma_port is not None:
            Param.gamma_port = args.gamma_port

        if has_attribute(args, 'delta_ht1') and args.delta_ht1 is not None and Param.missions:
            for m in Param.missions: m.delta_ht1 = args.delta_ht1
        if has_attribute(args, 'delta_ht2') and args.delta_ht2 is not None and Param.missions:
            for m in Param.missions: m.delta_ht2 = args.delta_ht2
        if has_attribute(args, 'delta_rt1') and args.delta_rt1 is not None and Param.missions:
            for m in Param.missions: m.delta_rt1 = args.delta_rt1
        if has_attribute(args, 'delta_rt2') and args.delta_rt2 is not None and Param.missions:
            for m in Param.missions: m.delta_rt2 = args.delta_rt2

        if has_attribute(args, 'rp_tol') and args.rp_tol is not None:
            Param.rp_tol = args.rp_tol
        if has_attribute(args, 'use_robust_charter'):
            Param.use_robust_charter = args.use_robust_charter

        # piecewise carbon options from CLI (optional)
        if has_attribute(args, 'carbon_piecewise') and args.carbon_piecewise is not None:
            Param.carbon_piecewise = int(1 if args.carbon_piecewise else 0)
        if has_attribute(args, 'tau') and args.tau:
            try:
                Param.carbon_tiers = [float(x) for x in str(args.tau).split(',') if len(x.strip()) > 0]
                Param.carbon_piecewise = 1
            except Exception:
                pass
        if has_attribute(args, 'delta') and args.delta:
            try:
                vals = []
                for _tok in str(args.delta).split(','):
                    t = _tok.strip().lower()
                    if not t: continue
                    vals.append(float('inf') if t in ('inf', 'infinity') else float(t))
                Param.carbon_caps = vals
            except Exception:
                pass

        print(f"\n[Param] Current robust configuration:")
        print(f"  gamma: {Param.gamma}, gamma_sea: {Param.gamma_sea}, gamma_port: {Param.gamma_port}")
        dht1 = dht2 = 0.0
        drt1 = []
        drt2 = []
        if Param.missions:
            dht1 = Param.missions[0].delta_ht1
            dht2 = Param.missions[0].delta_ht2
            drt1 = Param.missions[0].delta_rt1
            drt2 = Param.missions[0].delta_rt2
        print(f"  Uncertainty parameters: delta_ht1={dht1}, delta_ht2={dht2}")
        print(f"                  delta_rt1={drt1}, delta_rt2={drt2}")
        print(f"  use_robust_charter: {Param.use_robust_charter}")

    def get_robust_info(self) -> Optional[dict]:
        has_gamma = Param.gamma > 0 or Param.gamma_sea > 0 or Param.gamma_port > 0
        if not has_gamma: return None
        return {
            'gamma': Param.gamma, 'gamma_sea': Param.gamma_sea, 'gamma_port': Param.gamma_port,
            'delta_ht1': getattr(Param, 'delta_ht1', None), 'delta_ht2': getattr(Param, 'delta_ht2', None),
            'delta_rt1': getattr(Param, 'delta_rt1', None), 'delta_rt2': getattr(Param, 'delta_rt2', None),
            'nominal_time': get_attribute(self, 'nom_time', None),
            'robust_time': get_attribute(self, 'total_time', None),
            'robust_cost': self.robust_cost,
            'T_nom_span': get_attribute(self, 'T_nom_span', None),
            'T_rob_span': get_attribute(self, 'T_rob_span', None),
            'robust_extra_time': get_attribute(self, 'robust_extra_time', None),
            'cost_robust_uplift': get_attribute(self, 'cost_robust_uplift', None),
            'sea_budget': self.gamma_sea.get_total_uncertainty(),
            'port_budget': self.gamma_port.get_total_uncertainty(),
            'use_robust_charter': Param.use_robust_charter
        }

    def dominated_in(self, target: List['Plan']) -> bool:
        for i in range(len(target)):
            if target[i].dominate(self): return True
        return False

    def dominate(self, target: 'Plan') -> bool:
        result = self.total_cost - self.price_to_reduce < target.total_cost - target.price_to_reduce
        result = result  and self.total_time < target.total_time
        result = result  and self.nom_time < target.nom_time
        return result


# -- Param ---------------------------------------------------------------------

class ParamMeta(type):
    def __getattr__(cls, name: str) -> Any:
        if name == 'carboon_price':
            return cls.carbon_price
        valid_fields = {f.name for f in fields(cls)}
        import difflib
        close = difflib.get_close_matches(name, valid_fields, n=1, cutoff=0.6)
        if close:
            raise AttributeError(f"'Param' object has no attribute '{name}' - Did you mean '{close[0]}'?")
        raise AttributeError(
            f"'Param' object has no attribute '{name}' - Valid attributes include: {', '.join(sorted(valid_fields))}")


@dataclass(frozen=False)
class Param(metaclass=ParamMeta):
    max_wait: int = 40
    mission_count: int = 0
    v1_cnt: int = 0
    v2_cnt: int = 0
    vessel_count: int = 0
    port_count: int = 0
    load_berth_count: int = 0
    speed_count: int = 3
    horizon_length: int = 0
    horizon_days: int = 1
    carbon_price: float = 0.0
    mip_gap: float = 0.01
    iter_max: int = 100
    gamma: float = 0.0
    gamma_sea: float = 0.0
    gamma_port: float = 0.0
    use_robust_charter: int = 0
    delta_sail_out: List[float] = field(default_factory=list)
    delta_sail_in: List[float] = field(default_factory=list)
    cal_flag: int = 0
    mip_flag: int = 1
    missions: List[Mission] = field(default_factory=list)
    vessels: List[Vessel] = field(default_factory=list)
    ports: List[Port] = field(default_factory=list)
    rentvessels: List = field(default_factory=list)
    rentvessel_count: int = 0
    # --- carbon piecewise settings ---
    carbon_piecewise: int = 0
    carbon_tiers: List[float] = field(default_factory=list)
    carbon_caps: List[float] = field(default_factory=list)
    # reduced price tolerance
    rp_tol: float = 1e-6
    # dual of carbon equality (φ)
    dp4_carbon_phi: float = 0.0
    dp4_missions: List[float] = field(default_factory=list)
    dp4_vessels: List[float] = field(default_factory=list)
    dp4_ports: List[float] = field(default_factory=list)
    dp4_load_port: List[float] = field(default_factory=list)
    is_integer_solution: bool = False
    # optional exposure
    delta_ht1: float = 0.0
    delta_ht2: float = 0.0
    delta_rt1: float = 0.0
    delta_rt2: float = 0.0

    # ---------- FSRU parameters and duals ----------
    fsru_bucket_hours: int = 0            # Bucket length (hours per step)
    fsru_bucket_count: int = 0            # Number of buckets (= planning horizon H)
    fsru_bucket_edges: List[int] = field(default_factory=list)  # Bucket edges (0..H)
    fsru_R_max: float = 0.0               # Max regas/loading rate (quantity per hour)
    fsru_I0: float = 0.0                  # Initial inventory
    fsru_Imax: float = float('inf')       # Storage capacity (can be inf)
    fsru_S: List[float] = field(default_factory=list)  # Exogenous supply per bucket (length=H)
    fsru_s: float = 0.0                   # Constant growth rate (inventory increase per t)
    fsru_active: int = 0                  # Whether FSRU constraints are enabled (auto-detected)
    dp4_fsru_rate: List[float] = field(default_factory=list)    # psi_b
    dp4_fsru_prefix: List[float] = field(default_factory=list)  # eta_b
    # FSRU overflow penalty and lower-bound prefix duals (added after split)
    fsru_cbov: float = 100.0
    dp4_fsru_prefix_lo: List[float] = field(default_factory=list)

    # ---------- Grouping/iteration state ----------
    group_mode: str = "none"        # "none"|"static"|"dynamic"
    group_size: int = 0
    group_full_every: int = 0
    group_stall: int = 0
    group_anchor: int = 0
    group_epoch: int = 0
    cg_iter_count: int = 0
    group_force_full: int = 0       # Whether to force full pricing in this round
    group_stall_count: int = 0      # Consecutive "no new columns" count
    # Snapshot settings: write LP snapshot per added column within an iteration
    cg_snapshot_per_column: int = 0

    class PlanStatus:
        normal = 0
        over_capacity = 1
        not_in_window = 2

    def __getattr__(self, name: str) -> Any:
        return self.__class__.__getattr__(self.__class__, name)

    @staticmethod
    def init() -> None:
        Param.missions = []
        Param.ports = []
        Param.vessels = []
        Param.rentvessels = []
        Param.mission_count = 0
        Param.port_count = 0
        Param.vessel_count = 0
        Param.rentvessel_count = 0
        Param.horizon_length = 2000
        Param.is_integer_solution = False
        Param.load_berth_count = 0
        Param.gamma = 0.0
        Param.gamma_sea = 0.0
        Param.gamma_port = 0.0
        Param.rp_tol = 1e-6
        Param.delta_sail_out = []
        Param.delta_sail_in = []
        Param.use_robust_charter = False
        # FSRU
        Param.fsru_bucket_hours = 0
        Param.fsru_bucket_count = 0
        Param.fsru_bucket_edges = []
        Param.fsru_R_max = 0.0
        Param.fsru_I0 = 0.0
        Param.fsru_Imax = float('inf')
        Param.fsru_S = []
        Param.fsru_s = 0.0
        Param.fsru_active = 0
        Param.dp4_fsru_rate = []
        Param.dp4_fsru_prefix = []
        Param.dp4_fsru_prefix_lo = []
        Param.fsru_cbov = 100.0
        # Grouping
        Param.group_mode = "none"
        Param.group_size = 0
        Param.group_full_every = 0
        Param.group_stall = 0
        Param.group_anchor = 0
        Param.group_epoch = 0
        Param.cg_iter_count = 0
        Param.group_force_full = 0
        Param.group_stall_count = 0
        Param.cg_snapshot_per_column = 0

    @staticmethod
    def param_excelinit(excel_path) -> bool:
        # Same as original; FSRU/grouping Excel parsing not expanded here
        Param.init()
        try:
            import pandas as pd
            excel = pd.ExcelFile(excel_path)
            df_count = pd.read_excel(excel, sheet_name='Count', header=None)

            def _safe_int(x, default=0):
                try:
                    return int(x)
                except Exception:
                    return default

            def _safe_float(x, default=0.0):
                try:
                    return float(x)
                except Exception:
                    return default

            if df_count is not None and not df_count.empty:
                try:
                    Param.mission_count = _safe_int(df_count.iloc[0, 1])
                except Exception:
                    Param.mission_count = 0
                try:
                    Param.v1_cnt = _safe_int(df_count.iloc[1, 2])
                    Param.v2_cnt = _safe_int(df_count.iloc[1, 3])
                    Param.vessel_count = Param.v1_cnt + Param.v2_cnt
                except Exception:
                    Param.vessel_count = 0
                    Param.v1_cnt = 0
                    Param.v2_cnt = 0
                try:
                    Param.port_count = _safe_int(df_count.iloc[2, 1])
                except Exception:
                    Param.port_count = 0
                try:
                    Param.horizon_length = _safe_int(df_count.iloc[3, 1])
                except Exception:
                    Param.horizon_length = 0
                try:
                    Param.speed_count = _safe_int(df_count.iloc[4, 1])
                except Exception:
                    Param.speed_count = 3
                try:
                    Param.load_berth_count = _safe_int(df_count.iloc[5, 1])
                except Exception:
                    Param.load_berth_count = 1
                try:
                    Param.carbon_price = _safe_float(df_count.iloc[7, 1]) / 1000.0
                except Exception:
                    Param.carbon_price = 0.0
                try:
                    cal_flag_value = df_count.iloc[7, 5] if (df_count.shape[0] > 7 and df_count.shape[1] > 5) else 0
                    Param.cal_flag = 0 if (pd.isna(cal_flag_value)) else _safe_int(cal_flag_value, 0)
                except Exception:
                    Param.cal_flag = 0
                try:
                    Param.gamma = _safe_float(df_count.iloc[8, 1])
                    Param.gamma_sea = _safe_float(df_count.iloc[9, 1])
                    Param.gamma_port = _safe_float(df_count.iloc[10, 1])
                except Exception:
                    Param.gamma = 0.0
                    Param.gamma_sea = 0.0
                    Param.gamma_port = 0.0

            # Mission
            Param.missions = []
            mission_sheet_name = next((s for s in excel.sheet_names if s.lower() == 'mission'), None)
            if mission_sheet_name:
                df_mission = pd.read_excel(excel_path, sheet_name=mission_sheet_name, header=0)
                for i in range(min(Param.mission_count, len(df_mission))):
                    mission = Mission()
                    mission.id = i
                    mission.unload_port_id = _safe_int(df_mission.iloc[i, 2])
                    mission.demand = _safe_float(df_mission.iloc[i, 3])
                    mission.twl_deliver = _safe_int(df_mission.iloc[i, 4])
                    mission.twu_deliver = _safe_int(df_mission.iloc[i, 5])
                    mission.twl_pick_up = _safe_int(df_mission.iloc[i, 6])
                    mission.twu_pick_up = _safe_int(df_mission.iloc[i, 7])
                    mission.ht1 = _safe_int(df_mission.iloc[i, 8])
                    mission.ht2 = _safe_int(df_mission.iloc[i, 9])
                    mission.rt1 = []
                    mission.rt2 = []
                    for k in range(Param.speed_count):
                        mission.rt1.append(_safe_int(df_mission.iloc[i, 10 + k]))
                    for k in range(Param.speed_count):
                        mission.rt2.append(_safe_int(df_mission.iloc[i, 10 + Param.speed_count + k]))
                    mission.em_price = _safe_float(df_mission.iloc[i, 10 + 2 * Param.speed_count])
                    mission.delta_ht1 = _safe_float(df_mission.iloc[i, 11 + 2 * Param.speed_count])
                    mission.delta_ht2 = _safe_float(df_mission.iloc[i, 12 + 2 * Param.speed_count])
                    mission.delta_rt1 = []
                    mission.delta_rt2 = []
                    for k in range(Param.speed_count):
                        mission.delta_rt1.append(_safe_float(df_mission.iloc[i, 13 + 2 * Param.speed_count + k]))
                    for k in range(Param.speed_count):
                        mission.delta_rt2.append(_safe_float(df_mission.iloc[i, 13 + 3 * Param.speed_count + k]))
                    Param.missions.append(mission)

            # Port
            Param.ports = []
            port_sheet_name = next((s for s in excel.sheet_names if s.lower() == 'port'), None)
            if port_sheet_name:
                df_port = pd.read_excel(excel_path, sheet_name=port_sheet_name, header=0)
                for i in range(Param.port_count):
                    port = Port()
                    port.id = i
                    port.name = str(df_port.iloc[i, 1])
                    port.berth_count = _safe_int(df_port.iloc[i, 9], 1)
                    Param.ports.append(port)

            # Vessel
            Param.vessels = []
            own_sheet = next((s for s in excel.sheet_names if s.lower() == 'ownvessel'), None)
            if own_sheet:
                df_v = pd.read_excel(excel_path, sheet_name=own_sheet, header=0)
                for i in range(min(Param.v1_cnt, len(df_v))):
                    v = Vessel()
                    v.id = i
                    v.name = str(df_v.iloc[i, 1])
                    v.start_time = _safe_int(df_v.iloc[i, 2])
                    v.end_time = _safe_int(df_v.iloc[i, 3])
                    v.capacity = _safe_float(df_v.iloc[i, 4])
                    v.rent_day = _safe_float(df_v.iloc[i, 5])
                    v.speedrent = []
                    v.speed_carbon = []
                    for k in range(Param.speed_count):
                        v.speedrent.append(_safe_float(df_v.iloc[i, 6 + k]))
                    for k in range(Param.speed_count):
                        v.speed_carbon.append(_safe_float(df_v.iloc[i, 6 + Param.speed_count + k]))
                    Param.vessels.append(v)
            rent_sheet = next((s for s in excel.sheet_names if s.lower() == 'rentvessel'), None)
            if rent_sheet:
                df_v = pd.read_excel(excel_path, sheet_name=rent_sheet, header=0)
                for i in range(min(Param.v2_cnt, len(df_v))):
                    v = Vessel()
                    v.id = i + Param.v1_cnt
                    v.vt = Vessel.Vtype.rent
                    v.name = str(df_v.iloc[i, 1])
                    v.start_time = _safe_int(df_v.iloc[i, 2])
                    v.end_time = _safe_int(df_v.iloc[i, 3])
                    v.capacity = _safe_float(df_v.iloc[i, 4])
                    v.rent_day = _safe_float(df_v.iloc[i, 5])
                    v.speedrent = []
                    v.speed_carbon = []
                    for k in range(Param.speed_count):
                        v.speedrent.append(_safe_float(df_v.iloc[i, 6 + k]))
                    for k in range(Param.speed_count):
                        v.speed_carbon.append(_safe_float(df_v.iloc[i, 6 + Param.speed_count + k]))
                    Param.vessels.append(v)

            if (Param.v1_cnt + Param.v2_cnt) and (Param.v1_cnt + Param.v2_cnt != Param.vessel_count):
                Param.vessel_count = Param.v1_cnt + Param.v2_cnt

            if len(Param.missions) != Param.mission_count:
                print(f"Warning: mission count mismatch! in params: {Param.mission_count}, loaded: {len(Param.missions)}")
            if len(Param.ports) != Param.port_count:
                print(f"Warning: port count mismatch! in params: {Param.port_count}, loaded: {len(Param.ports)}")
            if len(Param.vessels) != Param.vessel_count:
                print(f"Warning: vessel count mismatch! in params: {Param.vessel_count}, loaded: {len(Param.vessels)}")

            # FSRU activation: default disabled when Excel not configured
            Param.fsru_active = int(Param.fsru_bucket_hours > 0 and (
                Param.fsru_R_max > 0 or Param.fsru_I0 > 0 or (Param.fsru_S and sum(Param.fsru_S) > 0)))
            return True
        except Exception as e:
            print(f"Error initializing parameters: {e}")
            import traceback; traceback.print_exc()
            Param.cal_flag = False
            return False

    @staticmethod
    def save_to_json(file_path=None) -> bool:
        try:
            import json
            from datetime import datetime
            mission_data = []
            for m in Param.missions:
                d = {
                    "id": m.id, "demand": getattr(m, 'demand', None),
                    "unload_port_id": getattr(m, 'unload_port_id', None),
                    "twl_pick_up": getattr(m, 'twl_pick_up', None), "twu_pick_up": getattr(m, 'twu_pick_up', None),
                    "twl_deliver": getattr(m, 'twl_deliver', None), "twu_deliver": getattr(m, 'twu_deliver', None),
                    "rt1": getattr(m, 'rt1', None), "rt2": getattr(m, 'rt2', None),
                    "ht1": getattr(m, 'ht1', None), "ht2": getattr(m, 'ht2', None),
                    "em_price": getattr(m, 'em_price', None),
                    "delta_ht1": getattr(m, 'delta_ht1', None), "delta_ht2": getattr(m, 'delta_ht2', None),
                    "delta_rt1": getattr(m, 'delta_rt1', None), "delta_rt2": getattr(m, 'delta_rt2', None),
                }
                mission_data.append({k: v for k, v in d.items() if v is not None})
            vessel_data = []
            for v in Param.vessels:
                vessel_data.append({
                    "id": v.id, "name": v.name, "rent_day": v.rent_day, "carbon_day": v.carbon_day,
                    "speedrent": v.speedrent, "speed_carbon": v.speed_carbon,
                    "capacity": v.capacity, "start_time": v.start_time, "start_rent_time": v.start_rent_time,
                    "end_time": v.end_time, "vt": v.vt
                })
            port_data = []
            for p in Param.ports:
                port_data.append({"id": p.id, "name": p.name, "berth_count": p.berth_count})
            data_to_save = {
                "missions": mission_data, "vessels": vessel_data, "ports": port_data,
                "params": {
                    "mission_count": Param.mission_count, "vessel_count": Param.vessel_count,
                    "port_count": Param.port_count,
                    "horizon_length": Param.horizon_length, "v1_cnt": Param.v1_cnt, "v2_cnt": Param.v2_cnt,
                    "speed_count": Param.speed_count, "load_berth_count": Param.load_berth_count,
                    "carbon_price": Param.carbon_price, "carbon_piecewise": Param.carbon_piecewise,
                    "carbon_tiers": Param.carbon_tiers, "carbon_caps": Param.carbon_caps, "cal_flag": Param.cal_flag,
                    "gamma": Param.gamma, "gamma_sea": Param.gamma_sea, "gamma_port": Param.gamma_port,
                    "use_robust_charter": Param.use_robust_charter,
                    "delta_sail_out": Param.delta_sail_out, "delta_sail_in": Param.delta_sail_in,
                    # FSRU params
                    "fsru_bucket_hours": Param.fsru_bucket_hours,
                    "fsru_bucket_count": Param.fsru_bucket_count,
                    "fsru_bucket_edges": Param.fsru_bucket_edges,
                    "fsru_R_max": Param.fsru_R_max,
                    "fsru_I0": Param.fsru_I0,
                    "fsru_Imax": Param.fsru_Imax,
                    "fsru_S": Param.fsru_S,
                    "fsru_s": Param.fsru_s
                },
                "meta": {"robust": {
                    "gamma": Param.gamma, "gamma_sea": Param.gamma_sea, "gamma_port": Param.gamma_port,
                    "use_robust_charter": Param.use_robust_charter,
                    "delta_sail_out": Param.delta_sail_out, "delta_sail_in": Param.delta_sail_in
                }}
            }
            if file_path is None:
                file_path = f"problem_data_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
            import os; os.makedirs(os.path.dirname(os.path.abspath(file_path)) or ".", exist_ok=True)
            with open(file_path, 'w', encoding='utf-8') as f:
                import json as _json
                _json.dump(data_to_save, f, ensure_ascii=False, indent=2)
            print(f"Saved problem data to: {file_path}")
            return True
        except Exception as e:
            print(f"Failed to save data: {str(e)}")
            import traceback; traceback.print_exc()
            return False

    @staticmethod
    def param_jsoninit(json_path) -> bool:
        Param.init()
        try:
            import json
            # Auto-detect JSON encoding and fallback
            enc_candidates = [
                'utf-8-sig', 'utf-8', 'gbk', 'cp936', 'cp1252', 'big5', 'shift_jis', 'mac_roman', 'cp437', 'latin-1'
            ]
            data = None
            _used_encoding = None
            last_err = None
            for enc in enc_candidates:
                try:
                    with open(json_path, 'r', encoding=enc, errors='strict') as f:
                        txt = f.read()
                    data = json.loads(txt)
                    _used_encoding = enc
                    break
                except Exception as e:
                    last_err = e
                    data = None
            if data is None:
                try:
                    with open(json_path, 'rb') as fb:
                        raw = fb.read()
                    data = json.loads(raw.decode('utf-8', errors='strict'))
                    _used_encoding = 'utf-8'
                except Exception as e:
                    print(f"Failed to initialize parameters from JSON (encoding detection failed): {e}")
                    import traceback; traceback.print_exc()
                    Param.cal_flag = False
                    return False
            try:
                setattr(Param, '_last_json_encoding', _used_encoding)
            except Exception:
                pass
            params = data.get('params', {})

            def _as_int(d, k, default=0):
                v = d.get(k, default)
                try:
                    return int(v)
                except Exception:
                    return default

            def _as_float(d, k, default=0.0):
                v = d.get(k, default)
                try:
                    return float(v)
                except Exception:
                    return default

            Param.mission_count = _as_int(params, 'mission_count', len(data.get('missions', [])))
            Param.vessel_count = _as_int(params, 'vessel_count', len(data.get('vessels', [])))
            Param.port_count = _as_int(params, 'port_count', len(data.get('ports', [])))
            Param.horizon_length = _as_int(params, 'horizon_length', 0)
            Param.v1_cnt = _as_int(params, 'v1_cnt', 0)
            Param.v2_cnt = _as_int(params, 'v2_cnt', 0)
            Param.load_berth_count = _as_int(params, 'load_berth_count', 1)
            Param.carbon_price = _as_float(params, 'carbon_price', 0.0)
            Param.cal_flag = int(params.get('cal_flag', 1))

            spc = _as_int(params, 'speed_count', 0)
            if spc <= 0:
                vlist = data.get('vessels', [])
                if vlist and isinstance(vlist[0].get('speedrent', []), list):
                    spc = len(vlist[0].get('speedrent', []))
            if spc <= 0:
                mlist = data.get('missions', [])
                if mlist and isinstance(mlist[0].get('rt1', []), list):
                    spc = len(mlist[0].get('rt1', []))
            Param.speed_count = max(1, spc if spc else 3)
            Param.gamma = _as_float(params, 'gamma', Param.gamma)
            Param.gamma_sea = _as_float(params, 'gamma_sea', Param.gamma_sea)
            Param.gamma_port = _as_float(params, 'gamma_port', Param.gamma_port)
            Param.use_robust_charter = bool(params.get('use_robust_charter', Param.use_robust_charter))

            def _list_of_float(x):
                if isinstance(x, list):
                    try:
                        return [float(v) for v in x]
                    except Exception:
                        return []
                try:
                    return [float(x)]
                except Exception:
                    return []

            Param.delta_sail_out = _list_of_float(params.get('delta_sail_out')) or [0.0] * Param.speed_count
            Param.delta_sail_in = _list_of_float(params.get('delta_sail_in')) or [0.0] * Param.speed_count

            # ---------- Parse FSRU parameters (read selected fields only) ----------
            # Read from JSON only: fsru_enable, fsru.Rmax, fsru.I0, fsru.Imax, fsru.s
            # Other fields follow defaults:
            # - Bucket length = 1; bucket count = horizon length H; bucket edges = [0..H]
            # - Supply vector S = [s] * H (if s is missing, s=0 → S=0)
            H = int(Param.horizon_length or 0)
            Param.fsru_bucket_hours = 1
            Param.fsru_bucket_count = H if H > 0 else 0
            Param.fsru_bucket_edges = list(range(0, H + 1)) if H > 0 else []

            # Rmax: read only params.fsru.Rmax (no alias fsru_R_max/fsru_Rmax)
            _rmax = get_dict_value(params.get('fsru', {}), 'Rmax', 0.0)
            try:
                Param.fsru_R_max = float(_rmax or 0.0)
            except Exception:
                Param.fsru_R_max = 0.0

            # I0/Imax: read only params.fsru.I0 / params.fsru.Imax
            try:
                Param.fsru_I0 = float(get_dict_value(params.get('fsru', {}), 'I0', 0.0))
            except Exception:
                Param.fsru_I0 = 0.0
            _Imax_val = get_dict_value(params.get('fsru', {}), 'Imax', float('inf'))
            try:
                if isinstance(_Imax_val, str) and _Imax_val.strip().lower() in ('inf', 'infinity'):
                    Param.fsru_Imax = float('inf')
                else:
                    Param.fsru_Imax = float(_Imax_val)
            except Exception:
                Param.fsru_Imax = float('inf')

            # s: read only params.fsru.s as constant growth rate; fill S=[s]*H
            _s_scalar = get_dict_value(params.get('fsru', {}), 's', None)
            try:
                s_val = float(_s_scalar) if _s_scalar is not None else None
            except Exception:
                s_val = None
            if s_val is None:
                Param.fsru_s = 0.0
            else:
                Param.fsru_s = s_val
            Param.fsru_S = [Param.fsru_s] * H if H > 0 else []

            # Explicit switch (read fsru_enable or nested fsru.enable)
            _fsru_enable = params.get('fsru_enable', get_dict_value(params.get('fsru', {}), 'enable', None))
            if _fsru_enable is not None:
                active_flag = bool(_fsru_enable)
            else:
                active_flag = True

            # Activation condition: bucket length = 1 and (R_max>0 or I0>0 or supply>0)
            Param.fsru_active = int(active_flag and Param.fsru_bucket_hours > 0 and (
                Param.fsru_R_max > 0 or Param.fsru_I0 > 0 or (Param.fsru_S and sum(Param.fsru_S) > 0)))

            # Overflow penalty cbov: keep default; do not read from JSON

            # ---------- Parse grouping parameters (allow override via JSON params) ----------
            Param.group_mode = str(params.get('grouping', Param.group_mode) or Param.group_mode).lower()
            Param.group_size = _as_int(params, 'group_size', Param.group_size)
            Param.group_full_every = _as_int(params, 'group_full_every', Param.group_full_every)
            Param.group_stall = _as_int(params, 'group_stall', Param.group_stall)
            Param.group_anchor = _as_int(params, 'group_anchor', Param.group_anchor)
            Param.group_epoch = _as_int(params, 'group_epoch', Param.group_epoch)

            if (Param.v1_cnt + Param.v2_cnt) and (Param.v1_cnt + Param.v2_cnt != Param.vessel_count):
                Param.vessel_count = Param.v1_cnt + Param.v2_cnt

            # missions
            Param.missions = []
            m_list = data.get('missions', [])
            for i, m in enumerate(m_list[:Param.mission_count]):
                mission = Mission()
                mission.id = _as_int(m, 'id', i)
                mission.demand = _as_float(m, 'demand', m.get('quantity', 0.0))
                _pid = _as_int(m, 'port_id', 0)
                mission.unload_port_id = _as_int(m, 'unload_port_id', _pid)
                mission.twl_pick_up = _as_int(m, 'twl_pick_up', _as_int(m, 'time_window_start', 0))
                mission.twu_pick_up = _as_int(m, 'twu_pick_up', _as_int(m, 'time_window_end', 0))
                mission.twl_deliver = _as_int(m, 'twl_deliver', 0)
                mission.twu_deliver = _as_int(m, 'twu_deliver', 0)
                ht1fb = m.get('load_time', None)
                ht2fb = m.get('unload_time', None)
                mission.ht1 = _as_int(m, 'ht1', int(ht1fb) if ht1fb is not None else 0)
                mission.ht2 = _as_int(m, 'ht2', int(ht2fb) if ht2fb is not None else 0)
                rt1 = m.get('rt1', [])
                rt2 = m.get('rt2', [])
                mission.rt1 = list(rt1) if isinstance(rt1, list) else []
                mission.rt2 = list(rt2) if isinstance(rt2, list) else []
                if len(mission.rt1) < Param.speed_count: mission.rt1 += [0] * (Param.speed_count - len(mission.rt1))
                if len(mission.rt2) < Param.speed_count: mission.rt2 += [0] * (Param.speed_count - len(mission.rt2))
                mission.delta_ht1 = float(m.get('delta_ht1', 0.0))
                mission.delta_ht2 = float(m.get('delta_ht2', 0.0))
                _rt1 = m.get('delta_rt1', 0.0)
                _rt2 = m.get('delta_rt2', 0.0)
                if isinstance(_rt1, list):
                    mission.delta_rt1 = [float(v) for v in _rt1] + [0.0] * max(0, Param.speed_count - len(_rt1))
                else:
                    mission.delta_rt1 = [float(_rt1)] * Param.speed_count
                if isinstance(_rt2, list):
                    mission.delta_rt2 = [float(v) for v in _rt2] + [0.0] * max(0, Param.speed_count - len(_rt2))
                else:
                    mission.delta_rt2 = [float(_rt2)] * Param.speed_count
                try:
                    mission.em_price = float(m.get('em_price', 0.0))
                except Exception:
                    mission.em_price = 0.0
                Param.missions.append(mission)

            # ports
            Param.ports = []
            p_list = data.get('ports', [])
            for i, p in enumerate(p_list[:Param.port_count]):
                port = Port()
                port.id = _as_int(p, 'id', i)
                port.name = str(p.get('name', f'Port_{port.id}'))
                port.berth_count = _as_int(p, 'berth_count', _as_int(p, 'n_berth', 1))
                Param.ports.append(port)

            # vessels
            Param.vessels = []
            Param.rentvessels = []
            v_list = data.get('vessels', [])
            for i, v in enumerate(v_list[:Param.vessel_count]):
                ves = Vessel()
                ves.id = _as_int(v, 'id', i)
                ves.name = str(v.get('name', f'Vessel_{ves.id}'))
                ves.start_time = _as_int(v, 'start_time', 0)
                ves.end_time = _as_int(v, 'end_time', 0)
                ves.start_rent_time = _as_int(v, 'start_rent_time', 0)
                ves.capacity = _as_float(v, 'capacity', 0.0)
                ves.rent_day = _as_float(v, 'rent_day', 0.0)
                sr = v.get('speedrent', [])
                sc = v.get('speed_carbon', [])
                ves.speedrent = list(sr) if isinstance(sr, list) else []
                ves.speed_carbon = list(sc) if isinstance(sc, list) else []
                if len(ves.speedrent) < Param.speed_count:
                    ves.speedrent += [0.0] * (Param.speed_count - len(ves.speedrent))
                if len(ves.speed_carbon) < Param.speed_count:
                    ves.speed_carbon += [0.0] * (Param.speed_count - len(ves.speed_carbon))
                vt_val = v.get('vt', v.get('type', 'rent'))
                if isinstance(vt_val, str):
                    ves.vt = Vessel.Vtype.rent if vt_val.lower() == 'rent' else Vessel.Vtype.own
                else:
                    try:
                        ves.vt = int(vt_val)
                    except Exception:
                        ves.vt = Vessel.Vtype.rent
                Param.vessels.append(ves)
                if ves.vt == Vessel.Vtype.rent:
                    Param.rentvessels.append(ves)

            if len(Param.missions) != Param.mission_count:
                print(f"Warning: mission count mismatch! in params: {Param.mission_count}, loaded: {len(Param.missions)}")
            if len(Param.ports) != Param.port_count:
                print(f"Warning: port count mismatch! in params: {Param.port_count}, loaded: {len(Param.ports)}")
            if len(Param.vessels) != Param.vessel_count:
                print(f"Warning: vessel count mismatch! in params: {Param.vessel_count}, loaded: {len(Param.vessels)}")
            return True
        except Exception as e:
            print(f"Failed to initialize parameters from JSON: {e}")
            import traceback; traceback.print_exc()
            Param.cal_flag = False
            return False


################################################################################
# ===== BEGIN MERGED MODULE: dp_for_price.py =====
################################################################################

class ENode:
    def __init__(self):
        self.parent: Optional['ENode'] = None
        self.children: List['ENode'] = []
        self.value: float = 0.0
        self._have_children: bool = True
        self.dominated: bool = False
        self.partial_plan: Optional[Plan] = None
        # Associated ETree (for fine-grained timing and counters)
        self.tree: Optional['ETree'] = None

    @property
    def have_children(self):
        return self._have_children

    @have_children.setter
    def have_children(self, v):
        self._have_children = v

    @staticmethod
    def make_root(vessel_no: int):
        if 0 <= vessel_no < len(Param.vessels):
            vessel = Param.vessels[vessel_no]
        else:
            raise ValueError(f"Invalid vessel number: {vessel_no}")

        node = ENode()
        node.partial_plan = Plan()
        node.partial_plan.vessel = vessel

        # ---- Build full set of capacity-feasible missions
        feasible = [m for m in Param.missions if vessel.capacity >= getattr(m, 'demand', 0.0)]

        # ---- Grouping control
        mode = (getattr(Param, "group_mode", "none") or "none").lower()
        k = int(getattr(Param, "group_size", 0) or 0)
        force_full = bool(getattr(Param, "group_force_full", 0))
        iter_id = int(getattr(Param, "cg_iter_count", 0) or 0)
        epoch = int(getattr(Param, "group_epoch", 0) or 0)
        anchor = int(getattr(Param, "group_anchor", 0) or 0)

        use_group = (mode in ("static", "dynamic")) and k > 0
        # Fallback: force full pricing takes precedence; else follow epoch/grouping policy
        if force_full:
            use_group = False
        elif epoch > 0 and iter_id <= epoch:
            # Grouping can still apply within early epoch (set use_group=False above to disable within epoch)
            use_group = use_group

        if not use_group:
            node.partial_plan.extend_pool = feasible
            return node

        # ---- Environment for dynamic scoring
        H = int(getattr(Param, "horizon_length", 0) or 0)
        dp_m = list(getattr(Param, "dp4_missions", []) or [])
        dp_lp = list(getattr(Param, "dp4_load_port", []) or [])
        dp_p = list(getattr(Param, "dp4_ports", []) or [])

        def _urgency_score(mis: Mission) -> float:
            st = max(getattr(vessel, "start_time", 0), getattr(mis, "twl_pick_up", 0))
            slack = getattr(mis, "twu_pick_up", 0) - st
            return float(getattr(mis, "demand", 0.0)) / max(1.0, float(slack))

        def _sum_load_dual(mis: Mission) -> float:
            if H <= 0 or not dp_lp: return 0.0
            t0 = max(getattr(vessel, "start_time", 0), getattr(mis, "twl_pick_up", 0))
            ht1 = int(getattr(mis, "ht1", 0))
            s = 0.0
            for t in range(t0, min(t0 + ht1, H)):
                try:
                    s += float(dp_lp[t])
                except Exception:
                    pass
            return s

        def _sum_unload_dual(mis: Mission) -> float:
            if H <= 0 or not dp_p: return 0.0
            ht1 = int(getattr(mis, "ht1", 0))
            rt1 = list(getattr(mis, "rt1", []) or [])
            rt1_min = int(min(rt1)) if rt1 else 0
            t0 = max(getattr(vessel, "start_time", 0), getattr(mis, "twl_pick_up", 0))
            t1 = t0 + ht1 + rt1_min
            ht2 = int(getattr(mis, "ht2", 0))
            p = int(getattr(mis, "unload_port_id", 0) or 0)
            s = 0.0
            for t in range(t1, min(t1 + ht2, H)):
                idx = p * H + t
                if 0 <= idx < len(dp_p):
                    try:
                        s += float(dp_p[idx])
                    except Exception:
                        pass
            return s

        def _score_dynamic(mis: Mission) -> float:
            # π_m + load_dual + unload_dual − small cost proxy (avoid obviously expensive missions)
            pi = 0.0
            if hasattr(mis, 'id') and 0 <= mis.id < len(dp_m):
                try:
                    pi = float(dp_m[mis.id])
                except Exception:
                    pi = 0.0
            s_load = _sum_load_dual(mis)
            s_unload = _sum_unload_dual(mis)
            # Cost proxy: rent*(ht1+ht2) + min(speedrent)*(min(rt1)+min(rt2))
            rent = float(getattr(vessel, "rent_day", 0.0) or 0.0)
            sr = list(getattr(vessel, "speedrent", []) or [])
            sr_min = float(min(sr)) if sr else 0.0
            rt1 = list(getattr(mis, "rt1", []) or [])
            rt2 = list(getattr(mis, "rt2", []) or [])
            cost_proxy = rent * (int(getattr(mis, "ht1", 0)) + int(getattr(mis, "ht2", 0))) \
                         + sr_min * (int(min(rt1)) if rt1 else 0) + sr_min * (int(min(rt2)) if rt2 else 0)
            return pi + s_load + s_unload - 1e-3 * cost_proxy

        chosen: List[Mission] = []
        if mode == "dynamic" and dp_m:
            # Dynamic: dual-driven scoring
            scored = [(m, _score_dynamic(m)) for m in feasible]
            scored.sort(key=lambda z: z[1], reverse=True)
            chosen = [z[0] for z in scored[:min(k, len(scored))]]
            if anchor > 0:
                urgent = sorted(feasible, key=_urgency_score, reverse=True)[:min(anchor, len(feasible))]
                ids = {m.id for m in chosen}
                for u in urgent:
                    if len(chosen) >= k: break
                    if u.id not in ids:
                        chosen.append(u); ids.add(u.id)
        else:
            # Static: sort by urgency and pick Top‑k
            chosen = sorted(feasible, key=_urgency_score, reverse=True)[:min(k, len(feasible))]

        node.partial_plan.extend_pool = chosen if chosen else feasible
        return node

    def make_children(self):
        # Generate per-stage processing: extend + sort + cal_reduced_price
        t0 = time.perf_counter()
        plans: List[Plan] = self.partial_plan.extend()
        # Count extension calls
        if getattr(self, 'tree', None) is not None:
            try:
                self.tree.extend_calls += 1
            except Exception:
                pass
        dt0 = time.perf_counter() - t0
        if getattr(self, 'tree', None) is not None:
            try:
                self.tree.time_gen += float(dt0)
            except Exception:
                pass
        if plans:
            t1 = time.perf_counter()
            for p in plans:
                p.cal_reduced_price()
            # Threshold pre-filter: keep only negative reduced price (per Param.rp_tol)
            try:
                plans = [p for p in plans if p.negative_reduced_price()]
            except Exception:
                plans = plans or []
            # Resort by reduced price ascending (negative first)
            try:
                plans.sort(key=lambda p: float(p.reduced_price))
            except Exception:
                pass
            # Beam width limit: truncate by tree.beam_width (>0 effective)
            bw = 0
            if getattr(self, 'tree', None) is not None:
                try:
                    bw = int(getattr(self.tree, 'beam_width', 0) or 0)
                except Exception:
                    bw = 0
            if bw and bw > 0 and len(plans) > bw:
                plans = plans[:bw]
            dt1 = time.perf_counter() - t1
            if getattr(self, 'tree', None) is not None:
                try:
                    self.tree.time_gen += float(dt1)
                except Exception:
                    pass
        # Construct child nodes and count generated plan nodes
        self.children = []
        for p in plans:
            ch = ENode()
            ch.parent = self
            ch.tree = self.tree
            ch.partial_plan = p
            ch.value = p.reduced_price
            ch.children = []
            self.children.append(ch)
            if getattr(self, 'tree', None) is not None:
                try:
                    self.tree.generated_plan_nodes += 1
                except Exception:
                    pass

    def negative(self):
        return self.partial_plan.negative_reduced_price()

    def dominate(self, target):
        if not isinstance(target, ENode): return False
        return self.partial_plan.dominate(target.partial_plan)

    def get_match_string(self):
        return str(self.partial_plan)

    def __str__(self):
        return str(self.partial_plan)


class ETree:
    def __init__(self):
        self.root = None
        self.queue = []
        self.negative_nodes = []
        self.vessel = None
        self.complete_nodes = []
        # Fine‑grained timing and counters (inside DP)
        self.time_gen = 0.0
        self.time_dom = 0.0
        self.extend_calls = 0
        self.generated_plan_nodes = 0
        self.dom_comp_self = 0
        self.dom_comp_against_complete = 0
        self.dom_comp_against_negative = 0
        # DP beam width; 0 or negative means no limit
        self.beam_width = 0

    def get_root(self):
        if self.vessel is None: raise ValueError("Vessel object not set")
        vessel_id = self.vessel.id
        self.root = ENode.make_root(vessel_id)
        # Pass tree pointer into root to aid detailed timing
        try:
            self.root.tree = self
        except Exception:
            pass
        self.root.make_children()
        self.in_queue(self.root.children)

    def iterate(self):
        while self.queue and not self.convergence():
            cur = self.out_queue()
            if cur.have_children:
                cur.make_children()
                self.in_queue(cur.children)

    def convergence(self):
        return len(self.negative_nodes) >= 20

    def in_queue(self, children):
        if not children: return
        n = len(children)
        # Self dominance comparison (O(n^2))
        t0 = time.perf_counter()
        ETree.self_dominate(children)
        dt0 = time.perf_counter() - t0
        try:
            self.time_dom += float(dt0)
            self.dom_comp_self += max(0, n * (n - 1))
        except Exception:
            pass
        # Compare against complete set
        t1 = time.perf_counter()
        ETree.set_dominated(children, self.complete_nodes)
        dt1 = time.perf_counter() - t1
        try:
            self.time_dom += float(dt1)
            self.dom_comp_against_complete += max(0, 2 * n * len(self.complete_nodes))
        except Exception:
            pass
        # Compare against negative node set
        t2 = time.perf_counter()
        ETree.set_dominated(children, self.negative_nodes)
        dt2 = time.perf_counter() - t2
        try:
            self.time_dom += float(dt2)
            self.dom_comp_against_negative += max(0, 2 * n * len(self.negative_nodes))
        except Exception:
            pass
        non_dominated = [n for n in children if not n.dominated]
        self.queue.extend(non_dominated)
        for n in non_dominated:
            if isinstance(n, ENode) and n.negative():
                self.negative_nodes.append(n)
        complete = [n for n in non_dominated if isinstance(n, ENode) and n.partial_plan.complete_flag]
        self.complete_nodes.extend(complete)

    def out_queue(self):
        if not self.queue: return None
        n = self.queue[0]
        self.queue.pop(0)
        return n

    @staticmethod
    def self_dominate(nodes):
        for i in range(len(nodes)):
            for j in range(i + 1, len(nodes)):
                if nodes[j].dominate(nodes[i]):
                    nodes[i].dominated = True
                elif nodes[i].dominate(nodes[j]):
                    nodes[j].dominated = True

    @staticmethod
    def set_dominated(list1, list2):
        for i in range(len(list1)):
            for j in range(len(list2)):
                if list2[j].dominate(list1[i]):
                    list1[i].dominated = True
                elif list1[i].dominate(list2[j]):
                    list2[j].dominated = True


################################################################################
# ===== BEGIN MERGED MODULE: rre_pool.py =====
################################################################################

import os, json, csv, argparse
from collections import OrderedDict


def plan_signature(pl: Plan) -> str:
    if pl.vessel is None: return "EM"
    key = [f"v{pl.vessel.id}", f"br{pl.before_rent_ideal}"]
    key += [f"m{m.id}" for m in pl.serve_order]
    key += [f"s1{sp}" for sp in pl.speed_choice1]
    key += [f"s2{sp}" for sp in pl.speed_choice2]
    key += [f"pw{w}" for w in pl.pickup_wait]
    key += [f"dw{w}" for w in pl.deliver_wait]
    return "|".join(key)


def make_seed_columns(verbose: bool = False):
    pool = []
    for v in Param.vessels:
        base = Plan()
        base.vessel = v
        base.extend_pool = [m for m in Param.missions if v.capacity >= m.demand]
        for m in base.extend_pool:
            seeds = base.extend_to(m)
            for pl in seeds:
                pool.append(pl)
        if verbose: print(f"[Seed] Vessel {v.id}-{v.name}: +{len(pool)} cumulative")
    return pool


def greedy_extend(pool, max_len=4, top_per_vessel=50, verbose=False):
    by_v = {}
    for pl in pool:
        vid = pl.vessel.id if pl.vessel else -1
        by_v.setdefault(vid, []).append(pl)
    out = []
    for vid, plist in by_v.items():
        plist.sort(key=lambda x: float(x.reduced_price))
        seeds = plist[:min(len(plist), top_per_vessel)]
        cnt_added = 0
        for seed in seeds:
            cur = seed
            while len(cur.serve_order) < max_len:
                kids = cur.extend()
                if not kids: break
                kids.sort(key=lambda x: float(x.reduced_price))
                best = kids[0]
                if best.reduced_price >= cur.reduced_price: break
                out.append(best)
                cur = best
                cnt_added += 1
        if verbose:
            vname = Param.vessels[vid].name if 0 <= vid < len(Param.vessels) else f"v{vid}"
            print(f"[Greedy] Vessel {vid}-{vname}: +{cnt_added} extended")
    return out


def finalize_and_dedupe(plans, verbose=False):
    sigset = set()
    final = []
    for pl in plans:
        try:
            pl.cal_total_time_n_cost()
            pl.get_all_pres()
            sig = plan_signature(pl)
            if sig in sigset: continue
            sigset.add(sig)
            final.append(pl)
        except Exception as e:
            if verbose: print(f"  skip a plan due to error: {e}")
            continue
    if verbose: print(f"[Finalize] unique columns = {len(final)}")
    return final


def plan_to_dict(pl: Plan, idx: int):
    d = OrderedDict({
        "id": idx, "vessel_id": pl.vessel.id if pl.vessel else -1,
        "vessel_name": pl.vessel.name if pl.vessel else "NA",
        "before_rent_ideal": pl.before_rent_ideal,
        "missions": [m.id for m in pl.serve_order],
        "pickup_wait": list(pl.pickup_wait), "deliver_wait": list(pl.deliver_wait),
        "speed_choice1": list(pl.speed_choice1), "speed_choice2": list(pl.speed_choice2),
        "total_time": int(pl.total_time), "total_cost": float(pl.total_cost),
        "total_carbon_emission": float(pl.total_carbon_emission),
        "total_carbon_cost": float(pl.total_carbon_cost),
        "if_serve_mission": list(pl.if_serve_mission),
        "if_use_vessel": list(pl.if_use_vessel),
        "if_berthing": list(pl.if_berthing),
        "if_load_berthing": list(pl.if_load_berthing),
        "nominal_time": pl.nom_time,
        "robust_cost": pl.robust_cost,
        "robust_time": pl.total_time,
        "cost_robust_uplift": pl.cost_robust_uplift,
        # FSRU column attributes
        "fsru_bucket_qty": list(getattr(pl, "fsru_bucket_qty", []) or []),
        "fsru_prefix_qty": list(getattr(pl, "fsru_prefix_qty", []) or [])
    })
    return d


def write_pool_outputs(plans, args):
    import datetime
    data = [plan_to_dict(pl, i) for i, pl in enumerate(plans)]

    metadata = {
        "gamma": args.gamma,
        "gamma_sea": args.gamma_sea,
        "gamma_port": args.gamma_port,
        "use_robust_charter": args.use_robust_charter,
        "timestamp": datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        "excel_file": os.path.basename(args.excel) if getattr(args, 'excel', None) else None,
        "json_file": os.path.basename(args.json) if getattr(args, 'json', None) else None,
        "params": {
            "max_len": args.max_len,
            "top_per_vessel": args.top_per_vessel
        }
    }

    if Param.missions:
        metadata["missions"] = []
        for mission in Param.missions:
            mission_dict = {
                "id": mission.id,
                "unload_port_id": mission.unload_port_id,
                "rt1": mission.rt1,
                "rt2": mission.rt2,
                "ht1": mission.ht1,
                "ht2": mission.ht2,
                "em_price": mission.em_price,
                "delta_ht1": mission.delta_ht1,
                "delta_ht2": mission.delta_ht2,
                "delta_rt1": mission.delta_rt1,
                "delta_rt2": mission.delta_rt2,
            }
            metadata["missions"].append(mission_dict)

    os.makedirs(os.path.dirname(os.path.abspath(args.out_json)) or ".", exist_ok=True)
    with open(args.out_json, "w", encoding="utf-8") as f:
        json.dump({
            "metadata": metadata,
            "columns": data,
            "pool_size": len(plans)
        }, f, ensure_ascii=False, indent=2)

    if args.out_csv:
        header = ["id", "vessel_id", "vessel_name", "len", "total_cost", "total_time", "missions", "speed1", "speed2"]
        with open(args.out_csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(header)
            for d in data:
                w.writerow([
                    d["id"], d["vessel_id"], d["vessel_name"],
                    len(d["missions"]), f"{d['total_cost']:.4f}", d["total_time"],
                    "-".join(map(str, d["missions"])),
                    "-".join(map(str, d["speed_choice1"])),
                    "-".join(map(str, d["speed_choice2"]))
                ])
    return len(data)


################################################################################
# ===== BEGIN MERGED MODULE: bnb_cplex.py =====
################################################################################

import time
import logging
import os
from datetime import datetime

import cplex
from cplex import SparsePair
from cplex.exceptions import CplexSolverError

logger = logging.getLogger("BNB_CPLEX")
logger.setLevel(logging.DEBUG)
if not logger.handlers:
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    fmt = logging.Formatter('[BNB_CPLEX] %(asctime)s - %(levelname)s - %(message)s', datefmt='%Y-%m-%d %H:%M:%S')
    fmt.converter = lambda *args: datetime.now().timetuple()
    ch.setFormatter(fmt)
    logger.addHandler(ch)
    fh = logging.FileHandler('bnb_cplex_debug.log', mode='a', encoding='utf-8')
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    logger.addHandler(fh)

DEBUG_LEVEL = {'INFO': logging.INFO, 'WARNING': logging.WARNING, 'ERROR': logging.ERROR, 'DEBUG': logging.DEBUG}
# Global quiet switch (default off). When True, core suppresses all logging.
SILENT = bool(int(os.getenv("MIRP_QUIET", "0") or "0"))
CURRENT_DEBUG_LEVEL = DEBUG_LEVEL['DEBUG']
_log_counter = 0


def set_quiet(flag: bool):
    """External toggle: switch core logging quiet mode on/off."""
    global SILENT
    SILENT = bool(flag)
    try:
        # Disable existing handlers to prevent writes to file/console
        logger.disabled = SILENT
        for h in list(logger.handlers or []):
            try:
                h.setLevel(logging.CRITICAL + 1)
            except Exception:
                pass
    except Exception:
        pass


def debug_log(level, msg):
    global _log_counter
    if SILENT:
        return
    _log_counter += 1
    m = f"[Log #{_log_counter}] {msg}"
    # Log messages at or above the current threshold (DEBUG -> log everything)
    if level >= CURRENT_DEBUG_LEVEL:
        if level == logging.INFO:
            logger.info(m)
        elif level == logging.WARNING:
            logger.warning(m)
        elif level == logging.ERROR:
            logger.error(m)
        else:
            logger.debug(m)


class OptimizeType: MAX = 1; MIN = -1


class GCConstraintInfo:
    def __init__(self):
        self.match_string_for_tabu: Optional[str] = None
        self.model: Optional[cplex.Cplex] = None
        self.const: Optional[int] = None
        self._name: str = ""
        self.lb = float('-inf')
        self.ub = float('inf')
        self._init_var_indices: List[int] = []
        self._init_var_coeffs: List[float] = []

    @property
    def name(self):
        return self._name

    @name.setter
    def name(self, v):
        self._name = v

    def add_to_model(self):
        assert self.model is not None
        if self.lb == float('-inf') and self.ub == float('inf'):
            debug_log(logging.WARNING, f"Constraint {self.name} is unbounded; skipping add")
            return
        senses = []
        rhs = []
        range_values = []
        if self.lb == self.ub:
            senses.append("E"); rhs.append(self.lb)
        elif self.lb != float('-inf') and self.ub != float('inf'):
            senses.append("R"); rhs.append(self.lb); range_values.append(self.ub - self.lb)
        elif self.lb != float('-inf'):
            senses.append("G"); rhs.append(self.lb)
        else:
            senses.append("L"); rhs.append(self.ub)
        lin = [SparsePair(self._init_var_indices, self._init_var_coeffs)]
        names = [self.name]
        self.model.linear_constraints.add(lin_expr=lin, senses=senses, rhs=rhs, range_values=range_values, names=names)
        self.const = self.model.linear_constraints.get_indices([self.name])[0]
        debug_log(logging.DEBUG, f"Constraint added successfully: {self.name} -> row index {self.const}")

    def add_column(self, var_idx: int, coeff: float):
        if self.const is None:
            self._init_var_indices.append(var_idx)
            self._init_var_coeffs.append(coeff)
            return
        self.model.linear_constraints.set_coefficients([(self.const, var_idx, float(coeff))])

    def __str__(self):
        return f"Constraint({self.name})"


class BnBGCCore:
    def __init__(self):
        self.model = cplex.Cplex()
        self._setup_cplex_parameters()
        self.column_generating_switch = True
        self.tabu_list: List[str] = []
        self.val_count = 0
        self.decision_vals: List[int] = []
        self.pattern: List[str] = []
        self.plans = []
        self.objvalues: List[float] = []
        self.val_values: List[float] = []
        self.STs1m: List[GCConstraintInfo] = []
        self.STs2v: List[GCConstraintInfo] = []
        self.STs3p: List[GCConstraintInfo] = []
        self.STs4lb: List[GCConstraintInfo] = []
        self.ems: List[int] = []
        self.zcarb: List[int] = []
        self.ST_carbon: Optional[GCConstraintInfo] = None
        self.carbon_active: bool = False
        # FSRU constraints and variables
        self.ST_fsru_rate: List[GCConstraintInfo] = []
        # Split prefix constraints into upper/lower groups
        self.ST_fsru_prefix_ub: List[GCConstraintInfo] = []
        # Lower bounds may not exist (−inf); align by storing None
        self.ST_fsru_prefix_lo: List[Optional[GCConstraintInfo]] = []
        # Overflow slack variables O[b], used in lower-bound constraints (Σu + O ≥ LB)
        self.O_fsru: List[int] = []
        self.fsru_active: bool = False
        self.fsru_bucket_len: int = 0
        self.fsru_bucket_cnt: int = 0
        self.fsru_bucket_lengths: List[int] = []
        self.fsru_supply: List[float] = []
        self.fsru_prefix_rhs_ub: List[float] = []
        self.fsru_prefix_rhs_lb: List[float] = []  # Warehouse overflow lower bound (can be negative → auto relax)
        self._forced_lp_once = False
        self.solve_time = 0.0
        # Control whether solve() enforces LP; convert_to_mip() sets this to False
        self.solve_as_lp = True
        # ===== Timing breakdown (total time and call counts) =====
        self.lp_time_total = 0.0
        self.pricing_time_total = 0.0
        self.lp_calls = 0
        self.pricing_calls = 0
        # Detailed timing (generation vs dominance comparison) and counts
        self.pricing_gen_time_total = 0.0
        self.pricing_dom_time_total = 0.0
        self.pricing_dom_compare_self_total = 0
        self.pricing_dom_compare_complete_total = 0
        self.pricing_dom_compare_negative_total = 0
        self.pricing_gen_plans_total = 0
        self.pricing_extend_calls = 0

    def _setup_cplex_parameters(self):
        self.model.objective.set_sense(self.model.objective.sense.minimize)
        try:
            self.model.parameters.timelimit.set(360 * 60)
        except Exception:
            pass
        try:
            self.model.parameters.threads.set(4)
        except Exception:
            pass
        try:
            self.model.parameters.parallel.set(self.model.parameters.parallel.values.opportunistic)
        except Exception:
            pass
        """
        # Disable presolve and aggregator to avoid constraint elimination
        # which can cause missing or unstable duals.
        try:
            self.model.parameters.preprocessing.presolve.set(0)
        except Exception:
            pass
        try:
            self.model.parameters.preprocessing.aggregator.set(0)
        except Exception:
            pass

        # Prefer primal simplex to improve dual stability.
        try:
            self.model.parameters.lpmethod.set(self.model.parameters.lpmethod.values.primal)
        except Exception:
            pass
        """

    def init(self, tree=None):
        M, V, P, H = Param.mission_count, Param.vessel_count, Param.port_count, Param.horizon_length
        self.STs1m = [GCConstraintInfo() for _ in range(M)]
        self.STs2v = [GCConstraintInfo() for _ in range(V)]
        self.STs3p = [GCConstraintInfo() for _ in range(P * H)]
        self.STs4lb = [GCConstraintInfo() for _ in range(H)]

        for i in range(M):
            c = self.STs1m[i]; c.model = self.model; c.name = f"s.t.1M{i}"; c.lb = 1.0; c.add_to_model()
        for v in range(V):
            c = self.STs2v[v]; c.model = self.model; c.name = f"s.t.2V{v}"; c.ub = 1.0; c.add_to_model()
        for k in range(P * H):
            c = self.STs3p[k]; c.model = self.model; c.name = f"s.t.3P{k}"
            port_idx = k // H; c.ub = float(Param.ports[port_idx].berth_count); c.add_to_model()
        for t in range(H):
            c = self.STs4lb[t]; c.model = self.model; c.name = f"s.t.4LB{t}"
            c.ub = float(Param.load_berth_count); c.add_to_model()

        # ---- Period-aggregate piecewise carbon pricing ----
        if getattr(Param, 'carbon_piecewise', 0):
            self.ST_carbon = GCConstraintInfo(); self.ST_carbon.model = self.model
            self.ST_carbon.name = "s.t.5CARB"; self.ST_carbon.lb = 0.0; self.ST_carbon.ub = 0.0; self.ST_carbon.add_to_model()
            names = []; objs = []; lbs = []; ubs = []; types = []
            tiers = list(getattr(Param, 'carbon_tiers', []) or [])
            caps = list(getattr(Param, 'carbon_caps', []) or [])
            if not tiers and float(getattr(Param, 'carbon_price', 0.0) or 0.0) > 0.0:
                tiers = [float(Param.carbon_price)]; caps = [cplex.infinity]
            for s, tau_s in enumerate(tiers):
                names.append(f"zC{s}"); objs.append(float(tau_s)); lbs.append(0.0)
                ub = float(caps[s]) if s < len(caps) else cplex.infinity
                ubs.append(ub); types.append(self.model.variables.type.continuous)
            if names:
                self.model.variables.add(names=names, obj=objs, lb=lbs, ub=ubs, types=types)
                start = self.val_count; self.zcarb = list(range(start, start + len(names)))
                self.val_count += len(names); self.decision_vals.extend(self.zcarb)
                self.pattern.extend([f"zC{s}" for s in range(len(names))])
                for idx in self.zcarb: self.ST_carbon.add_column(idx, -1.0)
                self.carbon_active = True
            else:
                self.carbon_active = False

        # emission slack/penalty variables for task coverage
        names = []; objs = []; lbs = []; ubs = []; types = []
        for i in range(M):
            names.append(f"em{i}")
            em_price = 0.0
            try: em_price = float(Param.missions[i].em_price)
            except Exception: pass
            objs.append(em_price); lbs.append(0.0); ubs.append(1.0)
            types.append(self.model.variables.type.continuous)
        if names:
            self.model.variables.add(names=names, obj=objs, lb=lbs, ub=ubs, types=types)
            start = self.val_count; self.ems = list(range(start, start + M))
            self.val_count += M; self.decision_vals.extend(self.ems)
            self.pattern.extend([f"em{i}" for i in range(M)])
            for i in range(M): self.STs1m[i].add_column(self.ems[i], 1.0)

        # ---------------- FSRU constraint initialization ----------------
        self._init_fsru_constraints()
        # -------------------------------------------------

        debug_log(logging.INFO, f"Initialization complete: variables={self.model.variables.get_num()}, constraints={self.model.linear_constraints.get_num()}")

    # FSRU constraint modeling
    def _init_fsru_constraints(self):
        H = int(getattr(Param, 'horizon_length', 0) or 0)
        B_len = int(getattr(Param, 'fsru_bucket_hours', 0) or 0)
        Rmax = float(getattr(Param, 'fsru_R_max', 0.0) or 0.0)
        I0 = float(getattr(Param, 'fsru_I0', 0.0) or 0.0)
        Imax = float(getattr(Param, 'fsru_Imax', float('inf')))
        S_list = list(getattr(Param, 'fsru_S', []) or [])

        active = bool(getattr(Param, 'fsru_active', False)) and (H > 0 and B_len > 0)
        self.fsru_active = active
        if not active:
            return

        # Time bucket partitioning
        B_cnt = (H + B_len - 1) // B_len
        bucket_lens = []
        for b in range(B_cnt):
            st = b * B_len; ed = min((b + 1) * B_len, H)
            bucket_lens.append(ed - st)

        # Normalize supply vector
        S = [0.0] * B_cnt
        for b in range(min(B_cnt, len(S_list))):
            try:
                S[b] = float(S_list[b])
            except Exception:
                S[b] = 0.0

        # Prefix RHS (upper/lower bounds)
        S_cum = []; acc = 0.0
        for b in range(B_cnt):
            acc += S[b]; S_cum.append(acc)
        prefix_ub = [I0 + S_cum[b] for b in range(B_cnt)]  # ≤ I0 + ΣS
        # Lower bound (overflow protection): Σu ≥ max(0, ΣS - Imax)
        prefix_lb = [I0 - Imax + S_cum[b] for b in range(B_cnt)]  # LB = I0 + ΣS - Imax

        """
        for b in range(B_cnt):
            lb = S_cum[b] - Imax
            prefix_lb.append(lb if lb > 0 else float('-inf'))
        """

        self.fsru_bucket_len = B_len
        self.fsru_bucket_cnt = B_cnt
        self.fsru_bucket_lengths = bucket_lens
        self.fsru_supply = S
        self.fsru_prefix_rhs_ub = prefix_ub
        self.fsru_prefix_rhs_lb = prefix_lb

        # Rate bucket constraints (only when Rmax > 0)
        self.ST_fsru_rate = [GCConstraintInfo() for _ in range(B_cnt)] if Rmax > 0 else []
        for b in range(B_cnt):
            if Rmax <= 0: break
            c = self.ST_fsru_rate[b]; c.model = self.model
            c.name = f"s.t.6FSRU_RATE{b}"
            c.ub = float(Rmax) * float(bucket_lens[b])  # Rmax * |b|
            c.add_to_model()

        # Split prefix inventory constraints: UB (Σu ≤ I0 + ΣS) and LB (Σu ≥ ΣS - Imax)
        # UB: always add
        self.ST_fsru_prefix_ub = [GCConstraintInfo() for _ in range(B_cnt)]
        for b in range(B_cnt):
            c = self.ST_fsru_prefix_ub[b]; c.model = self.model
            c.name = f"s.t.7aFSRU_PREFIX_UB{b}"
            c.ub = float(prefix_ub[b])
            c.add_to_model()

        # LB: add only when prefix lower bound is finite
        self.ST_fsru_prefix_lo = [None for _ in range(B_cnt)]
        for b in range(B_cnt):
            if prefix_lb[b] != float('-inf'):
                c = GCConstraintInfo(); c.model = self.model
                c.name = f"s.t.7bFSRU_PREFIX_LO{b}"
                c.lb = float(prefix_lb[b])
                c.add_to_model()
                self.ST_fsru_prefix_lo[b] = c

        # Overflow slack variables O[b]: used in LB constraints Σu + O ≥ LB; objective coefficient is cbov
        try:
            names = [] ; objs = [] ; lbs = [] ; ubs = [] ; types = []
            cbov = float(getattr(Param, 'fsru_cbov', 0.0) or 0.0)
            for b in range(B_cnt):
                names.append(f"O_fsru_b{b}")
                objs.append(cbov)
                lbs.append(0.0)
                ubs.append(cplex.infinity)
                types.append(self.model.variables.type.continuous)
            if names:
                self.model.variables.add(names=names, obj=objs, lb=lbs, ub=ubs, types=types)
                start = self.val_count
                self.O_fsru = [start + i for i in range(len(names))]
                self.decision_vals.extend(self.O_fsru)
                self.pattern.extend(names)
                self.val_count += len(names)
            # Add O[b] to prefix constraints:
            # LB (if exists): Σu + O ≥ LB → coefficient +1
            for b in range(B_cnt):
                c = self.ST_fsru_prefix_lo[b]
                if c is not None and 0 <= b < len(self.O_fsru):
                    c.add_column(self.O_fsru[b], 1.0)
            # UB: Σu + O ≤ UB → coefficient +1
            for b in range(B_cnt):
                c_ub = self.ST_fsru_prefix_ub[b] if b < len(self.ST_fsru_prefix_ub) else None
                if c_ub is not None and 0 <= b < len(self.O_fsru):
                    c_ub.add_column(self.O_fsru[b], 1.0)
        except Exception as e:
            debug_log(logging.WARNING, f"Exception when adding FSRU overflow variables: {e}")

        # [Change] FSRU pipeline variables: if FSRU is enabled, create q^{pipe}_{i,t}
        # for each task i at each time step t, and add them to rate-bucket and
        # prefix inventory constraints.
        try:
            if self.fsru_active:
                M = int(getattr(Param, 'mission_count', 0) or 0)
                H = int(getattr(Param, 'horizon_length', 0) or 0)
                if M > 0 and H > 0:
                    names = []; objs = []; lbs = []; ubs = []; types = []
                    for i in range(M):
                        for t in range(H):
                            names.append(f"Qpipe_m{i}_t{t}")
                            objs.append(0.0)
                            lbs.append(0.0)
                            ubs.append(cplex.infinity)
                            types.append(self.model.variables.type.continuous)
                    if names:
                        self.model.variables.add(names=names, obj=objs, lb=lbs, ub=ubs, types=types)
                        start = self.val_count
                        # Build index mapping: qpipe[i][t] → variable index
                        self.qpipe = [[-1 for _ in range(H)] for _ in range(M)]
                        idx = start
                        for i in range(M):
                            for t in range(H):
                                self.qpipe[i][t] = idx; idx += 1
                        self.val_count += len(names)
                        # Add qpipe variables to decision set and pattern
                        self.decision_vals.extend(range(start, start + len(names)))
                        self.pattern.extend(names)
                        # Inject qpipe variables into FSRU constraints:
                        # Rate-bucket constraints: each time t belongs to bucket b=t//B_len; coefficient 1
                        if self.ST_fsru_rate:
                            for i in range(M):
                                for t in range(H):
                                    b = t // B_len
                                    if 0 <= b < len(self.ST_fsru_rate):
                                        self.ST_fsru_rate[b].add_column(self.qpipe[i][t], 1.0)
                        # Prefix inventory (UB): coefficient 1 in all UB prefix constraints for b >= t//B_len
                        if self.ST_fsru_prefix_ub:
                            for i in range(M):
                                for t in range(H):
                                    b0 = t // B_len
                                    for b in range(max(0, b0), len(self.ST_fsru_prefix_ub)):
                                        self.ST_fsru_prefix_ub[b].add_column(self.qpipe[i][t], 1.0)
                        # Prefix inventory (lower bound): if present, coefficient 1 in all LO constraints where b >= t//B_len
                        if self.ST_fsru_prefix_lo:
                            for i in range(M):
                                for t in range(H):
                                    b0 = t // B_len
                                    for b in range(max(0, b0), len(self.ST_fsru_prefix_lo)):
                                        c = self.ST_fsru_prefix_lo[b]
                                        if c is not None:
                                            c.add_column(self.qpipe[i][t], 1.0)
                        # Task–pipe total and em_i linkage constraint (Eq. 44):
                        # For each mission i: ∑_t Qpipe_m{i}_t{t} - demand_i * em{i} = 0
                        try:
                            if self.fsru_active and hasattr(self, 'qpipe') and getattr(self, 'ems', None):
                                self.ST_fsru_qpipe_link = [GCConstraintInfo() for _ in range(M)]
                                for i in range(M):
                                    c = self.ST_fsru_qpipe_link[i]; c.model = self.model
                                    c.name = f"s.t.8FSRU_QPIPE_LINK{i}"
                                    c.lb = 0.0; c.ub = 0.0
                                    c.add_to_model()
                                    D_i = 0.0
                                    try:
                                        D_i = float(getattr(Param.missions[i], 'demand', 0.0) or 0.0)
                                    except Exception:
                                        D_i = 0.0
                                    # sum_t Qpipe_m{i}_t{t}
                                    for t in range(H):
                                        c.add_column(self.qpipe[i][t], 1.0)
                                    # - demand_i * em{i}
                                    if i < len(self.ems):
                                        c.add_column(self.ems[i], -float(D_i))
                        except Exception as e:
                            debug_log(logging.WARNING, f"Exception when adding FSRU Qpipe–ems linkage constraint: {e}")
        except Exception as e:
            debug_log(logging.WARNING, f"Exception during initialization of FSRU pipe variables and coefficients: {e}")

    # FSRU: compute bucket quantities and prefix accumulation for a mission under pipe mode
    def _pipe_fsru_vectors_for_mission(self, m: Mission) -> tuple[list, list]:
        try:
            if not self.fsru_active:
                return [], []
            H = int(getattr(Param, 'horizon_length', 0) or 0)
            B_len = int(getattr(Param, 'fsru_bucket_hours', 0) or 0)
            if H <= 0 or B_len <= 0:
                return [], []
            B_cnt = (H + B_len - 1) // B_len
            bucket_qty = [0.0] * B_cnt

            D = float(getattr(m, 'demand', 0.0) or 0.0)
            ht1 = int(getattr(m, 'ht1', 0) or 0)
            st = int(getattr(m, 'twl_pick_up', 0) or 0)
            if D <= 0.0 or ht1 <= 0 or st < 0:
                return [], []
            per_hour = D / float(ht1)
            # Map uniform send over [st, st+ht1) into buckets
            for t in range(ht1):
                hour = st + t
                if hour >= H:
                    break
                b = hour // B_len
                if b >= B_cnt:
                    b = B_cnt - 1
                bucket_qty[b] += per_hour

            # Prefix accumulation
            prefix_qty = [0.0] * B_cnt
            acc = 0.0
            for b in range(B_cnt):
                acc += bucket_qty[b]
                prefix_qty[b] = acc
            return bucket_qty, prefix_qty
        except Exception:
            return [], []

    def load_new_column(self, plans):
        if not plans:
            debug_log(logging.INFO, "No new columns to load")
            return []
        k = len(plans)
        names = [f"X{self.val_count + i}" for i in range(k)]
        objs = []; lbs = [0.0] * k; ubs = [1.0] * k
        types = [self.model.variables.type.continuous] * k
        for plan in plans:
            cost = float(get_attribute(plan, 'robust_cost', plan.total_cost))
            objs.append(cost)
        before_vars = self.model.variables.get_num()
        self.model.variables.add(names=names, obj=objs, lb=lbs, ub=ubs, types=types)
        after_vars = self.model.variables.get_num()
        debug_log(logging.INFO, f"Successfully added variables: {after_vars - before_vars}/{k}")
        first_idx = self.val_count
        details = []
        for j, plan in enumerate(plans):
            col = first_idx + j
            for i in range(Param.mission_count):
                val = float(get_attribute(plan, 'if_serve_mission', [0.0] * Param.mission_count)[i])
                if val: self.STs1m[i].add_column(col, val)
            for v in range(Param.vessel_count):
                val = get_attribute(plan, 'if_use_vessel', [0.0] * Param.vessel_count)[v]
                if val: self.STs2v[v].add_column(col, float(val))
            ph = Param.port_count * Param.horizon_length
            if_berthing = get_attribute(plan, 'if_berthing', [0.0] * ph)
            for k2, val in enumerate(if_berthing):
                if val: self.STs3p[k2].add_column(col, float(val))
            for t in range(Param.horizon_length):
                val = get_attribute(plan, 'if_load_berthing', [0.0] * Param.horizon_length)[t]
                if val: self.STs4lb[t].add_column(col, float(val))
            # carbon aggregate equality
            if getattr(self, 'carbon_active', False) and hasattr(plan, 'total_carbon_emission'):
                try:
                    self.ST_carbon.add_column(col, float(plan.total_carbon_emission))
                except Exception:
                    pass

            # ---------- FSRU: add column coefficients for two constraint groups ----------
            if self.fsru_active and (self.ST_fsru_rate or self.ST_fsru_prefix_ub or self.ST_fsru_prefix_lo):
                try:
                    if not plan.fsru_bucket_qty or not plan.fsru_prefix_qty:
                        plan.get_fsru_pres()
                except Exception:
                    plan.get_fsru_pres()

                # Rate buckets: u_{pb}
                if self.ST_fsru_rate and plan.fsru_bucket_qty:
                    nb = min(len(self.ST_fsru_rate), len(plan.fsru_bucket_qty))
                    for b in range(nb):
                        coeff = float(plan.fsru_bucket_qty[b])
                        if coeff != 0.0:
                            self.ST_fsru_rate[b].add_column(col, coeff)

                # Prefix upper bound: ∑_{τ≤b} u_{pτ} (UB group)
                if self.ST_fsru_prefix_ub and plan.fsru_prefix_qty:
                    nb = min(len(self.ST_fsru_prefix_ub), len(plan.fsru_prefix_qty))
                    for b in range(nb):
                        coeff = float(plan.fsru_prefix_qty[b])
                        if coeff != 0.0:
                            self.ST_fsru_prefix_ub[b].add_column(col, coeff)
                # Prefix lower bound: ∑_{τ≤b} u_{pτ} (LO group; if this b has a constraint)
                if self.ST_fsru_prefix_lo and plan.fsru_prefix_qty:
                    nb = min(len(self.ST_fsru_prefix_lo), len(plan.fsru_prefix_qty))
                    for b in range(nb):
                        c = self.ST_fsru_prefix_lo[b]
                        if c is None:
                            continue
                        coeff = float(plan.fsru_prefix_qty[b])
                        if coeff != 0.0:
                            c.add_column(col, coeff)
            # -------------------------------------------------

            self.decision_vals.append(col)
            self.pattern.append(str(plan))
            self.plans.append(plan)
            details.append({'idx': col, 'name': names[j], 'pattern': str(plan), 'plan': plan})
        self.val_count += k
        debug_log(logging.INFO, f"Added {k} columns, total columns={self.val_count}")
        return details

    def load_new_column_incremental(self, plans, iter_num: int | None = None):
        """Add columns incrementally (one plan column at a time) and write LP snapshots per column when enabled.
        Useful for observing model evolution or debugging; keeps the same coefficient-filling logic as the batch version.
        """
        if not plans:
            debug_log(logging.INFO, "No new columns to load (incremental)")
            return []
        details = []
        for plan in plans:
            # Variable definitions
            name = f"X{self.val_count}"
            try:
                cost = float(get_attribute(plan, 'robust_cost', plan.total_cost))
            except Exception:
                cost = float(getattr(plan, 'total_cost', 0.0) or 0.0)
            before_vars = self.model.variables.get_num()
            self.model.variables.add(names=[name], obj=[cost], lb=[0.0], ub=[1.0],
                                     types=[self.model.variables.type.continuous])
            after_vars = self.model.variables.get_num()
            debug_log(logging.INFO, f"[Incremental] Successfully added variables: {after_vars - before_vars}/1 -> {name}")
            col = self.val_count

            # Fill main constraint coefficients (same as batch version)
            for i in range(Param.mission_count):
                val = float(get_attribute(plan, 'if_serve_mission', [0.0] * Param.mission_count)[i])
                if val:
                    self.STs1m[i].add_column(col, val)
            for v in range(Param.vessel_count):
                val = get_attribute(plan, 'if_use_vessel', [0.0] * Param.vessel_count)[v]
                if val:
                    self.STs2v[v].add_column(col, float(val))
            ph = Param.port_count * Param.horizon_length
            if_berthing = get_attribute(plan, 'if_berthing', [0.0] * ph)
            for k2, val in enumerate(if_berthing):
                if val:
                    self.STs3p[k2].add_column(col, float(val))
            for t in range(Param.horizon_length):
                val = get_attribute(plan, 'if_load_berthing', [0.0] * Param.horizon_length)[t]
                if val:
                    self.STs4lb[t].add_column(col, float(val))

            # Carbon aggregate equality
            if getattr(self, 'carbon_active', False) and hasattr(plan, 'total_carbon_emission'):
                try:
                    self.ST_carbon.add_column(col, float(plan.total_carbon_emission))
                except Exception:
                    pass

            # FSRU: two constraint sets
            if self.fsru_active and (self.ST_fsru_rate or self.ST_fsru_prefix_ub or self.ST_fsru_prefix_lo):
                try:
                    # Mission-level: bucket and prefix quantities
                    try:
                        bucket_qty = list(getattr(plan, 'fsru_bucket_qty', []) or [])
                        prefix_qty = list(getattr(plan, 'fsru_prefix_qty', []) or [])
                    except Exception:
                        bucket_qty, prefix_qty = [], []
                    # Fallback: if not precomputed, generate by mission
                    if (not bucket_qty) and (not prefix_qty):
                        try:
                            m = plan.mission
                        except Exception:
                            m = None
                        if m is not None:
                            bq, pq = self._pipe_fsru_vectors_for_mission(m)
                            bucket_qty = bq; prefix_qty = pq
                    # u_{pb}
                    if self.ST_fsru_rate and bucket_qty:
                        nb = min(len(self.ST_fsru_rate), len(bucket_qty))
                        for b in range(nb):
                            coeff = float(bucket_qty[b])
                            if coeff != 0.0:
                                self.ST_fsru_rate[b].add_column(col, coeff)
                    # Sum over tau<=b of u_{p,tau} (UB group)
                    if self.ST_fsru_prefix_ub and prefix_qty:
                        nb = min(len(self.ST_fsru_prefix_ub), len(prefix_qty))
                        for b in range(nb):
                            coeff = float(prefix_qty[b])
                            if coeff != 0.0:
                                self.ST_fsru_prefix_ub[b].add_column(col, coeff)
                    # Sum over tau<=b of u_{p,tau} (LO group; if constraint exists at b)
                    if self.ST_fsru_prefix_lo and prefix_qty:
                        nb = min(len(self.ST_fsru_prefix_lo), len(prefix_qty))
                        for b in range(nb):
                            c = self.ST_fsru_prefix_lo[b]
                            if c is None:
                                continue
                            coeff = float(prefix_qty[b])
                            if coeff != 0.0:
                                c.add_column(col, coeff)
                except Exception as e:
                    debug_log(logging.WARNING, f"[Incremental] Exception when adding FSRU column coefficients: {e}")

            # Maintain lists and counters
            self.decision_vals.append(col)
            self.pattern.append(str(plan))
            self.plans.append(plan)
            details.append({'idx': col, 'name': name, 'pattern': str(plan), 'plan': plan})
            self.val_count += 1

        debug_log(logging.INFO, f"[Incremental] Added {len(plans)} columns in this batch, total columns={self.val_count}")
        return details

    def _force_lp_relaxation(self):
        try:
            n = self.model.variables.get_num()
            if n > 0:
                self.model.variables.set_types([(i, self.model.variables.type.continuous) for i in range(n)])
            self.model.set_problem_type(cplex.Cplex.problem_type.LP)
            self._forced_lp_once = True
            debug_log(logging.INFO, "Forced master problem to LP (variables set to continuous + problem type=LP)")
            if Param.gamma > 0:
                self.model.parameters.simplex.tolerances.feasibility.set(1e-6)
                self.model.parameters.simplex.tolerances.optimality.set(1e-6)
                self.model.parameters.simplex.iterations.set(1000000)
                self.model.parameters.preprocessing.aggregator.set(0)
        except Exception as e:
            debug_log(logging.ERROR, f"Failed to force LP: {e}")

    def _pull_duals(self):
        try:
            duals = self.model.solution.get_dual_values()
        except Exception:
            debug_log(logging.ERROR, "Failed to get duals directly; attempting fallback: force LP then re-solve")
            self._force_lp_relaxation()
            self.model.solve()
            duals = self.model.solution.get_dual_values()
        M, V, P, H = Param.mission_count, Param.vessel_count, Param.port_count, Param.horizon_length
        price1m = [0.0] * M; price2v = [0.0] * V; price3p = [0.0] * (P * H); price4lb = [0.0] * H
        idx = 0
        for i in range(M):
            if idx < len(duals): price1m[i] = duals[idx]; idx += 1
        for v in range(V):
            if idx < len(duals): price2v[v] = duals[idx]; idx += 1
        for k in range(P * H):
            if idx < len(duals): price3p[k] = duals[idx]; idx += 1
        for t in range(H):
            if idx < len(duals): price4lb[t] = duals[idx]; idx += 1
        Param.dp4_missions = price1m; Param.dp4_vessels = price2v
        Param.dp4_ports = price3p; Param.dp4_load_port = price4lb

        # carbon dual φ
        try:
            if getattr(self, 'carbon_active', False):
                if idx < len(duals):
                    Param.dp4_carbon_phi = duals[idx]; idx += 1
                else:
                    Param.dp4_carbon_phi = 0.0
            else:
                Param.dp4_carbon_phi = 0.0
        except Exception:
            Param.dp4_carbon_phi = 0.0

        # FSRU dual extraction
        Param.dp4_fsru_rate = []
        Param.dp4_fsru_prefix = []
        Param.dp4_fsru_prefix_lo = []
        if self.fsru_active:
            if self.ST_fsru_rate:
                B = len(self.ST_fsru_rate)
                psi = [0.0] * B
                for b in range(B):
                    if idx < len(duals): psi[b] = duals[idx]; idx += 1
                Param.dp4_fsru_rate = psi
            if self.ST_fsru_prefix_ub:
                B = len(self.ST_fsru_prefix_ub)
                eta = [0.0] * B
                for b in range(B):
                    if idx < len(duals): eta[b] = duals[idx]; idx += 1
                Param.dp4_fsru_prefix = eta
            if self.ST_fsru_prefix_lo:
                B = len(self.ST_fsru_prefix_lo)
                eta_lo = [0.0] * B
                for b in range(B):
                    c = self.ST_fsru_prefix_lo[b]
                    if c is None:
                        eta_lo[b] = 0.0
                    else:
                        if idx < len(duals): eta_lo[b] = duals[idx]; idx += 1
                Param.dp4_fsru_prefix_lo = eta_lo

    def solve(self, relax_lp: bool | None = None):
        try:
            nvar = self.model.variables.get_num(); ncon = self.model.linear_constraints.get_num()
            debug_log(logging.INFO, f"Model info before solve: variables={nvar}, constraints={ncon}")
        except Exception:
            pass
        # Only force LP relaxation when explicitly requested or currently in LP mode
        try:
            if relax_lp is None:
                relax_flag = bool(getattr(self, 'solve_as_lp', True))
            else:
                relax_flag = bool(relax_lp)
        except Exception:
            relax_flag = True
        if relax_flag:
            self._force_lp_relaxation()
        t0 = time.time()
        try:
            debug_log(logging.INFO, "Solving %s model..." % ("LP" if relax_flag else "MILP/current"))
            self.model.solve()
        except CplexSolverError as e:
            debug_log(logging.ERROR, f"CPLEX solve error: {e}"); raise
        except Exception as e:
            debug_log(logging.ERROR, f"Model solve exception: {e}"); raise
        dt = time.time() - t0; self.solve_time = dt
        # Accumulate LP solve time and call count
        try:
            self.lp_time_total += float(dt)
            self.lp_calls += 1
        except Exception:
            pass
        st_code = self.model.solution.get_status()
        st_str = self.model.solution.get_status_string(st_code)
        debug_log(logging.INFO, f"Model solve finished, status_code: {st_code}, status: {st_str}, time: {dt:.2f}s")
        if self.model.solution.is_primal_feasible():
            obj = self.model.solution.get_objective_value()
            self.objvalues.append(obj)
            try:
                self.val_values = self.model.solution.get_values()
            except Exception:
                self.val_values = []
            debug_log(logging.INFO, f"Current objective value: {obj:.2f}")
        else:
            debug_log(logging.WARNING, "No strictly primal-feasible solution")
        # After each master solve, prepare a snapshot of all variable values
        try:
            it_num = int(getattr(Param, 'cg_iter_count', 0) or 0)
        except Exception:
            it_num = 0
        try:
            var_names = self.model.variables.get_names()
        except Exception:
            var_names = []
        sol_data = {
            'iter': it_num,
            'mode': 'LP' if relax_flag else 'MILP',
            'status_code': int(st_code),
            'status': str(st_str),
            'objective': float(obj) if self.model.solution.is_primal_feasible() else None,
            'solve_time_sec': float(dt),
            'variable_count': len(var_names),
            'column_count': int(getattr(self, 'val_count', 0)),
        }
        if self.model.solution.is_primal_feasible():
            try:
                vals = self.model.solution.get_values()
                sol_data['variables'] = {var_names[i]: float(vals[i]) for i in range(min(len(var_names), len(vals)))}
            except Exception:
                sol_data['variables'] = {}
        else:
            sol_data['variables'] = {}
        
        # Duals are safely readable only under LP
        if relax_flag:
            self._pull_duals()
    def _pricing_one_vessel(self, vessel_id: int, beam_width: int = 0, rp_tol: float = 1e-6) -> List[Plan]:
        debug_log(logging.DEBUG, f"Generating columns for vessel {vessel_id}")
        t0 = time.time()
        tree = ETree()
        if vessel_id < len(Param.vessels):
            tree.vessel = Param.vessels[vessel_id]
        else:
            debug_log(logging.ERROR, f"Unable to get information for vessel {vessel_id}")
            return []
        # Configure DP beam width and threshold (threshold via Param.rp_tol; pass redundantly for API consistency)
        try:
            tree.beam_width = int(beam_width or 0)
            Param.rp_tol = float(rp_tol)
        except Exception:
            pass
        tree.get_root()
        tree.iterate()
        # Accumulate fine‑grained timings and counters
        try:
            self.pricing_gen_time_total += float(getattr(tree, 'time_gen', 0.0) or 0.0)
            self.pricing_dom_time_total += float(getattr(tree, 'time_dom', 0.0) or 0.0)
            self.pricing_dom_compare_self_total += int(getattr(tree, 'dom_comp_self', 0) or 0)
            self.pricing_dom_compare_complete_total += int(getattr(tree, 'dom_comp_against_complete', 0) or 0)
            self.pricing_dom_compare_negative_total += int(getattr(tree, 'dom_comp_against_negative', 0) or 0)
            self.pricing_gen_plans_total += int(getattr(tree, 'generated_plan_nodes', 0) or 0)
            self.pricing_extend_calls += int(getattr(tree, 'extend_calls', 0) or 0)
        except Exception:
            pass
        nodes = [n for n in getattr(tree, 'negative_nodes', []) if n.get_match_string() not in self.tabu_list]
        plans = []
        for node in nodes:
            plan = node.partial_plan
            plan.cal_reduced_price()
            plans.append(plan)
        # Accumulate pricing (DP) time and call count
        try:
            dt_pr = time.time() - t0
            self.pricing_time_total += float(dt_pr)
            self.pricing_calls += 1
        except Exception:
            pass
        return plans

    def get_best_sub_solution(self, beam_width: int = 0, rp_tol: float = 1e-6):
        tmp = []
        try:
            for v in range(Param.vessel_count):
                plans = self._pricing_one_vessel(v, beam_width=beam_width, rp_tol=rp_tol)
                tmp.extend(plans)
            tmp.sort(key=lambda p: float(p.reduced_price))
        except Exception as e:
            debug_log(logging.ERROR, f"Subproblem column generation failed: {e}")
            import traceback; traceback.print_exc()
        return tmp

    def get_best_sub_solution_subset(self, vessel_ids: List[int], beam_width: int = 0, rp_tol: float = 1e-6) -> List[Plan]:
        tmp = []
        try:
            for v in vessel_ids:
                plans = self._pricing_one_vessel(v, beam_width=beam_width, rp_tol=rp_tol)
                tmp.extend(plans)
            tmp.sort(key=lambda p: float(p.reduced_price))
        except Exception as e:
            debug_log(logging.ERROR, f"Subset subproblem column generation failed: {e}")
            import traceback; traceback.print_exc()
        return tmp

    def convert_to_mip(self):
        n = self.model.variables.get_num()
        if n == 0:
            return
        # Switch to MILP problem type
        try:
            self.model.set_problem_type(cplex.Cplex.problem_type.MILP)
        except Exception:
            pass
        # Switch column variables (X*) and mission slack variables (em*) to Binary; keep O_fsru_b[*] and Qpipe_m*_t* continuous
        try:
            names = []
            try:
                names = self.model.variables.get_names()
            except Exception:
                names = []
            to_binary = []
            if names:
                for idx, nm in enumerate(names):
                    s = str(nm)
                    # Set X* and em* to Binary
                    if s.startswith("X") or s.startswith("em"):
                        to_binary.append((idx, self.model.variables.type.binary))
                    # Explicit exclusion: keep O_fsru_b[t] and Qpipe_m{i}_t{t} continuous
                    # Other variables retain original types; not forced to Binary
            if to_binary:
                self.model.variables.set_types(to_binary)
                debug_log(logging.INFO, f"Switched {len(to_binary)} variables (X*, em*) to Binary; kept O_fsru_b and Qpipe continuous")
            # Enter MILP mode: subsequent solve() calls will not force LP relaxation
            self.solve_as_lp = False
        except Exception as e:
            debug_log(logging.ERROR, f"Selective Binary switch failed: {e}")
            # Enter MILP mode: subsequent solve() calls will not force LP relaxation
            self.solve_as_lp = False

    def solve_cg_debug(self, cg_max_rounds: int = 3, sample_check: int = 3, write_lp_each_round: bool = False):
        try:
            self._force_lp_relaxation()
        except Exception:
            pass
        total_added = 0
        for r in range(1, cg_max_rounds + 1):
            debug_log(logging.INFO, f"[CG@Round {r}] Start")
            var_before = self.model.variables.get_num()
            self.solve()
            plans = self.get_best_sub_solution()
            gen_cnt = len(plans) if plans else 0
            debug_log(logging.INFO, f"[CG@Round {r}] Columns generated from duals: {gen_cnt}")
            if not plans: break
            self.load_new_column(plans)
            self.solve()
            var_after = self.model.variables.get_num()
            added = max(0, var_after - var_before); total_added += added
            debug_log(logging.INFO, f"[CG@Round {r}] Columns added to model: {added} (variable count: {var_after})")
            if write_lp_each_round:
                try:
                    self.model.write(f"./cg_round_{r}.lp")
                except Exception as e:
                    debug_log(logging.WARNING, f"[CG@Round {r}] Failed to write LP snapshot: {e}")
            if added == 0: break
        debug_log(logging.INFO, f"[CG] Finished; total columns added: {total_added}.")


class BnBGCTree:
    def __init__(self):
        self._core = BnBGCCore()
        self.opr_type = OptimizeType.MIN
        self.time_limit = 360
        self.bound = float('inf')
        self.bound_node = None

        # --- 5.7 Dynamic vessel–mission grouping (pricing acceleration) ---
        self.grouping_mode = 'all'   # 'all' | 'static' | 'dynamic'
        self.group_size = None        # Number of vessels priced per round (None=|V|)
        self.group_full_every = 0     # Force full pricing every F rounds (0 disables)
        self.group_epoch = 1          # Regroup every E rounds (used for rotation)
        self.group_anchor = 0         # Anchor top‑A vessels with best recent negative reduced prices
        self.group_stall = 2          # Stall if no negative reduced price for S rounds (downgrade)

        # Grouping state and statistics
        self._vessel_score = {}       # v -> best reduced_price in last round (smaller is better; +inf if missing)
        self._vessel_stall = {}       # v -> consecutive stall rounds
        self._rr_ptr = 0              # round‑robin pointer
        self.cg_iter_log = []         # Per‑round stats: priced_vessels / columns_added / LP/pricing_time / objective etc.

    @property
    def core(self):
        return self._core

    def get_root(self):
        self.core.init(self)
        
        # Initialize: treat the initial solve as iteration 0 to ease result file naming
        try:
            Param.cg_iter_count = 0
        except Exception:
            pass
        self.core.solve()
        if self.core.objvalues: self.bound = self.core.objvalues[-1]

    def set_grouping_from_args(self, args):
        # Override grouping configuration from runner args
        self.grouping_mode = getattr(args, 'grouping', 'all') or 'all'
        self.group_size = getattr(args, 'group_size', None)
        self.group_full_every = int(getattr(args, 'group_full_every', 0) or 0)
        self.group_epoch = int(getattr(args, 'group_epoch', 1) or 1)
        self.group_anchor = int(getattr(args, 'group_anchor', 0) or 0)
        self.group_stall = int(getattr(args, 'group_stall', 2) or 2)

    def _select_vessels_for_pricing(self, it: int):
        V = Param.vessel_count
        k = self.group_size if (self.group_size is not None) else V
        if self.grouping_mode == 'all' or k >= V:
            return list(range(V))
        if self.grouping_mode == 'static':
            return list(range(min(k, V)))
        # dynamic
        if self.group_full_every and it % self.group_full_every == 0:
            return list(range(V))

        # Anchor A vessels with the most negative recent reduced prices
        scored = sorted(self._vessel_score.items(), key=lambda kv: kv[1])
        anchor = [v for v, s in scored if s < float('inf')][:max(0, self.group_anchor)]
        rest = [v for v in range(V) if v not in anchor]
        need = max(0, k - len(anchor))
        if need <= 0:
            return anchor[:k]

        # Fill remaining slots using round‑robin from the rest
        chosen = []
        n_rest = len(rest)
        if n_rest:
            start = self._rr_ptr % n_rest
            for i in range(need):
                chosen.append(rest[(start + i) % n_rest])
            self._rr_ptr = (start + need) % n_rest
        return anchor + chosen

    def iterate(self, max_iterations: int = 1000, max_columns_per_iter: int = 8, rp_tol: float = 1e-6):
        debug_log(logging.INFO, "Start branch-and-bound/column generation iteration (LP)")
        t0 = time.time()
        it = 0
        total_lp = 0.0
        total_pr = 0.0
        while True:
            it += 1
            if time.time() - t0 > self.time_limit:
                debug_log(logging.WARNING, f"Reached time limit {self.time_limit}s, stopping")
                break
            if it > max_iterations:
                debug_log(logging.WARNING, f"Reached iteration limit {max_iterations}, stopping")
                break

            # Select vessels to participate in pricing in this round
            sel = self._select_vessels_for_pricing(it)
            t_pr0 = time.time()
            plans = self.core.get_best_sub_solution_subset(sel, beam_width=max_columns_per_iter, rp_tol=rp_tol)
            total_pr += (time.time() - t_pr0)
            
            # Track each vessel's best reduced price for dynamic anchoring/stall
            best_rp_by_v = {}
            for pl in plans:
                vid = pl.vessel.id if pl.vessel else -1
                rp = float(pl.reduced_price)
                if vid not in best_rp_by_v or rp < best_rp_by_v[vid]:
                    best_rp_by_v[vid] = rp

            # Stall counter and score updates
            for v in sel:
                cur_best = best_rp_by_v.get(v, float('inf'))
                if cur_best <= -rp_tol:
                    self._vessel_score[v] = cur_best
                    self._vessel_stall[v] = 0
                else:
                    self._vessel_score.setdefault(v, float('inf'))
                    self._vessel_stall[v] = self._vessel_stall.get(v, 0) + 1
                    # If no negative reduced price for S consecutive rounds: downgrade score to +inf
                    if self._vessel_stall[v] >= self.group_stall:
                        self._vessel_score[v] = float('inf')

            if not plans:
                debug_log(logging.INFO, "Subproblems returned no new columns, converged")
                break

            # Keep only the top columns with significantly negative reduced prices
            plans = [p for p in plans if float(p.reduced_price) < -rp_tol]
            if not plans:
                debug_log(logging.INFO, "No significant negative reduced_price columns remaining, converged")
                break
            plans = plans[:max_columns_per_iter]

            # Add columns and solve
            var_before = self.core.model.variables.get_num()
            if int(getattr(Param, 'cg_snapshot_per_column', 0) or 0):
                # Incremental mode: add columns one by one and write per‑column snapshots
                for p in plans:
                    self.core.load_new_column_incremental([p], iter_num=it)
            else:
                # Batch mode: add all columns at once
                self.core.load_new_column(plans)
            # Set current iteration counter for solution file naming
            try:
                Param.cg_iter_count = it
            except Exception:
                pass
            t_lp0 = time.time()
            self.core.solve()
            lp_dur = time.time() - t_lp0
            total_lp += lp_dur
            var_after = self.core.model.variables.get_num()
            added = max(0, var_after - var_before)

            if self.core.objvalues:
                self.bound = self.core.objvalues[-1]
                debug_log(logging.INFO, f"Iteration {it} complete, best value={self.bound:.6f}, total columns={self.core.val_count}")

            # Record iteration statistics
            try:
                obj = self.core.objvalues[-1] if self.core.objvalues else None
            except Exception:
                obj = None
            self.cg_iter_log.append({
                "iter": it,
                "priced_vessels": len(sel),
                "columns_added": int(added),
                "pricing_time_sec": float(total_pr if it==1 else (time.time()-t_pr0)),  # Estimated pricing time for this round
                "lp_time_sec": float(lp_dur),
                "objective": obj,
                "rp_tol": rp_tol,
                "group_mode": self.grouping_mode
            })
        debug_log(logging.INFO, f"Iteration finished: runs={it}, elapsed={(time.time()-t0):.2f}s, LP={total_lp:.2f}s, pricing={total_pr:.2f}s")


################################################################################
# ===== run_solver CLI (minimal; full runner in standalone run_solver.py) =====
################################################################################

def _parse_float_list(s: Optional[str]) -> Optional[List[float]]:
    if s is None: return None
    s = s.strip()
    if not s: return None
    out = []
    for tok in s.split(','):
        tok = tok.strip()
        if not tok: continue
        out.append(float(tok))
    return out


def _apply_delta_lists_to_args(args):
    """Parse CLI '1,2,3' into lists; if single value, expand to speed_count."""
    spc = max(1, int(Param.speed_count or 1))
    dr1 = _parse_float_list(getattr(args, 'delta_rt1_list', None))
    dr2 = _parse_float_list(getattr(args, 'delta_rt2_list', None))
    if dr1 is not None:
        args.delta_rt1 = dr1 * spc if len(dr1) == 1 else dr1[:spc]
    if dr2 is not None:
        args.delta_rt2 = dr2 * spc if len(dr2) == 1 else dr2[:spc]


def _load_instance(args):
    ok = False
    if getattr(args, 'json', None):
        ok = Param.param_jsoninit(args.json)
    elif getattr(args, 'excel', None):
        ok = Param.param_excelinit(args.excel)
    else:
        raise ValueError("Must provide --json or --excel")
    return ok


def cmd_solve(args):
    ok = _load_instance(args)
    if not ok:
        print("[Warn] Instance load returned False; continuing with current Param data.")

    _apply_delta_lists_to_args(args)
    Plan.param_apply_cli(args)

    # FSRU status hint
    if bool(getattr(Param, 'fsru_active', False)):
        print(f"[FSRU] active=1, bucket={Param.fsru_bucket_hours}h, Rmax={Param.fsru_R_max}, I0={Param.fsru_I0}, Imax={Param.fsru_Imax}, |S|={len(Param.fsru_S)}")
    else:
        print(f"[FSRU] active=0 (to enable, set fsru_* in JSON params)")

    tree = BnBGCTree()
    tree.time_limit = args.time_limit
    tree.get_root()
    # After first build and solve, write LP snapshot to current directory
    try:
        tree.core.model.write('./model.lp')
        debug_log(logging.INFO, "Wrote LP snapshot at ./model.lp in cmd_solve")
    except Exception as e:
        debug_log(logging.WARNING, f"Failed to write LP snapshot: {e}")
    tree.iterate(max_iterations=args.max_iters, max_columns_per_iter=args.max_cols, rp_tol=args.rp_tol)

    result = {
        "status": "OK",
        "best_bound": tree.bound,
        "time_limit": args.time_limit,
        "max_iters": args.max_iters,
        "max_cols": args.max_cols,
        "rp_tol": args.rp_tol,
        "gamma": Param.gamma,
        "gamma_sea": Param.gamma_sea,
        "gamma_port": Param.gamma_port,
        "use_robust_charter": Param.use_robust_charter,
        "solve_time": tree.core.solve_time,
        "n_columns": tree.core.val_count,
        # FSRU echo
        "fsru": {
            "active": int(getattr(Param, "fsru_active", 0)),
            "bucket_hours": getattr(Param, "fsru_bucket_hours", 0),
            "R_max": getattr(Param, "fsru_R_max", 0.0),
            "I0": getattr(Param, "fsru_I0", 0.0),
            "Imax": getattr(Param, "fsru_Imax", float('inf')),
            "S_size": len(getattr(Param, "fsru_S", []) or [])
        },
        # Grouping echo (if loaded from JSON)
        "grouping": {
            "mode": getattr(Param, "group_mode", "none"),
            "k": getattr(Param, "group_size", 0),
            "full_every": getattr(Param, "group_full_every", 0),
            "stall": getattr(Param, "group_stall", 0),
            "anchor": getattr(Param, "group_anchor", 0),
            "epoch": getattr(Param, "group_epoch", 0),
        }
    }

    if args.save:
        os.makedirs(os.path.dirname(os.path.abspath(args.save)) or ".", exist_ok=True)
        with open(args.save, 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"[Result] Saved to {args.save}")
    else:
        print(result)


def cmd_pool(args):
    ok = _load_instance(args)
    if not ok:
        print("[Warn] Instance load returned False; continuing with current Param data.")

    _apply_delta_lists_to_args(args)
    Plan.param_apply_cli(args)

    print(f"Instance: |I|={Param.mission_count}, |V|={Param.vessel_count}, |P|={Param.port_count}, "
          f"H={Param.horizon_length}, SpeedCount={Param.speed_count}")

    seeds = make_seed_columns(verbose=not args.no_verbose)
    if not args.no_verbose:
        print(f"Seeds = {len(seeds)}")

    extra = greedy_extend(seeds, max_len=args.max_len, top_per_vessel=args.top_per_vessel, verbose=not args.no_verbose)
    whole = finalize_and_dedupe(seeds + extra, verbose=not args.no_verbose)

    n = write_pool_outputs(whole, args)
    print(f"[RRE‑Pool] written: {n} columns -> {args.out_json}" + (f" & {args.out_csv}" if args.out_csv else ""))


def cmd_cg_debug(args):
    ok = _load_instance(args)
    if not ok:
        print("[Warn] Instance load returned False; continuing with current Param data.")

    _apply_delta_lists_to_args(args)
    Plan.param_apply_cli(args)

    core = BnBGCCore()
    core.init()
    # Annotate instance source and parameters for this debug run to distinguish logs
    try:
        src = getattr(args, 'json', None) or getattr(args, 'excel', None)
        debug_log(logging.INFO, f"[CG-DBG] instance={src} rounds={getattr(args,'rounds',None)} samples={getattr(args,'samples',None)} write_lp={bool(getattr(args,'write_lp',False))}")
    except Exception:
        pass
    core.solve_cg_debug(cg_max_rounds=args.rounds, sample_check=args.samples, write_lp_each_round=args.write_lp)


def _speed_tier_and_label(s: int, spc: int):
    try:
        spc = int(spc) if spc is not None else 3
        s = int(s)
    except Exception:
        spc = 3; s = 0
    if spc <= 1:
        return ("medium", "medium")
    denom = float(spc - 1) if spc > 1 else 1.0
    r = max(0.0, min(1.0, s / denom))
    # Legacy: index-based mapping (kept for fallback)
    if r <= 1.0 / 3.0:
        return ("low", "low")
    elif r <= 2.0 / 3.0:
        return ("medium", "medium")
    else:
        return ("high", "high")

def _speed_tier_and_label_from_durations(s: int, durations: List[Union[int, float]]):
    """
    Map speed labels by stage durations: shorter → faster.
    - Input: selected speed index `s` and stage durations list `durations` (length = speed_count).
    - Sort durations ascending to map original indices to "speed rankings"; smaller rank → faster speed.
    - Use tertile thresholds (1/3, 2/3) to map into "high"/"medium"/"low" labels.
    """
    try:
        s = int(s)
        if durations is None:
            return ("medium", "medium")
        spc = len(durations)
        if spc <= 1:
            return ("medium", "medium")
        pairs = []
        for i, d in enumerate(durations):
            try:
                dd = float(d)
            except Exception:
                dd = float('inf')
            pairs.append((dd, i))
        pairs.sort(key=lambda x: x[0])
        # Original index → rank (0 fastest, spc−1 slowest)
        rank_map = {idx: rank for rank, (_, idx) in enumerate(pairs)}
        rank = int(rank_map.get(s, 0))
        denom = float(spc - 1) if spc > 1 else 1.0
        r = max(0.0, min(1.0, rank / denom))
        if r <= 1.0 / 3.0:
            return ("high", "high")
        elif r <= 2.0 / 3.0:
            return ("medium", "medium")
        else:
            return ("low", "low")
    except Exception:
        return ("medium", "medium")


def _build_schedules(tree, eps: float = 1e-6):
    """Build vessel timelines and stage details based on the master solution.
    Only construct schedules from column variables `X*`, ignoring continuous variables
    such as `O_fsru_b`, `Qpipe`, `zC`, `em`, etc., to avoid mis-exporting non-column variables.
    """
    try:
        decision_vals = getattr(tree.core, "decision_vals", []) or []
        pattern = getattr(tree.core, "pattern", []) or []
        plans = getattr(tree.core, "plans", []) or []
        val_values = getattr(tree.core, "val_values", []) or []

        # Variable names (to identify `X*` column variables)
        var_names = []
        try:
            var_names = tree.core.model.variables.get_names()
        except Exception:
            var_names = []

        schedules = []
        plan_ptr = 0

        def _as_float(x, default=0.0):
            try:
                return float(x)
            except Exception:
                return default

        carbon_price = _as_float(getattr(Param, "carbon_price", 0.0), 0.0)

        for pos, var_index in enumerate(decision_vals):
            tag = pattern[pos] if pos < len(pattern) else ""

            # Process only `X*` column variables; ignore non-column vars such as `em`, `zC`, `O_fsru_b`, `Qpipe`
            var_name = None
            if isinstance(var_index, int) and var_index >= 0 and var_index < len(var_names):
                try:
                    var_name = str(var_names[var_index])
                except Exception:
                    var_name = None

            if not var_name or not var_name.startswith("X"):
                # Explicitly ignore tags starting with `em` (compatibility with older logic)
                if str(tag).startswith("em"):
                    continue
                # Ignore other non-`X*` variables as well; do not advance `plan_ptr`
                continue

            if plan_ptr >= len(plans):
                break

            plan = plans[plan_ptr]
            plan_ptr += 1

            x = 0.0
            if isinstance(var_index, int) and var_index >= 0:
                if var_index < len(val_values):
                    x = _as_float(val_values[var_index], 0.0)

            if x <= eps:
                continue

            vessel = getattr(plan, "vessel", None)
            if vessel is None:
                continue

            rent_day = _as_float(getattr(vessel, "rent_day", 0.0), 0.0)

            # Vessel basic information
            vtype_code = getattr(vessel, "vt", 0)
            vessel_type = "rent" if vtype_code == 1 else "own"
            start_time = getattr(vessel, "start_time", 0)
            before_rent_ideal = getattr(plan, "before_rent_ideal", 0)
            charter_start = _as_float(start_time + before_rent_ideal, start_time)

            # Construct stage times per mission in sequence
            t = charter_start
            missions = []

            serve_order = getattr(plan, "serve_order", []) or []
            pickup_wait = getattr(plan, "pickup_wait", []) or []
            deliver_wait = getattr(plan, "deliver_wait", []) or []
            speed_choice1 = getattr(plan, "speed_choice1", []) or []
            speed_choice2 = getattr(plan, "speed_choice2", []) or []

            for i, m in enumerate(serve_order):
                pw = int(pickup_wait[i]) if i < len(pickup_wait) else 0
                dw = int(deliver_wait[i]) if i < len(deliver_wait) else 0
                ht1 = int(getattr(m, "ht1", 0))
                ht2 = int(getattr(m, "ht2", 0))
                s1 = int(speed_choice1[i]) if i < len(speed_choice1) else 0
                s2 = int(speed_choice2[i]) if i < len(speed_choice2) else 0
                rt1_list = list(getattr(m, "rt1", []))
                rt2_list = list(getattr(m, "rt2", []))
                t1 = int(rt1_list[s1]) if s1 < len(rt1_list) else 0
                t2 = int(rt2_list[s2]) if s2 < len(rt2_list) else 0

                speedrent = list(getattr(vessel, "speedrent", []))
                speed_carbon = list(getattr(vessel, "speed_carbon", []))
                cost_rate1 = _as_float(speedrent[s1], 0.0) if s1 < len(speedrent) else 0.0
                cost_rate2 = _as_float(speedrent[s2], 0.0) if s2 < len(speedrent) else 0.0
                em_rate1 = _as_float(speed_carbon[s1], 0.0) if s1 < len(speed_carbon) else 0.0
                em_rate2 = _as_float(speed_carbon[s2], 0.0) if s2 < len(speed_carbon) else 0.0

                stages = []
                if pw > 0:
                    stages.append({
                        "type": "load_wait",
                        "start": t,
                        "end": t + pw,
                        "duration": pw,
                        "stage_cost_rent": rent_day * _as_float(pw, 0.0),
                        "stage_cost_ops": 0.0,
                        "stage_cost_carbon": 0.0,
                        "stage_cost_total": rent_day * _as_float(pw, 0.0)
                    })
                t += pw

                stages.append({
                    "type": "load_op",
                    "start": t,
                    "end": t + ht1,
                    "duration": ht1,
                    "stage_cost_rent": rent_day * _as_float(ht1, 0.0),
                    "stage_cost_ops": 0.0,
                    "stage_cost_carbon": 0.0,
                    "stage_cost_total": rent_day * _as_float(ht1, 0.0)
                })
                t += ht1

                sail_cost1 = cost_rate1 * _as_float(t1, 0.0)
                sail_em1 = em_rate1 * _as_float(t1, 0.0)
                tier1, label1 = _speed_tier_and_label_from_durations(s1, rt1_list)
                stages.append({
                    "type": "sail_to_unload",
                    "start": t, "end": t + t1, "duration": t1,
                    "speed_index": s1, "speed_tier": tier1, "speed_label": label1,
                    "sailing_cost": sail_cost1, "sailing_emission": sail_em1,
                    "sailing_carbon_cost": sail_em1 * carbon_price,
                    "stage_cost_rent": rent_day * _as_float(t1, 0.0),
                    "stage_cost_ops": sail_cost1,
                    "stage_cost_carbon": sail_em1 * carbon_price,
                    "stage_cost_total": sail_cost1 + (sail_em1 * carbon_price)+rent_day * _as_float(t1, 0.0)
                })
                t += t1

                if dw > 0:
                    stages.append({
                        "type": "wait_unload",
                        "start": t,
                        "end": t + dw,
                        "duration": dw,
                        "stage_cost_rent": rent_day * _as_float(dw, 0.0),
                        "stage_cost_ops": 0.0,
                        "stage_cost_carbon": 0.0,
                        "stage_cost_total": rent_day * _as_float(dw, 0.0)
                    })
                t += dw

                stages.append({
                    "type": "unload_op",
                    "start": t,
                    "end": t + ht2,
                    "duration": ht2,
                    "stage_cost_rent": rent_day * _as_float(ht2, 0.0),
                    "stage_cost_ops": 0.0,
                    "stage_cost_carbon": 0.0,
                    "stage_cost_total": rent_day * _as_float(ht2, 0.0)
                })
                t += ht2

                sail_cost2 = cost_rate2 * _as_float(t2, 0.0)
                sail_em2 = em_rate2 * _as_float(t2, 0.0)
                tier2, label2 = _speed_tier_and_label_from_durations(s2, rt2_list)
                stages.append({
                    "type": "sail_return",
                    "start": t, "end": t + t2, "duration": t2,
                    "speed_index": s2, "speed_tier": tier2, "speed_label": label2,
                    "sailing_cost": sail_cost2, "sailing_emission": sail_em2,
                    "sailing_carbon_cost": sail_em2 * carbon_price,
                    "stage_cost_rent": rent_day * _as_float(t2, 0.0),
                    "stage_cost_ops": sail_cost2,
                    "stage_cost_carbon": sail_em2 * carbon_price,
                    "stage_cost_total": sail_cost2 + (sail_em2 * carbon_price)+ rent_day * _as_float(t2, 0.0)
                })
                t += t2

                missions.append({
                    "mission_id": getattr(m, "id", None),
                    "unload_port_id": getattr(m, "unload_port_id", None),
                    "stages": stages
                })

            schedule = {
                "x": _as_float(x, 0.0),
                "vessel": {
                    "id": getattr(vessel, "id", None),
                    "name": getattr(vessel, "name", None),
                    "type": vessel_type,
                    "start_time": start_time,
                    "charter_start_time": charter_start,
                    "rent_day": rent_day
                },
                "missions": missions,
                "summary": {
                    "total_cost": _as_float(getattr(plan, "total_cost", None), None),
                    "total_emission": _as_float(getattr(plan, "total_carbon_emission", None), None),
                    "total_carbon_cost": _as_float(getattr(plan, "total_carbon_cost", None), None)
                }
            }

            try:
                rob = plan.get_robust_info()
                if rob is not None:
                    schedule["robust"] = rob
            except Exception:
                pass

            schedules.append(schedule)

        return schedules
    except Exception:
        return []


def main():
    p = argparse.ArgumentParser("run_solver (Unified Solver Core)")
    sub = p.add_subparsers(dest="cmd", required=True)

    # Common parameters
    def add_common_io(ap):
        ap.add_argument('--carbon-piecewise', action='store_true', help='Use piecewise carbon pricing over horizon')
        ap.add_argument('--tau', help='Carbon price tiers τ_s, comma-separated, e.g. 150,170,300')
        ap.add_argument('--delta', help='Carbon price caps Δ_s (block width), comma-separated, e.g. 100,200,inf')
        ap.add_argument("--json", help="Load instance from JSON")
        ap.add_argument("--excel", help="Load instance from Excel")
        ap.add_argument("--gamma", type=float, default=0.0)
        ap.add_argument("--gamma-sea", dest="gamma_sea", type=float, default=0.0)
        ap.add_argument("--gamma-port", dest="gamma_port", type=float, default=0.0)
        ap.add_argument("--delta-ht1", dest="delta_ht1", type=float, default=None)
        ap.add_argument("--delta-ht2", dest="delta_ht2", type=float, default=None)
        ap.add_argument("--delta-rt1", dest="delta_rt1_list", help="Sea leg 1 uncertainty, comma-separated")
        ap.add_argument("--delta-rt2", dest="delta_rt2_list", help="Sea leg 2 uncertainty, comma-separated")
        ap.add_argument("--use-robust-charter", action="store_true")
        ap.add_argument("--rp-tol", dest="rp_tol", type=float, default=1e-6, help="Negative tolerance for reduced price")

        # Optional: set grouping parameters here (recommended to configure in standalone run_solver.py)
        ap.add_argument("--grouping", choices=["none", "static", "dynamic"], default=None, help="Task grouping mode")
        ap.add_argument("--group-size", type=int, default=None, help="Top‑k tasks per vessel")
        ap.add_argument("--group-full-every", type=int, default=None, help="Force full pricing every q iter")
        ap.add_argument("--group-stall", type=int, default=None, help="Stall s iter → force full next")
        ap.add_argument("--group-epoch", type=int, default=None, help="Early epoch (optional)")
        ap.add_argument("--group-anchor", type=int, default=None, help="Always include top‑urgent anchors")

    # solve
    ap_solve = sub.add_parser("solve", help="Column generation solver (LP convergence)")
    add_common_io(ap_solve)
    ap_solve.add_argument("--time-limit", type=int, default=1800)
    ap_solve.add_argument("--max-iters", type=int, default=1000)
    ap_solve.add_argument("--max-cols", type=int, default=8)
    ap_solve.add_argument("--save", help="Save results to a JSON file")
    ap_solve.set_defaults(func=cmd_solve)

    # pool
    ap_pool = sub.add_parser("pool", help="Dual-free column pool generation (JSON/CSV)")
    add_common_io(ap_pool)
    ap_pool.add_argument("--max-len", type=int, default=4)
    ap_pool.add_argument("--top-per-vessel", type=int, default=50)
    ap_pool.add_argument("--out-json", default="./pool.json")
    ap_pool.add_argument("--out-csv", default="./pool.csv")
    ap_pool.add_argument("--no-verbose", action="store_true")
    ap_pool.set_defaults(func=cmd_pool)

    # cg-debug
    ap_dbg = sub.add_parser("cg-debug", help="Column generation debug mode (few rounds; check duals/coefficients)")
    add_common_io(ap_dbg)
    ap_dbg.add_argument("--rounds", type=int, default=3)
    ap_dbg.add_argument("--samples", type=int, default=3)
    ap_dbg.add_argument("--write-lp", action="store_true")
    ap_dbg.set_defaults(func=cmd_cg_debug)

    args = p.parse_args()

    # If grouping parameters are passed via this CLI, write into Param (otherwise follow JSON or external runner)
    if getattr(args, "grouping", None) is not None:
        Param.group_mode = args.grouping
    if getattr(args, "group_size", None) is not None:
        Param.group_size = int(args.group_size)
    if getattr(args, "group_full_every", None) is not None:
        Param.group_full_every = int(args.group_full_every)
    if getattr(args, "group_stall", None) is not None:
        Param.group_stall = int(args.group_stall)
    if getattr(args, "group_epoch", None) is not None:
        Param.group_epoch = int(args.group_epoch)
    if getattr(args, "group_anchor", None) is not None:
        Param.group_anchor = int(args.group_anchor)

    args.func(args)


if __name__ == "__main__":
    main()
