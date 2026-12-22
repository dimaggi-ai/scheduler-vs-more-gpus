"""DIMAGGI Dispatch — Dynamic KV-Cache & Fabric-Aware Load Balancer.

Pure Python 3 standard-library implementation of a coherent-cluster request
router for disaggregated prefill/decode (P/D) and unified inference pods.

Coherent Clusters Standard & Contract v1 (dated 2026-12-12):
- Capacity is counted as coherent clusters, never raw accelerator counts.
- Every fabric-qualification gate calls local ``check_workload_requirements``
  (Contract v1) with explicit raw fabric parameters and explicit workload
  requirements (no field defaults, no silent coercion).
- Multi-site/regional inventories and unqualified fabrics are explicitly refused
  with exact reason codes.
- Non-finite (NaN/Inf) or negative numeric inputs are rejected fail-closed.
- All benchmark and simulation outputs are labeled ``SIMULATED``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import datetime as dt
from enum import Enum
import json
import math
import random
from typing import Any, Mapping, Sequence
import unicodedata

try:
    from .fabric_contract import CONTRACT_VERSION, check_workload_requirements
except ImportError:  # pragma: no cover - direct script execution
    from fabric_contract import CONTRACT_VERSION, check_workload_requirements

ASSUMPTIONS_DATE = "2026-12-12"
EVIDENCE_CLASS = "SIMULATED"
MAX_SIMULATION_REQUESTS = 10_000

# ASSUMPTION (SIMULATED, 2026-12-12): synthetic inference-routing workload
# requirements used only by the offline simulation/benchmark helper.
# Replaces the former hardcoded oversubscription_ratio > 4.0 rule with
# max_oversubscription: 4.0 under Contract v1.
SIMULATION_DISPATCH_REQUIREMENTS: dict[str, Any] = {
    "min_scale_up_domain": 8,
    "min_scale_out_gbps_per_accel": 100.0,
    "min_checkpoint_gbps_per_accel": 1.0,
    "max_oversubscription": 4.0,
}


def _valid_fabric_name(value: object) -> bool:
    """Require printable text with at least one character beyond spaces and marks."""
    if not isinstance(value, str) or not str.isprintable(value):
        return False
    # Variation selectors and combining marks can be printable but need a base.
    return any(ch != " " and not unicodedata.category(ch).startswith("M") for ch in value)


def _assumptions_date_error(value: Any) -> str | None:
    """Validate each pod's own canonical calendar date independently of model defaults."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return "assumptions_date_missing"
    if not isinstance(value, str):
        return "assumptions_date_invalid"
    try:
        day = dt.date.fromisoformat(value)
    except ValueError:
        return "assumptions_date_invalid"
    if value != day.isoformat():
        return "assumptions_date_invalid"
    if day > dt.datetime.now(dt.timezone.utc).date():
        return "assumptions_date_future"
    return None


class FabricStatus(str, Enum):
    """Qualification state of a pod's coherent interconnect fabric."""

    QUALIFIED = "QUALIFIED"
    DEGRADED = "DEGRADED"
    REFUSED = "REFUSED"


class PodRole(str, Enum):
    """Execution role of a coherent serving pod."""

    PREFILL = "prefill"
    DECODE = "decode"
    UNIFIED = "unified"


class CircuitState(str, Enum):
    """Per-pod circuit breaker state."""

    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class RoutingValidationError(ValueError):
    """Raised when inputs are non-finite, negative, or violate schema rules."""


class NoEligiblePodError(RuntimeError):
    """Raised when no pod can safely serve a request."""

    def __init__(self, message: str, rejected_pods: Mapping[str, str]) -> None:
        super().__init__(message)
        self.rejected_pods = dict(rejected_pods)


def _require_finite_number(name: str, value: float | int) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RoutingValidationError(f"{name} must be a real number, got {type(value).__name__}")
    val = float(value)
    if not math.isfinite(val):
        raise RoutingValidationError(f"{name} must be finite (got {value!r})")
    return val


def _require_non_negative(name: str, value: float | int) -> float:
    val = _require_finite_number(name, value)
    if val < 0.0:
        raise RoutingValidationError(f"{name} must be non-negative (got {val})")
    return val


def _require_positive(name: str, value: float | int) -> float:
    val = _require_finite_number(name, value)
    if val <= 0.0:
        raise RoutingValidationError(f"{name} must be positive (got {val})")
    return val


def _require_unit_interval(name: str, value: float | int) -> float:
    val = _require_finite_number(name, value)
    if val < 0.0 or val > 1.0:
        raise RoutingValidationError(f"{name} must be within [0.0, 1.0] (got {val})")
    return val


def _require_non_negative_int(name: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RoutingValidationError(f"{name} must be an int, got {type(value).__name__}")
    if value < 0:
        raise RoutingValidationError(f"{name} must be >= 0 (got {value})")
    return value


def _require_positive_int(name: str, value: int) -> int:
    val = _require_non_negative_int(name, value)
    if val <= 0:
        raise RoutingValidationError(f"{name} must be > 0 (got {val})")
    return val


@dataclass(frozen=True)
class FabricProfile:
    """Explicit dated fabric parameters for a coherent cluster pod (no defaults).

    ``scale_up_domain`` and ``scale_out_network`` are names. Contract v1
    receives ``scale_up_domain_size`` under its numeric ``scale_up_domain`` key.
    The four gate values (``scale_up_domain_size``,
    ``scale_out_gbps_per_accel``, ``oversubscription``,
    ``checkpoint_gbps_per_accel``) are stored raw with no type coercion and
    forwarded directly to ``check_workload_requirements``.
    A regional or multi-site inventory (``is_single_coherent_site=False``) is
    never treated as one interconnected fabric and is refused automatically.
    """

    scale_up_domain: str
    scale_up_domain_size: int
    scale_out_gbps_per_accel: float | int
    oversubscription: float | int
    checkpoint_gbps_per_accel: float | int | None
    is_single_coherent_site: bool
    scale_out_network: str
    assumptions_date: str

    def to_contract_fabric(self) -> dict[str, Any]:
        """Return the exact 4-key Contract v1 fabric dict with raw values."""
        return {
            "scale_up_domain": self.scale_up_domain_size,
            "scale_out_gbps_per_accel": self.scale_out_gbps_per_accel,
            "oversubscription": self.oversubscription,
            "checkpoint_gbps_per_accel": self.checkpoint_gbps_per_accel,
        }


@dataclass
class CircuitBreaker:
    """Per-pod circuit breaker that trips OPEN on repeated SLO timeouts."""

    failure_threshold: int = 3
    recovery_timeout_s: float = 30.0
    half_open_success_threshold: int = 1
    _state: CircuitState = field(default=CircuitState.CLOSED, init=False)
    _consecutive_failures: int = field(default=0, init=False)
    _half_open_successes: int = field(default=0, init=False)
    _opened_at_s: float | None = field(default=None, init=False)
    _last_transition_s: float = field(default=0.0, init=False)
    _trip_count: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        _require_positive_int("failure_threshold", self.failure_threshold)
        _require_positive("recovery_timeout_s", self.recovery_timeout_s)
        _require_positive_int("half_open_success_threshold", self.half_open_success_threshold)

    @property
    def trip_count(self) -> int:
        return self._trip_count

    @property
    def consecutive_failures(self) -> int:
        return self._consecutive_failures

    def state_at(self, now_s: float) -> CircuitState:
        """Pure read returning effective circuit state at timestamp ``now_s``."""
        now = _require_non_negative("now_s", now_s)
        if self._state == CircuitState.OPEN and self._opened_at_s is not None:
            if now - self._opened_at_s >= self.recovery_timeout_s:
                return CircuitState.HALF_OPEN
        return self._state

    def allow_request(self, now_s: float) -> bool:
        """Pure check returning True if a request may be dispatched to this pod."""
        return self.state_at(now_s) in (CircuitState.CLOSED, CircuitState.HALF_OPEN)

    def record_timeout(self, now_s: float) -> CircuitState:
        """Record an SLO timeout and trip OPEN when threshold is reached.

        Stale timeouts stamped before the last state transition or while the
        circuit is still inside its OPEN cooldown window are ignored.
        """
        now = _require_non_negative("now_s", now_s)
        if self._state == CircuitState.OPEN and self._opened_at_s is not None:
            if now - self._opened_at_s < self.recovery_timeout_s:
                return CircuitState.OPEN
            # Post-cooldown HALF_OPEN probe timed out: re-open at ``now``.
            self._consecutive_failures += 1
            self._state = CircuitState.OPEN
            self._opened_at_s = now
            self._last_transition_s = now
            self._half_open_successes = 0
            self._trip_count += 1
            return self._state

        if now < self._last_transition_s:
            return self._state

        self._consecutive_failures += 1
        if self._state == CircuitState.HALF_OPEN or self._consecutive_failures >= self.failure_threshold:
            self._state = CircuitState.OPEN
            self._opened_at_s = now
            self._last_transition_s = now
            self._half_open_successes = 0
            self._trip_count += 1
        return self._state

    def record_success(self, now_s: float) -> CircuitState:
        """Record an SLO-compliant request and close the circuit on recovery.

        Stale successes stamped before the last state transition or before an
        OPEN breaker's recovery timeout expires are ignored.
        """
        now = _require_non_negative("now_s", now_s)
        if self._state == CircuitState.OPEN and self._opened_at_s is not None:
            if now - self._opened_at_s < self.recovery_timeout_s:
                return CircuitState.OPEN
            # Post-cooldown probe succeeded; advance HALF_OPEN recovery counter.
            self._state = CircuitState.HALF_OPEN
            self._last_transition_s = now
            self._half_open_successes = 0

        if now < self._last_transition_s:
            return self._state

        self._consecutive_failures = 0
        if self._state == CircuitState.HALF_OPEN:
            self._half_open_successes += 1
            if self._half_open_successes >= self.half_open_success_threshold:
                self._state = CircuitState.CLOSED
                self._opened_at_s = None
                self._last_transition_s = now
                self._half_open_successes = 0
        return self._state


@dataclass
class CoherentPod:
    """A coherent inference/training pod with an explicit FabricProfile (no default)."""

    pod_id: str
    fabric_status: FabricStatus
    role: PodRole
    fabric_profile: FabricProfile
    kv_prefix_hashes: set[str] = field(default_factory=set)
    queue_depth: int = 0
    rdma_congestion_ratio: float = 0.0
    max_queue_depth: int = 64
    accelerator_count: int = 8
    goodput_efficiency: float = 0.92
    circuit_breaker: CircuitBreaker = field(default_factory=CircuitBreaker)

    def __post_init__(self) -> None:
        if not self.pod_id or not isinstance(self.pod_id, str):
            raise RoutingValidationError("pod_id must be a non-empty string")
        if not isinstance(self.fabric_status, FabricStatus):
            self.fabric_status = FabricStatus(self.fabric_status)
        if not isinstance(self.role, PodRole):
            self.role = PodRole(self.role)
        if not isinstance(self.fabric_profile, FabricProfile):
            raise RoutingValidationError("fabric_profile must be a FabricProfile instance")
        self.kv_prefix_hashes = set(self.kv_prefix_hashes)
        _require_non_negative_int("queue_depth", self.queue_depth)
        _require_unit_interval("rdma_congestion_ratio", self.rdma_congestion_ratio)
        _require_positive_int("max_queue_depth", self.max_queue_depth)
        _require_positive_int("accelerator_count", self.accelerator_count)
        _require_unit_interval("goodput_efficiency", self.goodput_efficiency)

    def _telemetry_error(self) -> str | None:
        """Re-check mutable runtime telemetry fields fail-closed."""
        try:
            _require_non_negative_int("queue_depth", self.queue_depth)
            _require_unit_interval("rdma_congestion_ratio", self.rdma_congestion_ratio)
            _require_positive_int("max_queue_depth", self.max_queue_depth)
            _require_positive_int("accelerator_count", self.accelerator_count)
            _require_unit_interval("goodput_efficiency", self.goodput_efficiency)
        except RoutingValidationError:
            return "pod_telemetry_invalid"
        return None

    def effective_fabric_status(
        self,
        workload_requirements: Mapping[str, Any] | None,
    ) -> tuple[FabricStatus, str | None]:
        """Enforce Contract v1 workload requirements and single-site coherence.

        ``workload_requirements`` is mandatory with no default. Refuses ``None``
        and ``{}`` with ``(FabricStatus.REFUSED, "empty_requirements")``.
        """
        qualifies, reason_code = check_workload_requirements(
            self.fabric_profile.to_contract_fabric(),
            workload_requirements,
        )
        if not qualifies:
            return (FabricStatus.REFUSED, reason_code)
        date_error = _assumptions_date_error(self.fabric_profile.assumptions_date)
        if date_error:
            return (FabricStatus.REFUSED, date_error)
        if self.fabric_profile.is_single_coherent_site is not True:
            return (FabricStatus.REFUSED, "multi_site_fabric_refused")
        if self.fabric_status == FabricStatus.REFUSED:
            return (FabricStatus.REFUSED, "fabric_refused")
        if not _valid_fabric_name(self.fabric_profile.scale_up_domain):
            return (FabricStatus.REFUSED, "scale_up_domain_name_invalid")
        if not _valid_fabric_name(self.fabric_profile.scale_out_network):
            return (FabricStatus.REFUSED, "scale_out_network_name_invalid")
        telemetry_err = self._telemetry_error()
        if telemetry_err is not None:
            return (FabricStatus.REFUSED, telemetry_err)
        return (self.fabric_status, None)

    def useful_accelerator_capacity(
        self,
        workload_requirements: Mapping[str, Any] | None,
    ) -> float:
        """Cluster-level useful capacity (never raw accelerators on refused fabric)."""
        status, _reason = self.effective_fabric_status(workload_requirements)
        if status == FabricStatus.REFUSED:
            return 0.0
        degraded_factor = 0.70 if status == FabricStatus.DEGRADED else 1.0
        congestion_factor = max(0.25, 1.0 - 0.5 * self.rdma_congestion_ratio)
        return round(
            self.accelerator_count * self.goodput_efficiency * degraded_factor * congestion_factor,
            4,
        )


@dataclass(frozen=True)
class InferenceRequest:
    """Incoming inference request routed by DIMAGGI Dispatch."""

    request_id: str
    prefix_hash: str
    stage: PodRole = PodRole.UNIFIED
    prompt_tokens: int = 512
    decode_tokens: int = 128
    slo_ttft_ms: float = 120.0
    allow_degraded_fabric: bool = False
    timestamp_s: float = 0.0

    def __post_init__(self) -> None:
        if not self.request_id or not isinstance(self.request_id, str):
            raise RoutingValidationError("request_id must be a non-empty string")
        if not isinstance(self.prefix_hash, str):
            raise RoutingValidationError("prefix_hash must be a string")
        if type(self.allow_degraded_fabric) is not bool:
            raise RoutingValidationError("allow_degraded_fabric must be a boolean")
        if not isinstance(self.stage, PodRole):
            object.__setattr__(self, "stage", PodRole(self.stage))
        _require_non_negative_int("prompt_tokens", self.prompt_tokens)
        _require_non_negative_int("decode_tokens", self.decode_tokens)
        _require_positive("slo_ttft_ms", self.slo_ttft_ms)
        _require_non_negative("timestamp_s", self.timestamp_s)


@dataclass(frozen=True)
class RoutingDecision:
    """Auditable routing decision emitted by DynamicLoadBalancer."""

    request_id: str
    selected_pod_id: str
    score: float
    kv_cache_hit: bool
    role_exact_match: bool
    fabric_status: FabricStatus
    rejected_pods: dict[str, str]
    assumptions_date: str
    evidence_class: str = EVIDENCE_CLASS


@dataclass(frozen=True)
class ScoringWeights:
    """Weights controlling KV-cache locality, P/D affinity, and fabric health."""

    kv_prefix_hit_bonus: float = 55.0
    exact_role_match_bonus: float = 25.0
    unified_fallback_bonus: float = 10.0
    queue_depth_penalty: float = 35.0
    rdma_congestion_penalty: float = 40.0
    degraded_fabric_penalty: float = 20.0

    def __post_init__(self) -> None:
        _require_non_negative("kv_prefix_hit_bonus", self.kv_prefix_hit_bonus)
        _require_non_negative("exact_role_match_bonus", self.exact_role_match_bonus)
        _require_non_negative("unified_fallback_bonus", self.unified_fallback_bonus)
        _require_non_negative("queue_depth_penalty", self.queue_depth_penalty)
        _require_non_negative("rdma_congestion_penalty", self.rdma_congestion_penalty)
        _require_non_negative("degraded_fabric_penalty", self.degraded_fabric_penalty)


class DynamicLoadBalancer:
    """KV-cache-aware, P/D-aware, and fabric-aware coherent cluster router."""

    def __init__(
        self,
        pods: Sequence[CoherentPod],
        weights: ScoringWeights | None = None,
    ) -> None:
        if not pods:
            raise RoutingValidationError("DynamicLoadBalancer requires at least one pod")
        self._pods: dict[str, CoherentPod] = {}
        for pod in pods:
            if pod.pod_id in self._pods:
                raise RoutingValidationError(f"Duplicate pod_id: {pod.pod_id}")
            self._pods[pod.pod_id] = pod
        self._weights = weights or ScoringWeights()

    @property
    def pods(self) -> Mapping[str, CoherentPod]:
        return self._pods

    def fleet_capacity_summary(
        self,
        workload_requirements: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        """Report cluster-level useful capacity alongside raw accelerator counts."""
        raw_total: int | None = 0
        for p in self._pods.values():
            if isinstance(p.accelerator_count, bool) or not isinstance(p.accelerator_count, int) or p.accelerator_count <= 0:
                raw_total = None
                break
            raw_total += p.accelerator_count
        useful_total = 0.0
        admitted_dates: dict[str, str] = {}
        refused_reasons: dict[str, str] = {}
        for pod_id in sorted(self._pods):
            pod = self._pods[pod_id]
            status, reason = pod.effective_fabric_status(workload_requirements)
            if status == FabricStatus.REFUSED:
                refused_reasons[pod_id] = reason or "fabric_refused"
                continue
            admitted_dates[pod_id] = pod.fabric_profile.assumptions_date
            useful_total += pod.useful_accelerator_capacity(workload_requirements)
        return {
            "assumptions_date": min(admitted_dates.values(), default=None),
            "pod_assumptions_dates": admitted_dates,
            "evidence_class": EVIDENCE_CLASS,
            "contract_version": CONTRACT_VERSION,
            "raw_accelerator_count": raw_total,
            "useful_coherent_accelerator_capacity": round(useful_total, 4),
            "refused_pod_ids": sorted(refused_reasons.keys()),
            "refused_pod_reasons": refused_reasons,
        }

    def _role_compatibility(self, request_stage: PodRole, pod_role: PodRole) -> tuple[bool, bool]:
        """Return (is_compatible, is_exact_match) for P/D disaggregation."""
        if request_stage == pod_role:
            return True, True
        if pod_role == PodRole.UNIFIED:
            return True, False
        if request_stage == PodRole.UNIFIED:
            return True, False
        return False, False

    def route(
        self,
        request: InferenceRequest,
        workload_requirements: Mapping[str, Any] | None,
    ) -> RoutingDecision:
        """Select the highest-scoring eligible coherent pod for ``request``.

        ``workload_requirements`` is mandatory with no default and is evaluated
        through ``CoherentPod.effective_fabric_status`` -> ``check_workload_requirements``.
        """
        rejected: dict[str, str] = {}
        candidates: list[tuple[float, str, CoherentPod, bool, bool, FabricStatus]] = []

        for pod_id in sorted(self._pods.keys()):
            pod = self._pods[pod_id]
            eff_status, fabric_reason = pod.effective_fabric_status(workload_requirements)

            if eff_status == FabricStatus.REFUSED:
                rejected[pod_id] = fabric_reason or "fabric_refused"
                continue

            if eff_status == FabricStatus.DEGRADED and request.allow_degraded_fabric is not True:
                rejected[pod_id] = "fabric_degraded_not_allowed"
                continue

            if not pod.circuit_breaker.allow_request(request.timestamp_s):
                rejected[pod_id] = "circuit_breaker_open"
                continue

            if pod.queue_depth >= pod.max_queue_depth:
                rejected[pod_id] = "queue_saturated"
                continue

            compatible, exact_match = self._role_compatibility(request.stage, pod.role)
            if not compatible:
                rejected[pod_id] = f"role_mismatch_{pod.role.value}_for_{request.stage.value}"
                continue

            kv_hit = bool(request.prefix_hash) and (request.prefix_hash in pod.kv_prefix_hashes)
            queue_ratio = pod.queue_depth / float(pod.max_queue_depth)

            score = 0.0
            if kv_hit:
                score += self._weights.kv_prefix_hit_bonus
            if exact_match:
                score += self._weights.exact_role_match_bonus
            elif pod.role == PodRole.UNIFIED:
                score += self._weights.unified_fallback_bonus

            score -= self._weights.queue_depth_penalty * queue_ratio
            score -= self._weights.rdma_congestion_penalty * pod.rdma_congestion_ratio
            if eff_status == FabricStatus.DEGRADED:
                score -= self._weights.degraded_fabric_penalty

            candidates.append((score, pod_id, pod, kv_hit, exact_match, eff_status))

        if not candidates:
            distinct_reasons = ", ".join(sorted(set(rejected.values())))
            raise NoEligiblePodError(
                f"No eligible coherent pod for request {request.request_id} "
                f"(reasons: {distinct_reasons})",
                rejected_pods=rejected,
            )

        # Deterministic selection: highest score first, then lowest pod_id.
        candidates.sort(key=lambda item: (-item[0], item[1]))
        best_score, best_id, best_pod, kv_hit, exact_match, eff_status = candidates[0]

        return RoutingDecision(
            request_id=request.request_id,
            selected_pod_id=best_id,
            score=round(best_score, 4),
            kv_cache_hit=kv_hit,
            role_exact_match=exact_match,
            fabric_status=eff_status,
            rejected_pods=rejected,
            assumptions_date=best_pod.fabric_profile.assumptions_date,
        )

    def record_outcome(
        self,
        pod_id: str,
        observed_ttft_ms: float,
        slo_ttft_ms: float,
        now_s: float,
        prefix_hash: str | None = None,
    ) -> CircuitState:
        """Update per-pod circuit breaker and warm KV prefix cache after execution."""
        if pod_id not in self._pods:
            raise RoutingValidationError(f"Unknown pod_id: {pod_id}")
        ttft = _require_non_negative("observed_ttft_ms", observed_ttft_ms)
        slo = _require_positive("slo_ttft_ms", slo_ttft_ms)
        now = _require_non_negative("now_s", now_s)

        pod = self._pods[pod_id]
        if prefix_hash:
            pod.kv_prefix_hashes.add(prefix_hash)

        if ttft > slo:
            return pod.circuit_breaker.record_timeout(now)
        return pod.circuit_breaker.record_success(now)


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (pct / 100.0)
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return round(ordered[lo], 3)
    frac = idx - lo
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * frac, 3)


def _make_simulation_fabric(*, is_single_coherent_site: bool) -> FabricProfile:
    """ASSUMPTION (SIMULATED, 2026-12-12): explicit NDR-400G pod fabric profile."""
    return FabricProfile(
        scale_up_domain="NVLink5/NVSwitch",
        scale_up_domain_size=8,
        scale_out_gbps_per_accel=400.0,
        oversubscription=1.0,
        checkpoint_gbps_per_accel=25.0,
        is_single_coherent_site=is_single_coherent_site,
        scale_out_network="InfiniBand-NDR-400G",
        assumptions_date=ASSUMPTIONS_DATE,
    )


def _build_simulation_fleet() -> list[CoherentPod]:
    """Create a synthetic coherent cluster fleet with healthy, degraded, and refused pods."""
    single_site_fabric = _make_simulation_fabric(is_single_coherent_site=True)
    multisite_fabric = _make_simulation_fabric(is_single_coherent_site=False)
    return [
        CoherentPod(
            pod_id="pod-prefill-a",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.PREFILL,
            fabric_profile=single_site_fabric,
            kv_prefix_hashes={"sys-finance-v1", "sys-health-v1"},
            queue_depth=4,
            rdma_congestion_ratio=0.08,
            max_queue_depth=48,
            accelerator_count=8,
            goodput_efficiency=0.93,
        ),
        CoherentPod(
            pod_id="pod-prefill-b",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.PREFILL,
            fabric_profile=single_site_fabric,
            kv_prefix_hashes={"sys-logistics-v1", "sys-code-v1"},
            queue_depth=6,
            rdma_congestion_ratio=0.12,
            max_queue_depth=48,
            accelerator_count=8,
            goodput_efficiency=0.91,
        ),
        CoherentPod(
            pod_id="pod-decode-a",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.DECODE,
            fabric_profile=single_site_fabric,
            kv_prefix_hashes={"sys-finance-v1", "sys-code-v1"},
            queue_depth=5,
            rdma_congestion_ratio=0.10,
            max_queue_depth=48,
            accelerator_count=8,
            goodput_efficiency=0.94,
        ),
        CoherentPod(
            pod_id="pod-decode-b",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.DECODE,
            fabric_profile=single_site_fabric,
            kv_prefix_hashes={"sys-health-v1", "sys-logistics-v1"},
            queue_depth=7,
            rdma_congestion_ratio=0.14,
            max_queue_depth=48,
            accelerator_count=8,
            goodput_efficiency=0.90,
        ),
        CoherentPod(
            pod_id="pod-unified-a",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            fabric_profile=single_site_fabric,
            kv_prefix_hashes={"sys-general-v1"},
            queue_depth=9,
            rdma_congestion_ratio=0.18,
            max_queue_depth=48,
            accelerator_count=8,
            goodput_efficiency=0.88,
        ),
        CoherentPod(
            pod_id="pod-degraded-x",
            fabric_status=FabricStatus.DEGRADED,
            role=PodRole.UNIFIED,
            fabric_profile=single_site_fabric,
            kv_prefix_hashes=set(),
            queue_depth=22,
            rdma_congestion_ratio=0.68,
            max_queue_depth=48,
            accelerator_count=8,
            goodput_efficiency=0.62,
        ),
        CoherentPod(
            pod_id="pod-multisite-refused",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            fabric_profile=multisite_fabric,
            kv_prefix_hashes=set(),
            queue_depth=1,
            rdma_congestion_ratio=0.85,
            max_queue_depth=48,
            accelerator_count=8,
            goodput_efficiency=0.40,
        ),
    ]


def _simulate_ttft_ms(
    pod: CoherentPod,
    request: InferenceRequest,
    kv_hit: bool,
    role_exact_match: bool,
    rng: random.Random,
    workload_requirements: Mapping[str, Any] | None,
) -> float:
    """Synthetic TTFT latency model (ms) for benchmark comparison (SIMULATED)."""
    base_ms = 24.0 if kv_hit else (68.0 + 0.035 * request.prompt_tokens)
    role_penalty = 0.0 if role_exact_match else (18.0 if pod.role == PodRole.UNIFIED else 55.0)
    queue_ms = 2.4 * pod.queue_depth
    rdma_ms = 95.0 * pod.rdma_congestion_ratio
    status, _reason = pod.effective_fabric_status(workload_requirements)
    fabric_penalty = 0.0
    if status == FabricStatus.DEGRADED:
        fabric_penalty = 65.0
    elif status == FabricStatus.REFUSED:
        fabric_penalty = 180.0
    jitter = rng.uniform(-3.0, 6.0)
    return max(5.0, base_ms + role_penalty + queue_ms + rdma_ms + fabric_penalty + jitter)


def simulate_workload_vs_round_robin(
    num_requests: int = 200,
    seed: int = 42,
    *,
    workload_requirements: Mapping[str, Any] | None = SIMULATION_DISPATCH_REQUIREMENTS,
) -> dict[str, Any]:
    """Compare DIMAGGI Dispatch against naive round-robin on multi-turn workloads.

    Passes ``workload_requirements`` raw (never substituting defaults if ``None``
    or ``{}`` is passed). All results are synthetic and tagged ``SIMULATED``.
    """
    _require_positive_int("num_requests", num_requests)
    if num_requests > MAX_SIMULATION_REQUESTS:
        raise RoutingValidationError(
            f"num_requests must be <= {MAX_SIMULATION_REQUESTS} (got {num_requests})"
        )
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise RoutingValidationError("seed must be an int")

    rng_workload = random.Random(seed)
    rng_dispatch = random.Random(seed + 101)
    rng_rr = random.Random(seed + 202)

    # Multi-turn prefix pool (weighted toward recurring conversations).
    prefixes = [
        "sys-finance-v1",
        "sys-health-v1",
        "sys-logistics-v1",
        "sys-code-v1",
        "sys-general-v1",
        "conv-turn-alpha",
        "conv-turn-beta",
        "conv-turn-gamma",
    ]
    prefix_weights = [0.20, 0.18, 0.16, 0.16, 0.10, 0.08, 0.07, 0.05]

    requests: list[InferenceRequest] = []
    for i in range(num_requests):
        stage = PodRole.PREFILL if (i % 2 == 0) else PodRole.DECODE
        prefix = rng_workload.choices(prefixes, weights=prefix_weights, k=1)[0]
        prompt_tokens = rng_workload.randint(512, 2048)
        decode_tokens = rng_workload.randint(64, 256)
        requests.append(
            InferenceRequest(
                request_id=f"req-{i:04d}",
                prefix_hash=prefix,
                stage=stage,
                prompt_tokens=prompt_tokens,
                decode_tokens=decode_tokens,
                slo_ttft_ms=140.0,
                allow_degraded_fabric=False,
                timestamp_s=float(i) * 0.5,
            )
        )

    # 1. Run DIMAGGI Dispatch
    dispatch_fleet = _build_simulation_fleet()
    balancer = DynamicLoadBalancer(dispatch_fleet)
    dispatch_ttfts: list[float] = []
    dispatch_hits = 0
    dispatch_slo_pass = 0
    dispatch_total_tokens = 0
    dispatch_total_time_s = 0.0

    for req in requests:
        decision = balancer.route(req, workload_requirements)
        pod = balancer.pods[decision.selected_pod_id]
        ttft_ms = _simulate_ttft_ms(
            pod=pod,
            request=req,
            kv_hit=decision.kv_cache_hit,
            role_exact_match=decision.role_exact_match,
            rng=rng_dispatch,
            workload_requirements=workload_requirements,
        )
        balancer.record_outcome(
            pod_id=pod.pod_id,
            observed_ttft_ms=ttft_ms,
            slo_ttft_ms=req.slo_ttft_ms,
            now_s=req.timestamp_s,
            prefix_hash=req.prefix_hash,
        )
        dispatch_ttfts.append(ttft_ms)
        if decision.kv_cache_hit:
            dispatch_hits += 1
        if ttft_ms <= req.slo_ttft_ms:
            dispatch_slo_pass += 1
            dispatch_total_tokens += req.prompt_tokens + req.decode_tokens
        dispatch_total_time_s += (ttft_ms / 1000.0) + (req.decode_tokens / 120.0)

    # 2. Run naive Round-Robin baseline across the same fleet
    rr_fleet = _build_simulation_fleet()
    rr_ttfts: list[float] = []
    rr_hits = 0
    rr_slo_pass = 0
    rr_refused_routes = 0
    rr_total_tokens = 0
    rr_total_time_s = 0.0

    for idx, req in enumerate(requests):
        pod = rr_fleet[idx % len(rr_fleet)]
        kv_hit = req.prefix_hash in pod.kv_prefix_hashes
        role_exact = pod.role == req.stage
        rr_status, _rr_reason = pod.effective_fabric_status(workload_requirements)
        if rr_status == FabricStatus.REFUSED:
            rr_refused_routes += 1
        ttft_ms = _simulate_ttft_ms(
            pod=pod,
            request=req,
            kv_hit=kv_hit,
            role_exact_match=role_exact,
            rng=rng_rr,
            workload_requirements=workload_requirements,
        )
        pod.kv_prefix_hashes.add(req.prefix_hash)
        rr_ttfts.append(ttft_ms)
        if kv_hit:
            rr_hits += 1
        if ttft_ms <= req.slo_ttft_ms:
            rr_slo_pass += 1
            rr_total_tokens += req.prompt_tokens + req.decode_tokens
        rr_total_time_s += (ttft_ms / 1000.0) + (req.decode_tokens / 120.0)

    d_p50 = _percentile(dispatch_ttfts, 50.0)
    d_p99 = _percentile(dispatch_ttfts, 99.0)
    d_hit_rate = round(dispatch_hits / num_requests, 4)
    d_slo_rate = round(dispatch_slo_pass / num_requests, 4)
    d_goodput = round(dispatch_total_tokens / max(dispatch_total_time_s, 1e-6), 2)

    r_p50 = _percentile(rr_ttfts, 50.0)
    r_p99 = _percentile(rr_ttfts, 99.0)
    r_hit_rate = round(rr_hits / num_requests, 4)
    r_slo_rate = round(rr_slo_pass / num_requests, 4)
    r_goodput = round(rr_total_tokens / max(rr_total_time_s, 1e-6), 2)

    goodput_delta = d_goodput - r_goodput
    if r_goodput == 0:
        goodput_change = {
            "goodput_delta_pct": None,
            "goodput_delta_pct_reason": "zero_round_robin_goodput",
            "goodput_delta_tokens_per_s": goodput_delta,
        }
    else:
        goodput_change = {"goodput_delta_pct": round((goodput_delta / r_goodput) * 100.0, 2)}
    p99_reduction_pct = round(
        ((r_p99 - d_p99) / r_p99) * 100.0 if r_p99 > 0 else 0.0,
        2,
    )
    p50_reduction_pct = round(
        ((r_p50 - d_p50) / r_p50) * 100.0 if r_p50 > 0 else 0.0,
        2,
    )

    return {
        "evidence_class": EVIDENCE_CLASS,
        "assumptions_date": ASSUMPTIONS_DATE,
        "contract_version": CONTRACT_VERSION,
        "workload_requirements_assumption": dict(workload_requirements)
        if isinstance(workload_requirements, Mapping)
        else workload_requirements,
        "num_requests": num_requests,
        "seed": seed,
        "fleet_capacity": balancer.fleet_capacity_summary(workload_requirements),
        "dispatch": {
            "p50_ttft_ms": d_p50,
            "p99_ttft_ms": d_p99,
            "kv_cache_hit_rate": d_hit_rate,
            "slo_pass_rate": d_slo_rate,
            "goodput_tokens_per_s": d_goodput,
            "refused_pod_routes": 0,
        },
        "round_robin": {
            "p50_ttft_ms": r_p50,
            "p99_ttft_ms": r_p99,
            "kv_cache_hit_rate": r_hit_rate,
            "slo_pass_rate": r_slo_rate,
            "goodput_tokens_per_s": r_goodput,
            "refused_pod_routes": rr_refused_routes,
        },
        "deltas": {
            "p50_ttft_reduction_pct": p50_reduction_pct,
            "p99_ttft_reduction_pct": p99_reduction_pct,
            "kv_cache_hit_rate_gain": round(d_hit_rate - r_hit_rate, 4),
            "slo_pass_rate_gain": round(d_slo_rate - r_slo_rate, 4),
            **goodput_change,
        },
    }


if __name__ == "__main__":
    print(json.dumps(simulate_workload_vs_round_robin(num_requests=200, seed=42), indent=2))
