"""Prefill/Decode disaggregation and coherent-cluster Token Factory economics.

All model outputs are strictly ``SIMULATED`` analytical estimates. Capacity counts
only inside a qualified single-site coherent fabric; cross-site pools, over-cap
clusters, and fabrics violating scale-up, scale-out, or KV-transfer budgets are
explicitly refused without returning non-finite values.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import re
import sys
from dataclasses import dataclass, fields
from datetime import date
from typing import Any

SCHEMA_VERSION = "dimaggi.pd_disaggregation.v1"
OUTPUT_EVIDENCE_CLASS = "SIMULATED"
ALLOWED_EVIDENCE_CLASSES = frozenset({"EXTERNAL", "ASSUMPTION", "SIMULATED", "EMULATED-MEASURED"})
ALLOWED_KV_PROTOCOLS = frozenset({"rdma_nvlink_ib", "roce_rdma", "ethernet_tcp"})
ALLOWED_MODES = frozenset({"colocated_monolithic", "intra_site_disaggregated_pd", "naive_raw_gpu_pool"})
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_PROTOCOL_SPECS: dict[str, dict[str, float]] = {
    "rdma_nvlink_ib": {"efficiency": 0.85, "overhead_ms": 0.8},
    "roce_rdma": {"efficiency": 0.72, "overhead_ms": 2.5},
    "ethernet_tcp": {"efficiency": 0.35, "overhead_ms": 18.0},
}
_MODEL_CONSTANTS: dict[str, float] = {
    "hbm_roofline_efficiency": 0.72,
    "tp_allreduce_coeff": 0.04,
    "reference_scale_up_bw_gbps_unidir": 3600.0,
    "disagg_ttft_p99_multiplier": 1.35,
    "disagg_tpot_p99_multiplier": 1.25,
    "coloc_ttft_interference_weight": 0.80,
    "coloc_efficiency_interference_weight": 0.65,
    "naive_throughput_factor": 0.75,
    "naive_tail_latency_multiplier": 1.25,
}
_FABRIC_DATED_BOUNDS: dict[str, tuple[float, float]] = {
    "scale_up_bw_gbps_unidir": (1.0, 1e6),
    "scale_out_bw_gbps": (1.0, 1e6),
    "scale_out_oversubscription": (1.0, 64.0),
    "hbm_bw_tbps_per_accel": (0.05, 100.0),
}
_WORKLOAD_INT_BOUNDS: dict[str, tuple[int, int]] = {
    "prompt_tokens": (1, 10_000_000),
    "output_tokens": (1, 1_000_000),
    "kv_bytes_per_token": (1, 100_000_000),
    "tensor_parallel": (1, 1024),
    "min_scale_up_domain_size": (1, 1_000_000),
    "target_concurrency_per_decode_replica": (1, 100_000),
}
_WORKLOAD_FLOAT_BOUNDS: dict[str, tuple[float, float]] = {
    "ttft_slo_ms": (1.0, 600_000.0),
    "tpot_slo_ms": (0.5, 60_000.0),
    "prefill_fraction": (1e-6, 1.0 - 1e-6),
    "hourly_cost_per_accelerator_usd": (1e-4, 1e6),
    "horizon_hours": (1e-3, 87_600.0),
    "min_scale_up_bw_gbps_unidir": (1.0, 1e6),
    "min_scale_out_bw_gbps": (1.0, 1e6),
    "max_oversubscription": (1.0, 64.0),
    "model_active_params_billions": (0.1, 10_000.0),
    "bytes_per_param": (0.5, 8.0),
    "prefill_tokens_per_sec_per_accel": (1.0, 1e7),
    "max_kv_fabric_utilization": (0.05, 0.99),
}


def _validate_bool(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{name} must be a strict bool, got {type(value).__name__}")
    return value


def _validate_nonempty_str(value: Any, name: str) -> str:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _validate_int(value: Any, name: str, *, min_value: int = 1, max_value: int = 10_000_000) -> int:
    if type(value) is not int:
        raise ValueError(f"{name} must be a strict int, got {type(value).__name__}")
    if value < min_value or value > max_value:
        raise ValueError(f"{name} must be in [{min_value}, {max_value}], got {value}")
    return value


def _validate_finite_float(value: Any, name: str, *, min_value: float, max_value: float) -> float:
    if type(value) is bool or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite real number, got {type(value).__name__}")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{name} must be finite, got {value!r}")
    if num != 0.0 and abs(num) < sys.float_info.min:
        raise ValueError(f"{name} is subnormal/underflow: {value!r}")
    if num < min_value or num > max_value:
        raise ValueError(f"{name} must be in [{min_value}, {max_value}], got {num!r}")
    return num


def parse_canonical_iso_date(value: Any, name: str) -> date:
    """Parse a strict canonical YYYY-MM-DD calendar date."""
    if type(value) is not str or not _ISO_DATE_RE.fullmatch(value):
        raise ValueError(f"{name} must be a canonical YYYY-MM-DD date string, got {value!r}")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{name} is not a valid calendar date: {value!r}") from exc


@dataclass(frozen=True)
class DatedParameter:
    """A dated, source-attributed parameter with explicit evidence classification."""

    value: float | int | str
    source: str
    as_of: str
    evidence_class: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "source", _validate_nonempty_str(self.source, "source"))
        parse_canonical_iso_date(self.as_of, "as_of")
        if type(self.evidence_class) is not str or self.evidence_class not in ALLOWED_EVIDENCE_CLASSES:
            raise ValueError(f"evidence_class must be in {sorted(ALLOWED_EVIDENCE_CLASSES)}")
        val = self.value
        if type(val) is bool or val is None:
            raise ValueError("DatedParameter.value cannot be bool or None")
        if isinstance(val, (int, float)):
            num = _validate_finite_float(val, "DatedParameter.value", min_value=-1e15, max_value=1e15)
            if type(val) is float:
                object.__setattr__(self, "value", num)
        elif type(val) is str:
            object.__setattr__(self, "value", _validate_nonempty_str(val, "DatedParameter.value"))
        else:
            raise ValueError(f"Unsupported DatedParameter.value type: {type(val).__name__}")

    def as_of_date(self) -> date:
        return parse_canonical_iso_date(self.as_of, "as_of")

    def to_dict(self) -> dict[str, Any]:
        return {"value": self.value, "source": self.source, "as_of": self.as_of, "evidence_class": self.evidence_class}


def validate_dated_parameter(
    param: Any,
    *,
    name: str,
    reference_date: date,
    clock_date: date,
    max_age_days: int = 365,
    allow_retrospective_assumptions: bool = False,
) -> bool:
    """Validate parameter freshness, future-date guard, and retrospective policy."""
    if not isinstance(param, DatedParameter):
        raise ValueError(f"{name} must be a DatedParameter")
    _validate_int(max_age_days, "max_age_days", min_value=1, max_value=3650)
    _validate_bool(allow_retrospective_assumptions, "allow_retrospective_assumptions")
    param_date = param.as_of_date()
    if param_date > clock_date:
        raise ValueError(f"{name}.as_of ({param.as_of}) is in the future vs clock_date ({clock_date.isoformat()})")
    if param_date > reference_date:
        if not allow_retrospective_assumptions:
            raise ValueError(
                f"{name}.as_of ({param.as_of}) is newer than reference_date ({reference_date.isoformat()}); "
                "pass allow_retrospective_assumptions=True to allow"
            )
        return True
    age_days = (reference_date - param_date).days
    if age_days > max_age_days:
        raise ValueError(f"{name}.as_of ({param.as_of}) is stale by {age_days} days (max_age_days={max_age_days})")
    return False


@dataclass(frozen=True)
class CoherentServingFabric:
    """Coherent serving cluster fabric specification with dated parameters."""

    fabric_id: str
    single_coherent_site: bool
    accelerators: int
    max_accelerators_per_fabric: int
    scale_up_domain_size: int
    failure_domains: tuple[str, ...]
    scale_up_bw_gbps_unidir: DatedParameter
    scale_out_bw_gbps: DatedParameter
    scale_out_oversubscription: DatedParameter
    hbm_bw_tbps_per_accel: DatedParameter
    kv_transfer_protocol: DatedParameter

    def __post_init__(self) -> None:
        object.__setattr__(self, "fabric_id", _validate_nonempty_str(self.fabric_id, "fabric_id"))
        _validate_bool(self.single_coherent_site, "single_coherent_site")
        for attr in ("accelerators", "max_accelerators_per_fabric", "scale_up_domain_size"):
            _validate_int(getattr(self, attr), attr, min_value=1, max_value=1_000_000)
        if self.scale_up_domain_size > self.max_accelerators_per_fabric:
            raise ValueError("scale_up_domain_size cannot exceed max_accelerators_per_fabric")
        if type(self.failure_domains) is not tuple or not self.failure_domains:
            raise ValueError("failure_domains must be a non-empty tuple of non-empty strings")
        cleaned, seen = [], set()
        for idx, item in enumerate(self.failure_domains):
            dom = _validate_nonempty_str(item, f"failure_domains[{idx}]")
            if dom in seen:
                raise ValueError(f"Duplicate failure_domain: {dom!r}")
            seen.add(dom)
            cleaned.append(dom)
        object.__setattr__(self, "failure_domains", tuple(cleaned))
        for attr, (lo, hi) in _FABRIC_DATED_BOUNDS.items():
            param = getattr(self, attr)
            if not isinstance(param, DatedParameter):
                raise ValueError(f"{attr} must be a DatedParameter")
            _validate_finite_float(param.value, attr, min_value=lo, max_value=hi)
        if not isinstance(self.kv_transfer_protocol, DatedParameter):
            raise ValueError("kv_transfer_protocol must be a DatedParameter")
        if type(self.kv_transfer_protocol.value) is not str or self.kv_transfer_protocol.value not in ALLOWED_KV_PROTOCOLS:
            raise ValueError(f"kv_transfer_protocol.value must be in {sorted(ALLOWED_KV_PROTOCOLS)}")

    def dated_parameters(self) -> dict[str, DatedParameter]:
        return {name: getattr(self, name) for name in (*_FABRIC_DATED_BOUNDS, "kv_transfer_protocol")}

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "fabric_id": self.fabric_id,
            "single_coherent_site": self.single_coherent_site,
            "accelerators": self.accelerators,
            "max_accelerators_per_fabric": self.max_accelerators_per_fabric,
            "scale_up_domain_size": self.scale_up_domain_size,
            "failure_domains": list(self.failure_domains),
        }
        for name, param in self.dated_parameters().items():
            out[name] = param.to_dict()
        return out


@dataclass(frozen=True)
class ServingWorkloadSpec:
    """Serving workload, SLO targets, cost parameters, and fabric requirements."""

    workload_id: str
    prompt_tokens: int
    output_tokens: int
    kv_bytes_per_token: int
    ttft_slo_ms: float
    tpot_slo_ms: float
    tensor_parallel: int
    prefill_fraction: float
    enable_disaggregation: bool
    hourly_cost_per_accelerator_usd: float
    horizon_hours: float
    min_scale_up_domain_size: int
    min_scale_up_bw_gbps_unidir: float
    min_scale_out_bw_gbps: float
    max_oversubscription: float
    model_active_params_billions: float = 70.0
    bytes_per_param: float = 2.0
    prefill_tokens_per_sec_per_accel: float = 6500.0
    target_concurrency_per_decode_replica: int = 32
    max_kv_fabric_utilization: float = 0.80

    def __post_init__(self) -> None:
        object.__setattr__(self, "workload_id", _validate_nonempty_str(self.workload_id, "workload_id"))
        _validate_bool(self.enable_disaggregation, "enable_disaggregation")
        for attr, (lo, hi) in _WORKLOAD_INT_BOUNDS.items():
            _validate_int(getattr(self, attr), attr, min_value=lo, max_value=hi)
        for attr, (lo, hi) in _WORKLOAD_FLOAT_BOUNDS.items():
            object.__setattr__(self, attr, _validate_finite_float(getattr(self, attr), attr, min_value=lo, max_value=hi))

    def to_dict(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


@dataclass(frozen=True)
class FabricQualificationResult:
    """Result of the coherent-cluster and intra-site serving qualification gate."""

    coherent_fabric_qualified: bool
    refusal_reasons: tuple[str, ...]
    retrospective_parameters: tuple[str, ...]
    effective_scale_out_bw_gbps_per_accel: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "coherent_fabric_qualified": self.coherent_fabric_qualified,
            "refusal_reasons": list(self.refusal_reasons),
            "retrospective_parameters": list(self.retrospective_parameters),
            "effective_scale_out_bw_gbps_per_accel": round(self.effective_scale_out_bw_gbps_per_accel, 6),
        }


def _resolve_dates(reference_date: str, clock_date: str) -> tuple[date, date]:
    ref_d = parse_canonical_iso_date(reference_date, "reference_date")
    clk_d = parse_canonical_iso_date(clock_date, "clock_date")
    if ref_d > clk_d:
        raise ValueError(f"reference_date ({reference_date}) cannot exceed clock_date ({clock_date})")
    return ref_d, clk_d


def _compute_input_digest(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def qualify_serving_fabric(
    fabric: CoherentServingFabric,
    workload: ServingWorkloadSpec,
    *,
    mode: str = "intra_site_disaggregated_pd",
    reference_date: str,
    clock_date: str,
    max_age_days: int = 365,
    allow_retrospective_assumptions: bool = False,
) -> FabricQualificationResult:
    """Qualify a coherent serving fabric against workload and freshness constraints."""
    if not isinstance(fabric, CoherentServingFabric):
        raise ValueError("fabric must be a CoherentServingFabric")
    if not isinstance(workload, ServingWorkloadSpec):
        raise ValueError("workload must be a ServingWorkloadSpec")
    if type(mode) is not str or mode not in ALLOWED_MODES:
        raise ValueError(f"mode must be one of {sorted(ALLOWED_MODES)}, got {mode!r}")

    ref_d, clk_d = _resolve_dates(reference_date, clock_date)
    retrospective = [
        name
        for name, param in fabric.dated_parameters().items()
        if validate_dated_parameter(
            param, name=name, reference_date=ref_d, clock_date=clk_d,
            max_age_days=max_age_days, allow_retrospective_assumptions=allow_retrospective_assumptions,
        )
    ]

    refusals: list[str] = []
    if not fabric.single_coherent_site:
        refusals.append("cross_site_disaggregation_refused: multi-site inventory is not a single coherent fabric")
    if fabric.accelerators > fabric.max_accelerators_per_fabric:
        refusals.append(
            f"over_cap: accelerators ({fabric.accelerators}) exceed max_accelerators_per_fabric ({fabric.max_accelerators_per_fabric})"
        )
    if workload.tensor_parallel > fabric.scale_up_domain_size:
        refusals.append(
            f"tensor_parallel_exceeds_scale_up_domain: tp={workload.tensor_parallel} > domain={fabric.scale_up_domain_size}"
        )
    if fabric.accelerators < workload.tensor_parallel:
        refusals.append(f"insufficient_accelerators_for_tp: accelerators={fabric.accelerators} < tp={workload.tensor_parallel}")
    elif fabric.accelerators % workload.tensor_parallel != 0:
        refusals.append(
            f"accelerators_not_divisible_by_tp: accelerators={fabric.accelerators} not divisible by tp={workload.tensor_parallel}"
        )
    if fabric.scale_up_domain_size < workload.min_scale_up_domain_size:
        refusals.append(f"scale_up_domain_below_minimum: {fabric.scale_up_domain_size} < {workload.min_scale_up_domain_size}")

    su_bw = float(fabric.scale_up_bw_gbps_unidir.value)
    so_bw = float(fabric.scale_out_bw_gbps.value)
    oversub = float(fabric.scale_out_oversubscription.value)
    if su_bw < workload.min_scale_up_bw_gbps_unidir:
        refusals.append(f"scale_up_bw_below_minimum: {su_bw} Gbps < {workload.min_scale_up_bw_gbps_unidir} Gbps")
    if so_bw < workload.min_scale_out_bw_gbps:
        refusals.append(f"scale_out_bw_below_minimum: {so_bw} Gbps < {workload.min_scale_out_bw_gbps} Gbps")
    if oversub > workload.max_oversubscription:
        refusals.append(f"scale_out_oversubscription_exceeded: {oversub}:1 > {workload.max_oversubscription}:1")

    if mode == "intra_site_disaggregated_pd":
        if not workload.enable_disaggregation:
            refusals.append("disaggregation_disabled_by_workload_spec")
        if fabric.accelerators < 2 * workload.tensor_parallel:
            refusals.append(
                f"insufficient_replicas_for_pd_split: need >= {2 * workload.tensor_parallel} accelerators for P/D split"
            )

    proto_spec = _PROTOCOL_SPECS[str(fabric.kv_transfer_protocol.value)]
    return FabricQualificationResult(
        coherent_fabric_qualified=(len(refusals) == 0),
        refusal_reasons=tuple(refusals),
        retrospective_parameters=tuple(sorted(retrospective)),
        effective_scale_out_bw_gbps_per_accel=(so_bw / oversub) * proto_spec["efficiency"],
    )


def _split_pd_pool(accelerators: int, tensor_parallel: int, prefill_fraction: float) -> tuple[int, int, int, int]:
    total_replicas = accelerators // tensor_parallel
    p_rep = max(1, min(total_replicas - 1, int(round(total_replicas * prefill_fraction))))
    d_rep = total_replicas - p_rep
    p_accels, d_accels = p_rep * tensor_parallel, d_rep * tensor_parallel
    if p_accels + d_accels != accelerators:
        raise ValueError("Internal pool conservation error")
    return p_rep, d_rep, p_accels, d_accels


def evaluate_serving_architecture(
    fabric: CoherentServingFabric,
    workload: ServingWorkloadSpec,
    *,
    mode: str = "intra_site_disaggregated_pd",
    reference_date: str,
    clock_date: str,
    max_age_days: int = 365,
    allow_retrospective_assumptions: bool = False,
) -> dict[str, Any]:
    """Evaluate one serving architecture on a coherent cluster fabric (SIMULATED)."""
    qual = qualify_serving_fabric(
        fabric, workload, mode=mode, reference_date=reference_date, clock_date=clock_date,
        max_age_days=max_age_days, allow_retrospective_assumptions=allow_retrospective_assumptions,
    )
    assumptions_snapshot = copy.deepcopy({
        "schema_version": SCHEMA_VERSION,
        "mode": mode,
        "reference_date": reference_date,
        "clock_date": clock_date,
        "max_age_days": max_age_days,
        "allow_retrospective_assumptions": allow_retrospective_assumptions,
        "retrospective_parameters": list(qual.retrospective_parameters),
        "fabric": fabric.to_dict(),
        "workload": workload.to_dict(),
        "model_constants": _MODEL_CONSTANTS,
        "protocol_specs": _PROTOCOL_SPECS,
    })
    total_cost_usd = fabric.accelerators * workload.hourly_cost_per_accelerator_usd * workload.horizon_hours
    base_meta = {
        "schema_version": SCHEMA_VERSION,
        "evidence_class": OUTPUT_EVIDENCE_CLASS,
        "mode": mode,
        "fabric_id": fabric.fabric_id,
        "workload_id": workload.workload_id,
        "raw_accelerators": fabric.accelerators,
        "total_cluster_cost_usd": round(total_cost_usd, 6),
        "allow_retrospective_assumptions": allow_retrospective_assumptions,
        "retrospective_parameters": list(qual.retrospective_parameters),
        "input_digest": _compute_input_digest(assumptions_snapshot),
        "assumptions_snapshot": assumptions_snapshot,
    }
    if not qual.coherent_fabric_qualified:
        return {
            **base_meta,
            "coherent_fabric_qualified": False,
            "refusal_reasons": list(qual.refusal_reasons),
            "prefill_accelerators": 0,
            "decode_accelerators": 0,
            "colocated_accelerators": 0,
            "kv_transfer_demand_gbps": 0.0,
            "kv_fabric_capacity_gbps": 0.0,
            "kv_transfer_utilization_ratio": 0.0,
            "kv_transfer_budget_met": False,
            "ttft_p99_ms": None,
            "tpot_p99_ms": None,
            "slo_met": False,
            "tokens_per_minute_at_slo": 0.0,
            "useful_output_tokens_total": 0.0,
            "cost_per_million_useful_tokens_usd": None,
            "cost_per_useful_accelerator_hour_usd": None,
            "zero_useful_output_reason": "; ".join(qual.refusal_reasons),
        }

    tp = workload.tensor_parallel
    su_bw = float(fabric.scale_up_bw_gbps_unidir.value)
    hbm_tbps = float(fabric.hbm_bw_tbps_per_accel.value)
    proto_spec = _PROTOCOL_SPECS[str(fabric.kv_transfer_protocol.value)]
    eff_so_bw = qual.effective_scale_out_bw_gbps_per_accel

    tp_overhead = (
        0.0 if tp == 1 else _MODEL_CONSTANTS["tp_allreduce_coeff"] * math.log2(tp)
        * (_MODEL_CONSTANTS["reference_scale_up_bw_gbps_unidir"] / su_bw)
    )
    tp_eff = 1.0 / (1.0 + tp_overhead)
    prefill_tok_s = workload.prefill_tokens_per_sec_per_accel * tp * tp_eff
    base_ttft_ms = (workload.prompt_tokens / prefill_tok_s) * 1000.0
    prefill_rps = prefill_tok_s / workload.prompt_tokens

    batch = workload.target_concurrency_per_decode_replica
    weight_bytes = workload.model_active_params_billions * 1e9 * workload.bytes_per_param
    step_bytes = weight_bytes + batch * (workload.prompt_tokens + 0.5 * workload.output_tokens) * workload.kv_bytes_per_token
    hbm_bytes_s = tp * (hbm_tbps * 1e12) * _MODEL_CONSTANTS["hbm_roofline_efficiency"] * tp_eff
    base_tpot_ms = (step_bytes / hbm_bytes_s) * 1000.0
    decode_rps = (batch / (base_tpot_ms / 1000.0)) / workload.output_tokens

    refusal_reasons: list[str] = []
    kv_demand_gbps = kv_capacity_gbps = kv_util_ratio = 0.0
    kv_budget_met = True

    if mode == "intra_site_disaggregated_pd":
        p_rep, d_rep, p_accels, d_accels = _split_pd_pool(fabric.accelerators, tp, workload.prefill_fraction)
        coloc_accels = 0
        total_p_rps, total_d_rps = p_rep * prefill_rps, d_rep * decode_rps
        balanced_rps = min(total_p_rps, total_d_rps)
        kv_bits = workload.prompt_tokens * workload.kv_bytes_per_token * 8.0
        kv_demand_gbps = (balanced_rps * kv_bits) / 1e9
        kv_capacity_gbps = min(p_accels, d_accels) * eff_so_bw
        kv_util_ratio = kv_demand_gbps / kv_capacity_gbps
        kv_transfer_ms = proto_spec["overhead_ms"] + ((kv_bits / (tp * eff_so_bw * 1e9)) * 1000.0)
        if kv_util_ratio > workload.max_kv_fabric_utilization:
            kv_budget_met = False
            refusal_reasons.append(
                f"kv_transfer_fabric_saturated: demand {kv_demand_gbps:.2f} Gbps is {kv_util_ratio:.2%} "
                f"of effective intra-site capacity {kv_capacity_gbps:.2f} Gbps (limit {workload.max_kv_fabric_utilization:.0%})"
            )
        ttft_p99_ms = base_ttft_ms * _MODEL_CONSTANTS["disagg_ttft_p99_multiplier"] + kv_transfer_ms
        tpot_p99_ms = base_tpot_ms * _MODEL_CONSTANTS["disagg_tpot_p99_multiplier"]
        served_rps = balanced_rps if kv_budget_met else 0.0
        useful_accels = fabric.accelerators * (balanced_rps / max(total_p_rps, total_d_rps)) if kv_budget_met else 0.0
    else:
        total_replicas = fabric.accelerators // tp
        p_accels = d_accels = 0
        coloc_accels = fabric.accelerators
        raw_coloc_rps = 1.0 / ((1.0 / prefill_rps) + (1.0 / decode_rps))
        interference = min(2.5, (workload.prompt_tokens / 2048.0) * 0.45)
        coloc_eff = 1.0 / (1.0 + _MODEL_CONSTANTS["coloc_efficiency_interference_weight"] * interference)
        ttft_p99_ms = base_ttft_ms * (
            _MODEL_CONSTANTS["disagg_ttft_p99_multiplier"] + _MODEL_CONSTANTS["coloc_ttft_interference_weight"] * interference
        )
        tpot_p99_ms = base_tpot_ms * (_MODEL_CONSTANTS["disagg_tpot_p99_multiplier"] + interference)
        served_rps = total_replicas * raw_coloc_rps * coloc_eff
        useful_accels = fabric.accelerators * coloc_eff
        if mode == "naive_raw_gpu_pool":
            served_rps *= _MODEL_CONSTANTS["naive_throughput_factor"]
            useful_accels *= _MODEL_CONSTANTS["naive_throughput_factor"]
            ttft_p99_ms *= _MODEL_CONSTANTS["naive_tail_latency_multiplier"]
            tpot_p99_ms *= _MODEL_CONSTANTS["naive_tail_latency_multiplier"]

    qualified_final = kv_budget_met
    slo_met = qualified_final and ttft_p99_ms <= workload.ttft_slo_ms and tpot_p99_ms <= workload.tpot_slo_ms
    if qualified_final and slo_met and served_rps > 0.0:
        tpm = served_rps * workload.output_tokens * 60.0
        useful_tokens = tpm * 60.0 * workload.horizon_hours
        cost_per_m: float | None = (total_cost_usd / useful_tokens) * 1_000_000.0
        cost_per_accel_hr: float | None = total_cost_usd / (max(useful_accels, 1e-6) * workload.horizon_hours)
        zero_reason: str | None = None
    else:
        tpm = useful_tokens = 0.0
        cost_per_m = cost_per_accel_hr = None
        zero_reason = (
            "; ".join(refusal_reasons)
            if not qualified_final
            else (
                f"slo_not_met: ttft_p99_ms={ttft_p99_ms:.2f} (slo={workload.ttft_slo_ms:.2f}), "
                f"tpot_p99_ms={tpot_p99_ms:.2f} (slo={workload.tpot_slo_ms:.2f})"
            )
        )

    return {
        **base_meta,
        "coherent_fabric_qualified": qualified_final,
        "refusal_reasons": refusal_reasons,
        "prefill_accelerators": p_accels,
        "decode_accelerators": d_accels,
        "colocated_accelerators": coloc_accels,
        "kv_transfer_demand_gbps": round(kv_demand_gbps, 6),
        "kv_fabric_capacity_gbps": round(kv_capacity_gbps, 6),
        "kv_transfer_utilization_ratio": round(kv_util_ratio, 6),
        "kv_transfer_budget_met": kv_budget_met,
        "ttft_p99_ms": round(ttft_p99_ms, 4),
        "tpot_p99_ms": round(tpot_p99_ms, 4),
        "slo_met": slo_met,
        "tokens_per_minute_at_slo": round(tpm, 4),
        "useful_output_tokens_total": round(useful_tokens, 4),
        "cost_per_million_useful_tokens_usd": round(cost_per_m, 6) if cost_per_m is not None else None,
        "cost_per_useful_accelerator_hour_usd": round(cost_per_accel_hr, 6) if cost_per_accel_hr is not None else None,
        "zero_useful_output_reason": zero_reason,
    }


def _equivalent_gpus_saved(accelerators: int, candidate_tpm: float, baseline_tpm: float) -> float:
    if candidate_tpm <= 0.0 or baseline_tpm <= 0.0:
        return 0.0
    return round(max(0.0, accelerators * (candidate_tpm / baseline_tpm) - accelerators), 4)


def compare_serving_architectures(
    fabric: CoherentServingFabric,
    workload: ServingWorkloadSpec,
    *,
    reference_date: str,
    clock_date: str,
    max_age_days: int = 365,
    allow_retrospective_assumptions: bool = False,
) -> dict[str, Any]:
    """Compare intra-site disaggregated P/D, colocated monolithic, and naive raw pool."""
    modes = ("intra_site_disaggregated_pd", "colocated_monolithic", "naive_raw_gpu_pool")
    results = {
        mode: evaluate_serving_architecture(
            fabric, workload, mode=mode, reference_date=reference_date, clock_date=clock_date,
            max_age_days=max_age_days, allow_retrospective_assumptions=allow_retrospective_assumptions,
        )
        for mode in modes
    }
    pd, coloc, naive = (
        results["intra_site_disaggregated_pd"],
        results["colocated_monolithic"],
        results["naive_raw_gpu_pool"],
    )
    pd_tpm, coloc_tpm, naive_tpm = (
        float(pd["tokens_per_minute_at_slo"]),
        float(coloc["tokens_per_minute_at_slo"]),
        float(naive["tokens_per_minute_at_slo"]),
    )
    saved_vs_coloc = _equivalent_gpus_saved(fabric.accelerators, pd_tpm, coloc_tpm)
    saved_vs_naive = _equivalent_gpus_saved(fabric.accelerators, pd_tpm, naive_tpm)
    pd["equivalent_extra_raw_gpus_saved"] = saved_vs_coloc
    coloc["equivalent_extra_raw_gpus_saved"] = 0.0
    naive["equivalent_extra_raw_gpus_saved"] = 0.0

    speedup_vs_coloc = round(pd_tpm / coloc_tpm, 4) if (pd_tpm > 0.0 and coloc_tpm > 0.0) else None
    cost_savings_pct: float | None = None
    if (
        pd["cost_per_million_useful_tokens_usd"] is not None
        and coloc["cost_per_million_useful_tokens_usd"] is not None
        and coloc["cost_per_million_useful_tokens_usd"] > 0.0
    ):
        cost_savings_pct = round(
            (1.0 - pd["cost_per_million_useful_tokens_usd"] / coloc["cost_per_million_useful_tokens_usd"]) * 100.0, 4
        )

    assumptions_snapshot = copy.deepcopy({
        "schema_version": SCHEMA_VERSION,
        "reference_date": reference_date,
        "clock_date": clock_date,
        "max_age_days": max_age_days,
        "allow_retrospective_assumptions": allow_retrospective_assumptions,
        "fabric": fabric.to_dict(),
        "workload": workload.to_dict(),
        "model_constants": _MODEL_CONSTANTS,
        "protocol_specs": _PROTOCOL_SPECS,
    })
    return {
        "schema_version": SCHEMA_VERSION,
        "evidence_class": OUTPUT_EVIDENCE_CLASS,
        "fabric_id": fabric.fabric_id,
        "workload_id": workload.workload_id,
        "raw_accelerators": fabric.accelerators,
        "coherent_fabric_qualified": pd["coherent_fabric_qualified"],
        "refusal_reasons": list(pd["refusal_reasons"]),
        "architectures": results,
        "summary": {
            "pd_beats_colocated_on_tpm": pd_tpm > coloc_tpm,
            "pd_beats_colocated_on_cost": (
                pd["cost_per_million_useful_tokens_usd"] is not None
                and (
                    coloc["cost_per_million_useful_tokens_usd"] is None
                    or pd["cost_per_million_useful_tokens_usd"] < coloc["cost_per_million_useful_tokens_usd"]
                )
            ),
            "throughput_speedup_vs_colocated": speedup_vs_coloc,
            "cost_savings_pct_vs_colocated": cost_savings_pct,
            "equivalent_extra_raw_gpus_saved": saved_vs_coloc,
            "equivalent_extra_raw_gpus_saved_vs_naive": saved_vs_naive,
        },
        "allow_retrospective_assumptions": allow_retrospective_assumptions,
        "retrospective_parameters": list(pd["retrospective_parameters"]),
        "input_digest": _compute_input_digest(assumptions_snapshot),
        "assumptions_snapshot": assumptions_snapshot,
    }


def serialize_report_json(report: dict[str, Any]) -> str:
    """Serialize any evaluation or comparison report strictly without NaN/Infinity."""
    return json.dumps(report, sort_keys=True, indent=2, allow_nan=False)


def build_reference_scenario(*, as_of: str = "2026-12-01") -> tuple[CoherentServingFabric, ServingWorkloadSpec]:
    """Return a synthetic reference coherent-cluster P/D scenario (SIMULATED)."""
    parse_canonical_iso_date(as_of, "as_of")
    fabric = CoherentServingFabric(
        fabric_id="synthetic-coherent-ib-pod-64",
        single_coherent_site=True,
        accelerators=64,
        max_accelerators_per_fabric=256,
        scale_up_domain_size=8,
        failure_domains=("rack-a", "rack-b", "rack-c", "rack-d"),
        scale_up_bw_gbps_unidir=DatedParameter(3600.0, "synthetic-nvlink4-class-spec", as_of, "ASSUMPTION"),
        scale_out_bw_gbps=DatedParameter(400.0, "synthetic-ndr-infiniband-spec", as_of, "ASSUMPTION"),
        scale_out_oversubscription=DatedParameter(1.0, "synthetic-rail-optimized-nonblocking-design", as_of, "ASSUMPTION"),
        hbm_bw_tbps_per_accel=DatedParameter(3.35, "synthetic-hbm3-class-spec", as_of, "ASSUMPTION"),
        kv_transfer_protocol=DatedParameter("rdma_nvlink_ib", "synthetic-rdma-kv-transport-profile", as_of, "ASSUMPTION"),
    )
    workload = ServingWorkloadSpec(
        workload_id="synthetic-70b-4k-in-512-out",
        prompt_tokens=4096,
        output_tokens=512,
        kv_bytes_per_token=131_072,
        ttft_slo_ms=500.0,
        tpot_slo_ms=30.0,
        tensor_parallel=8,
        prefill_fraction=0.375,
        enable_disaggregation=True,
        hourly_cost_per_accelerator_usd=3.50,
        horizon_hours=1.0,
        min_scale_up_domain_size=8,
        min_scale_up_bw_gbps_unidir=1800.0,
        min_scale_out_bw_gbps=200.0,
        max_oversubscription=2.0,
    )
    return fabric, workload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run synthetic coherent-cluster Prefill/Decode disaggregation economics comparison (SIMULATED)."
    )
    parser.add_argument("--reference-date", default="2026-12-26")
    parser.add_argument("--clock-date", default="2026-12-26")
    args = parser.parse_args(argv)
    fabric, workload = build_reference_scenario(as_of="2026-12-01")
    report = compare_serving_architectures(
        fabric, workload, reference_date=args.reference_date, clock_date=args.clock_date
    )
    print(serialize_report_json(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
