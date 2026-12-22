"""DIMAGGI Dispatch — KV-Cache & Contract v1 Fabric-Aware Dynamic Router."""

from .dynamic_router import (
    ASSUMPTIONS_DATE,
    EVIDENCE_CLASS,
    MAX_SIMULATION_REQUESTS,
    SIMULATION_DISPATCH_REQUIREMENTS,
    CircuitBreaker,
    CircuitState,
    CoherentPod,
    DynamicLoadBalancer,
    FabricProfile,
    FabricStatus,
    InferenceRequest,
    NoEligiblePodError,
    PodRole,
    RoutingDecision,
    RoutingValidationError,
    ScoringWeights,
    simulate_workload_vs_round_robin,
)
from .fabric_contract import CONTRACT_VERSION, check_workload_requirements

__all__ = [
    "ASSUMPTIONS_DATE",
    "CONTRACT_VERSION",
    "EVIDENCE_CLASS",
    "MAX_SIMULATION_REQUESTS",
    "SIMULATION_DISPATCH_REQUIREMENTS",
    "CircuitBreaker",
    "CircuitState",
    "CoherentPod",
    "DynamicLoadBalancer",
    "FabricProfile",
    "FabricStatus",
    "InferenceRequest",
    "NoEligiblePodError",
    "PodRole",
    "RoutingDecision",
    "RoutingValidationError",
    "ScoringWeights",
    "check_workload_requirements",
    "simulate_workload_vs_round_robin",
]
