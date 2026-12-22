"""Unit, conformance, call-site, and regression tests for DIMAGGI Dispatch.

Contract v1 conformance vectors:
- Contract version: 1
- Conformance vector file: capacity/dispatch/conformance/workload_requirements.json
- Copied verbatim from: fabric/conformance/workload_requirements.json
- Upstream source commit: usable-compute#11 @ 40940f7cf05c4790204da7628069995ea40ad269
"""

from __future__ import annotations

import ast
import datetime as dt
from dataclasses import MISSING, fields
import inspect
import json
import math
from pathlib import Path
import sys
import unittest
from unittest import mock

_DISPATCH_DIR = Path(__file__).resolve().parent
try:
    from capacity.dispatch import dynamic_router  # noqa: E402
except ImportError:  # pragma: no cover - direct script execution
    if str(_DISPATCH_DIR) not in sys.path:
        sys.path.insert(0, str(_DISPATCH_DIR))
    import dynamic_router  # type: ignore[no-redef]  # noqa: E402

ASSUMPTIONS_DATE = dynamic_router.ASSUMPTIONS_DATE
CONTRACT_VERSION = dynamic_router.CONTRACT_VERSION
CircuitBreaker = dynamic_router.CircuitBreaker
CircuitState = dynamic_router.CircuitState
CoherentPod = dynamic_router.CoherentPod
DynamicLoadBalancer = dynamic_router.DynamicLoadBalancer
EVIDENCE_CLASS = dynamic_router.EVIDENCE_CLASS
FabricProfile = dynamic_router.FabricProfile
FabricStatus = dynamic_router.FabricStatus
InferenceRequest = dynamic_router.InferenceRequest
NoEligiblePodError = dynamic_router.NoEligiblePodError
PodRole = dynamic_router.PodRole
RoutingValidationError = dynamic_router.RoutingValidationError
SIMULATION_DISPATCH_REQUIREMENTS = dynamic_router.SIMULATION_DISPATCH_REQUIREMENTS
check_workload_requirements = dynamic_router.check_workload_requirements
simulate_workload_vs_round_robin = dynamic_router.simulate_workload_vs_round_robin

CONFORMANCE_VECTORS_PATH = _DISPATCH_DIR / "conformance" / "workload_requirements.json"
CONFORMANCE_SOURCE_PATH = "fabric/conformance/workload_requirements.json"
CONFORMANCE_SOURCE_COMMIT = "40940f7cf05c4790204da7628069995ea40ad269"

# ASSUMPTION (SIMULATED, 2026-12-12): explicit inference-routing requirements
# used by unit tests; mirrors SIMULATION_DISPATCH_REQUIREMENTS with max_oversubscription=4.0.
TEST_WORKLOAD_REQUIREMENTS = {
    "min_scale_up_domain": 8,
    "min_scale_out_gbps_per_accel": 100.0,
    "min_checkpoint_gbps_per_accel": 1.0,
    "max_oversubscription": 4.0,
}


def _make_qualified_fabric(
    *,
    scale_up_domain: str = "NVLink5/NVSwitch",
    scale_up_domain_size: int = 8,
    scale_out_gbps_per_accel: float | int = 400.0,
    oversubscription: float | int = 1.0,
    checkpoint_gbps_per_accel: float | int | None = 25.0,
    is_single_coherent_site: bool = True,
    scale_out_network: str = "InfiniBand-NDR-400G",
    assumptions_date: str = ASSUMPTIONS_DATE,
) -> FabricProfile:
    return FabricProfile(
        scale_up_domain=scale_up_domain,
        scale_up_domain_size=scale_up_domain_size,
        scale_out_gbps_per_accel=scale_out_gbps_per_accel,
        oversubscription=oversubscription,
        checkpoint_gbps_per_accel=checkpoint_gbps_per_accel,
        is_single_coherent_site=is_single_coherent_site,
        scale_out_network=scale_out_network,
        assumptions_date=assumptions_date,
    )


def _decode_conformance_value(value):
    if value == "NaN":
        return float("nan")
    if isinstance(value, dict):
        return {k: _decode_conformance_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decode_conformance_value(v) for v in value]
    return value


class TestContractV1Conformance(unittest.TestCase):
    """Verify local check_workload_requirements matches all 22 Contract v1 vectors."""

    def test_contract_version_and_provenance(self) -> None:
        self.assertEqual(CONTRACT_VERSION, 1)
        payload = json.loads(CONFORMANCE_VECTORS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(payload["version"], 1)
        self.assertEqual(len(payload["cases"]), 22)
        self.assertEqual(CONFORMANCE_SOURCE_PATH, "fabric/conformance/workload_requirements.json")
        self.assertEqual(
            CONFORMANCE_SOURCE_COMMIT,
            "40940f7cf05c4790204da7628069995ea40ad269",
        )

    def test_all_22_conformance_rows(self) -> None:
        payload = json.loads(CONFORMANCE_VECTORS_PATH.read_text(encoding="utf-8"))
        cases = payload["cases"]
        self.assertEqual(len(cases), 22)

        for row in cases:
            case_id = row["id"]
            fabric = _decode_conformance_value(row["fabric"])
            requirements = _decode_conformance_value(row["requirements"])
            expected_qualifies = row["expected"]["qualifies"]
            expected_reason = row["expected"]["reason_code"]

            with self.subTest(case_id=case_id):
                qualifies, reason_code = check_workload_requirements(fabric, requirements)
                self.assertIs(qualifies, expected_qualifies)
                self.assertEqual(reason_code, expected_reason)

    def test_no_defaults_on_fabric_profile_or_coherent_pod_or_gates(self) -> None:
        """FabricProfile has zero field defaults; CoherentPod has no default_factory profile."""
        for f in fields(FabricProfile):
            self.assertIs(f.default, MISSING, f"FabricProfile.{f.name} must have no default")
            self.assertIs(
                f.default_factory,
                MISSING,
                f"FabricProfile.{f.name} must have no default_factory",
            )

        pod_fields = {f.name: f for f in fields(CoherentPod)}
        self.assertIs(pod_fields["fabric_profile"].default, MISSING)
        self.assertIs(pod_fields["fabric_profile"].default_factory, MISSING)

        with self.assertRaises(TypeError):
            FabricProfile()  # type: ignore[call-arg]

        with self.assertRaises(TypeError):
            CoherentPod(  # type: ignore[call-arg]
                pod_id="pod-no-profile",
                fabric_status=FabricStatus.QUALIFIED,
                role=PodRole.UNIFIED,
            )

        eff_sig = inspect.signature(CoherentPod.effective_fabric_status)
        self.assertIs(eff_sig.parameters["workload_requirements"].default, inspect.Parameter.empty)

        cap_sig = inspect.signature(CoherentPod.useful_accelerator_capacity)
        self.assertIs(cap_sig.parameters["workload_requirements"].default, inspect.Parameter.empty)

        route_sig = inspect.signature(DynamicLoadBalancer.route)
        self.assertIs(
            route_sig.parameters["workload_requirements"].default,
            inspect.Parameter.empty,
        )

        summary_sig = inspect.signature(DynamicLoadBalancer.fleet_capacity_summary)
        self.assertIs(
            summary_sig.parameters["workload_requirements"].default,
            inspect.Parameter.empty,
        )

    def test_raw_values_reach_contract_gate_without_coercion(self) -> None:
        """Raw invalid types/values and null checkpoints reach check_workload_requirements."""
        # Null checkpoint refused for every workload, even min_checkpoint_gbps_per_accel=0.0
        pod_null_ckpt = CoherentPod(
            pod_id="pod-null-ckpt",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            fabric_profile=_make_qualified_fabric(checkpoint_gbps_per_accel=None),
        )
        reqs_zero_ckpt = {
            "min_scale_up_domain": 1,
            "min_scale_out_gbps_per_accel": 0.0,
            "min_checkpoint_gbps_per_accel": 0.0,
        }
        self.assertEqual(
            pod_null_ckpt.effective_fabric_status(reqs_zero_ckpt),
            (FabricStatus.REFUSED, "checkpoint_null"),
        )

        # The explicit size reaches the numeric contract gate without coercion.
        for bad_domain in (True, False, 8.0, 10**400, 0, -1, "8", None):
            pod_bad = CoherentPod(
                pod_id="pod-bad-domain",
                fabric_status=FabricStatus.QUALIFIED,
                role=PodRole.UNIFIED,
                fabric_profile=_make_qualified_fabric(scale_up_domain_size=bad_domain),  # type: ignore[arg-type]
            )
            self.assertEqual(
                pod_bad.effective_fabric_status(reqs_zero_ckpt),
                (FabricStatus.REFUSED, "fabric_invalid"),
            )


class TestFabricNames(unittest.TestCase):
    def test_names_and_size_are_required_and_only_size_enters_contract(self):
        profile = _make_qualified_fabric(scale_up_domain="domain-64", scale_up_domain_size=7)
        self.assertEqual(profile.scale_up_domain, "domain-64")
        self.assertEqual(profile.to_contract_fabric(), {
            "scale_up_domain": 7,
            "scale_out_gbps_per_accel": 400.0,
            "oversubscription": 1.0,
            "checkpoint_gbps_per_accel": 25.0,
        })
        for field in ("scale_up_domain", "scale_up_domain_size", "scale_out_network"):
            with self.subTest(missing=field), self.assertRaises(TypeError):
                FabricProfile(**{k: v for k, v in vars(profile).items() if k != field})

        pod = CoherentPod("p", FabricStatus.QUALIFIED, PodRole.UNIFIED, profile)
        req = TEST_WORKLOAD_REQUIREMENTS
        self.assertEqual(pod.effective_fabric_status(req), (FabricStatus.REFUSED, "scale_up_domain"))
        self.assertEqual(pod.useful_accelerator_capacity(req), 0.0)
        pod.fabric_profile = _make_qualified_fabric(scale_up_domain="domain-1", scale_up_domain_size=8)
        self.assertEqual(pod.effective_fabric_status(req), (FabricStatus.QUALIFIED, None))

    def test_invalid_names_and_sizes_exclude_capacity_fall_back_and_recover(self):
        req = TEST_WORKLOAD_REQUIREMENTS
        request = InferenceRequest("probe", "cached")
        fallback = CoherentPod("b", FabricStatus.QUALIFIED, PodRole.UNIFIED,
                               _make_qualified_fabric(assumptions_date="2024-06-01"))
        invalid_names = (
            "", "   ", " \t", True, None, "\u200b", "\ufeff", "\ud800", "\udfff",
            "domain\0x", "A\nB", "Net\u202eLink", "X\u200dY", "\rNDR", "NVLink\t",
            "A\u2028B", "A\x7fB", "\ufe0f", " \u034f ",
        )
        cases = [
            ("scale_up_domain", "scale_up_domain_name_invalid", (*invalid_names, 8)),
            ("scale_out_network", "scale_out_network_name_invalid", (*invalid_names, 400)),
            ("scale_up_domain_size", "fabric_invalid", (0, True, 8.0, "8", None)),
        ]
        for field, reason, values in cases:
            for value in values:
                with self.subTest(field=field, value=value):
                    primary = CoherentPod(
                        "a", FabricStatus.QUALIFIED, PodRole.UNIFIED,
                        _make_qualified_fabric(**{field: value}), kv_prefix_hashes={"cached"},
                    )
                    self.assertEqual(primary.useful_accelerator_capacity(req), 0.0)
                    self.assertEqual(primary.effective_fabric_status({}),
                                     (FabricStatus.REFUSED, "empty_requirements"))
                    with self.assertRaises(NoEligiblePodError) as error:
                        DynamicLoadBalancer([primary]).route(request, req)
                    self.assertEqual(error.exception.rejected_pods, {"a": reason})

                    router = DynamicLoadBalancer([primary, fallback])
                    summary = router.fleet_capacity_summary(req)
                    self.assertEqual(summary["refused_pod_reasons"], {"a": reason})
                    self.assertEqual(summary["pod_assumptions_dates"], {"b": "2024-06-01"})
                    self.assertEqual(summary["useful_coherent_accelerator_capacity"],
                                     fallback.useful_accelerator_capacity(req))
                    route = router.route(request, req)
                    self.assertEqual(route.selected_pod_id, "b")
                    self.assertEqual(route.rejected_pods, {"a": reason})
                    self.assertEqual(route.assumptions_date, "2024-06-01")

                    primary.fabric_profile = _make_qualified_fabric()
                    recovered = router.route(request, req)
                    self.assertEqual(recovered.selected_pod_id, "a")
                    self.assertEqual(recovered.rejected_pods, {})
                    self.assertEqual(recovered.evidence_class, "SIMULATED")
                    self.assertEqual(recovered.assumptions_date, ASSUMPTIONS_DATE)

    def test_printable_unicode_names_recover_without_changing_numeric_gates(self):
        req = TEST_WORKLOAD_REQUIREMENTS
        profile = _make_qualified_fabric(scale_up_domain="NV\u200bLink", scale_out_network="réseau 甲")
        pod = CoherentPod("p", FabricStatus.QUALIFIED, PodRole.UNIFIED, profile)
        router = DynamicLoadBalancer([pod])
        request = InferenceRequest("probe", "")
        with self.assertRaises(NoEligiblePodError) as failure:
            router.route(request, req)
        self.assertEqual(failure.exception.rejected_pods, {"p": "scale_up_domain_name_invalid"})
        pod.fabric_profile = _make_qualified_fabric(
            scale_up_domain="domaine β", scale_out_network="re\u0301seau 甲",
        )
        self.assertEqual(pod.fabric_profile.to_contract_fabric(), profile.to_contract_fabric())
        self.assertEqual(router.route(request, req).selected_pod_id, "p")
        self.assertGreater(pod.useful_accelerator_capacity(req), 0.0)

    def test_invalid_label_does_not_mask_existing_refusals(self):
        for changes, reason in [
            ({"scale_up_domain_size": 1}, "scale_up_domain"),
            ({"assumptions_date": ""}, "assumptions_date_missing"),
            ({"is_single_coherent_site": False}, "multi_site_fabric_refused"),
        ]:
            with self.subTest(changes=changes):
                profile = _make_qualified_fabric(scale_up_domain="", **changes)
                pod = CoherentPod("p", FabricStatus.QUALIFIED, PodRole.UNIFIED, profile)
                self.assertEqual(pod.effective_fabric_status(TEST_WORKLOAD_REQUIREMENTS),
                                 (FabricStatus.REFUSED, reason))


class TestStep2Regressions(unittest.TestCase):
    """Step 2 regressions: must FAIL at 3ecaf28 and PASS under Contract v1."""

    def test_step2_regression_1_scale_out_refusal(self) -> None:
        """Fabric (oversub=8.0, scale_out=25, checkpoint=1.0, domain=8) with (1, 100, 0.0) -> scale_out."""
        pod = CoherentPod(
            pod_id="pod-slow-scaleout",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            fabric_profile=FabricProfile(
                scale_up_domain="NVLink5/NVSwitch",
                scale_up_domain_size=8,
                scale_out_gbps_per_accel=25,
                oversubscription=8.0,
                checkpoint_gbps_per_accel=1.0,
                is_single_coherent_site=True,
                scale_out_network="Oversubscribed-Ethernet-25G",
                assumptions_date=ASSUMPTIONS_DATE,
            ),
        )
        reqs = {
            "min_scale_up_domain": 1,
            "min_scale_out_gbps_per_accel": 100,
            "min_checkpoint_gbps_per_accel": 0.0,
        }
        status, reason = pod.effective_fabric_status(reqs)
        self.assertEqual(status, FabricStatus.REFUSED)
        self.assertEqual(reason, "scale_out")
        self.assertEqual(pod.useful_accelerator_capacity(reqs), 0.0)

        lb = DynamicLoadBalancer([pod])
        with self.assertRaises(NoEligiblePodError) as ctx:
            lb.route(InferenceRequest(request_id="req-r1", prefix_hash="p"), reqs)
        self.assertEqual(ctx.exception.rejected_pods["pod-slow-scaleout"], "scale_out")

    def test_step2_regression_2_oversubscription_limit_refusal(self) -> None:
        """Dispatch with (1, 0.0, 0.0, max_oversubscription=4.0) on same fabric -> oversubscription_limit."""
        pod = CoherentPod(
            pod_id="pod-oversub-8x",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            fabric_profile=FabricProfile(
                scale_up_domain="NVLink5/NVSwitch",
                scale_up_domain_size=8,
                scale_out_gbps_per_accel=25,
                oversubscription=8.0,
                checkpoint_gbps_per_accel=1.0,
                is_single_coherent_site=True,
                scale_out_network="Oversubscribed-Ethernet-25G",
                assumptions_date=ASSUMPTIONS_DATE,
            ),
        )
        reqs = {
            "min_scale_up_domain": 1,
            "min_scale_out_gbps_per_accel": 0.0,
            "min_checkpoint_gbps_per_accel": 0.0,
            "max_oversubscription": 4.0,
        }
        status, reason = pod.effective_fabric_status(reqs)
        self.assertEqual(status, FabricStatus.REFUSED)
        self.assertEqual(reason, "oversubscription_limit")

        lb = DynamicLoadBalancer([pod])
        with self.assertRaises(NoEligiblePodError) as ctx:
            lb.route(InferenceRequest(request_id="req-r2", prefix_hash="p"), reqs)
        self.assertEqual(ctx.exception.rejected_pods["pod-oversub-8x"], "oversubscription_limit")

    def test_step2_regression_3_empty_and_none_requirements_refused(self) -> None:
        """Passing None or {} for requirements is refused with empty_requirements."""
        pod = CoherentPod(
            pod_id="pod-healthy",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            fabric_profile=_make_qualified_fabric(),
        )
        lb = DynamicLoadBalancer([pod])
        req = InferenceRequest(request_id="req-empty", prefix_hash="p")

        for empty_reqs in (None, {}):
            with self.subTest(requirements=empty_reqs):
                status, reason = pod.effective_fabric_status(empty_reqs)
                self.assertEqual(status, FabricStatus.REFUSED)
                self.assertEqual(reason, "empty_requirements")
                self.assertEqual(pod.useful_accelerator_capacity(empty_reqs), 0.0)

                summary = lb.fleet_capacity_summary(empty_reqs)
                self.assertEqual(summary["useful_coherent_accelerator_capacity"], 0.0)
                self.assertEqual(summary["refused_pod_reasons"]["pod-healthy"], "empty_requirements")

                with self.assertRaises(NoEligiblePodError) as ctx:
                    lb.route(req, empty_reqs)
                self.assertEqual(ctx.exception.rejected_pods["pod-healthy"], "empty_requirements")

                with self.assertRaises(NoEligiblePodError) as sim_ctx:
                    simulate_workload_vs_round_robin(
                        num_requests=2,
                        seed=42,
                        workload_requirements=empty_reqs,
                    )
                self.assertTrue(
                    all(r == "empty_requirements" for r in sim_ctx.exception.rejected_pods.values())
                )


class TestPodAssumptionsDate(unittest.TestCase):
    @staticmethod
    def pod(name, date):
        return CoherentPod(
            pod_id=name, role=PodRole.UNIFIED, fabric_status=FabricStatus.QUALIFIED,
            fabric_profile=_make_qualified_fabric(assumptions_date=date),
            accelerator_count=8, goodput_efficiency=0.93, rdma_congestion_ratio=0.08,
        )

    def test_invalid_dates_are_refused_before_capacity_or_routing_then_recover(self):
        today = dt.datetime.now(dt.timezone.utc).date()
        cases = [
            ("assumptions_date_missing", (None, "", "  ")),
            ("assumptions_date_invalid", (True, 20261207, "20261207", "2024-W01", "2026-02-29",
                                          " 2024-02-29", "2024-02-29T00:00:00Z")),
            ("assumptions_date_future", ("2099-01-01", (today + dt.timedelta(days=1)).isoformat())),
        ]
        request = InferenceRequest("date-probe", "")
        req = TEST_WORKLOAD_REQUIREMENTS
        for reason, dates in cases:
            for value in dates:
                with self.subTest(value=value):
                    pod = self.pod("p", value)
                    router = DynamicLoadBalancer([pod])
                    self.assertEqual(pod.effective_fabric_status(req), (FabricStatus.REFUSED, reason))
                    self.assertEqual(pod.useful_accelerator_capacity(req), 0.0)
                    summary = router.fleet_capacity_summary(req)
                    self.assertEqual(summary["raw_accelerator_count"], 8)
                    self.assertEqual(summary["useful_coherent_accelerator_capacity"], 0.0)
                    self.assertEqual(summary["refused_pod_ids"], ["p"])
                    self.assertEqual(summary["refused_pod_reasons"], {"p": reason})
                    self.assertIsNone(summary["assumptions_date"])
                    self.assertEqual(summary["pod_assumptions_dates"], {})
                    with self.assertRaises(NoEligiblePodError) as failure:
                        router.route(request, req)
                    self.assertEqual(failure.exception.rejected_pods, {"p": reason})
                    pod.fabric_profile = _make_qualified_fabric(assumptions_date=today.isoformat())
                    self.assertEqual(router.route(request, req).assumptions_date, today.isoformat())
                    self.assertEqual(router.fleet_capacity_summary(req)["useful_coherent_accelerator_capacity"], 7.1424)

    def test_fleet_and_route_report_dates_of_actual_contributors(self):
        invalid = self.pod("a-invalid", "2099-01-01")
        eligible = self.pod("b-eligible", "2024-06-30")
        older = self.pod("c-older", "2024-02-29")
        router = DynamicLoadBalancer([older, invalid, eligible])
        req = TEST_WORKLOAD_REQUIREMENTS
        summary = router.fleet_capacity_summary(req)
        self.assertEqual(summary["raw_accelerator_count"], 24)
        self.assertEqual(summary["useful_coherent_accelerator_capacity"], 2 * eligible.useful_accelerator_capacity(req))
        self.assertEqual(summary["refused_pod_ids"], ["a-invalid"])
        self.assertEqual(summary["pod_assumptions_dates"], {"b-eligible": "2024-06-30", "c-older": "2024-02-29"})
        self.assertEqual(summary["assumptions_date"], "2024-02-29")
        decision = router.route(InferenceRequest("date-probe", ""), req)
        self.assertEqual(decision.selected_pod_id, "b-eligible")
        self.assertEqual(decision.assumptions_date, "2024-06-30")
        self.assertEqual(decision.rejected_pods, {"a-invalid": "assumptions_date_future"})
        self.assertEqual(invalid.effective_fabric_status({}), (FabricStatus.REFUSED, "empty_requirements"))


class TestFabricQualificationCallSites(unittest.TestCase):
    """Every fabric-qualification function/method in capacity/dispatch must call check_workload_requirements."""

    # Complete audited inventory of every function/method in capacity/dispatch returning
    # or gating on a fabric-qualification result.
    AUDITED_QUALIFICATION_CALL_SITES = frozenset(
        {
            "CoherentPod.effective_fabric_status",
            "CoherentPod.useful_accelerator_capacity",
            "DynamicLoadBalancer.fleet_capacity_summary",
            "DynamicLoadBalancer.route",
            "_simulate_ttft_ms",
            "simulate_workload_vs_round_robin",
        }
    )

    def test_every_call_site_invokes_check_workload_requirements(self) -> None:
        pod = CoherentPod(
            pod_id="pod-spy",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            fabric_profile=_make_qualified_fabric(),
        )
        lb = DynamicLoadBalancer([pod])
        req = InferenceRequest(request_id="req-spy", prefix_hash="p", stage=PodRole.UNIFIED)

        call_site_invocations = {
            "CoherentPod.effective_fabric_status": lambda: pod.effective_fabric_status(
                TEST_WORKLOAD_REQUIREMENTS
            ),
            "CoherentPod.useful_accelerator_capacity": lambda: pod.useful_accelerator_capacity(
                TEST_WORKLOAD_REQUIREMENTS
            ),
            "DynamicLoadBalancer.fleet_capacity_summary": lambda: lb.fleet_capacity_summary(
                TEST_WORKLOAD_REQUIREMENTS
            ),
            "DynamicLoadBalancer.route": lambda: lb.route(req, TEST_WORKLOAD_REQUIREMENTS),
            "_simulate_ttft_ms": lambda: dynamic_router._simulate_ttft_ms(
                pod=pod,
                request=req,
                kv_hit=False,
                role_exact_match=True,
                rng=dynamic_router.random.Random(1),
                workload_requirements=TEST_WORKLOAD_REQUIREMENTS,
            ),
            "simulate_workload_vs_round_robin": lambda: simulate_workload_vs_round_robin(
                num_requests=4,
                seed=7,
                workload_requirements=SIMULATION_DISPATCH_REQUIREMENTS,
            ),
        }

        self.assertEqual(set(call_site_invocations.keys()), self.AUDITED_QUALIFICATION_CALL_SITES)

        for name, fn in call_site_invocations.items():
            with self.subTest(call_site=name):
                with mock.patch.object(
                    dynamic_router,
                    "check_workload_requirements",
                    wraps=check_workload_requirements,
                ) as spy:
                    fn()
                    self.assertGreaterEqual(
                        spy.call_count,
                        1,
                        f"{name} did not call check_workload_requirements",
                    )

    def test_no_unaudited_fabric_qualification_functions_in_package(self) -> None:
        """AST scan: no other function/method in capacity/dispatch performs fabric qualification."""
        discovered_fabric_funcs: set[str] = set()
        direct_gate_callers: set[str] = set()

        for py_path in sorted(_DISPATCH_DIR.glob("*.py")):
            if py_path.name.startswith("test_") or py_path.name in {
                "__init__.py",
                "fabric_contract.py",
            }:
                continue
            tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))

            class _Visitor(ast.NodeVisitor):
                def __init__(self) -> None:
                    self.class_stack: list[str] = []

                def visit_ClassDef(self, node: ast.ClassDef) -> None:
                    self.class_stack.append(node.name)
                    self.generic_visit(node)
                    self.class_stack.pop()

                def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
                    qualname = (
                        f"{self.class_stack[-1]}.{node.name}" if self.class_stack else node.name
                    )
                    if node.name in {"__init__", "__post_init__", "to_contract_fabric"}:
                        return
                    if node.name in {"_make_simulation_fabric", "_build_simulation_fleet"}:
                        return
                    refs_fabric = False
                    calls_contract = False
                    for sub in ast.walk(node):
                        if isinstance(sub, ast.Name) and sub.id in {
                            "FabricStatus",
                            "check_workload_requirements",
                        }:
                            refs_fabric = True
                        if isinstance(sub, ast.Attribute) and sub.attr in {
                            "effective_fabric_status",
                            "fabric_profile",
                            "fabric_status",
                        }:
                            refs_fabric = True
                        if (
                            isinstance(sub, ast.Call)
                            and isinstance(sub.func, ast.Name)
                            and sub.func.id == "check_workload_requirements"
                        ):
                            calls_contract = True
                    if refs_fabric:
                        discovered_fabric_funcs.add(qualname)
                    if calls_contract:
                        direct_gate_callers.add(qualname)

            _Visitor().visit(tree)

        self.assertIn("CoherentPod.effective_fabric_status", direct_gate_callers)
        self.assertEqual(
            discovered_fabric_funcs,
            self.AUDITED_QUALIFICATION_CALL_SITES,
            f"Unaudited fabric-qualification functions detected: "
            f"{discovered_fabric_funcs ^ self.AUDITED_QUALIFICATION_CALL_SITES}",
        )


class TestDimaggiDispatch(unittest.TestCase):
    """Comprehensive unittest suite for DIMAGGI Dispatch."""

    def test_kv_prefix_hit_routing(self) -> None:
        """Router prefers a qualified pod with a warm KV-cache prefix hit."""
        cold_pod = CoherentPod(
            pod_id="pod-prefill-cold",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.PREFILL,
            fabric_profile=_make_qualified_fabric(),
            kv_prefix_hashes={"other-prefix"},
            queue_depth=2,
            rdma_congestion_ratio=0.05,
        )
        warm_pod = CoherentPod(
            pod_id="pod-prefill-warm",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.PREFILL,
            fabric_profile=_make_qualified_fabric(),
            kv_prefix_hashes={"tenant-finance-prompt-v2"},
            queue_depth=6,
            rdma_congestion_ratio=0.10,
        )
        lb = DynamicLoadBalancer([cold_pod, warm_pod])
        req = InferenceRequest(
            request_id="req-kv-1",
            prefix_hash="tenant-finance-prompt-v2",
            stage=PodRole.PREFILL,
        )
        decision = lb.route(req, TEST_WORKLOAD_REQUIREMENTS)
        self.assertEqual(decision.selected_pod_id, "pod-prefill-warm")
        self.assertTrue(decision.kv_cache_hit)
        self.assertTrue(decision.role_exact_match)
        self.assertEqual(decision.evidence_class, EVIDENCE_CLASS)

    def test_pd_disaggregation_routing(self) -> None:
        """Prefill routes to prefill pods, decode to decode pods, rejecting strict mismatches."""
        prefill_pod = CoherentPod(
            pod_id="pod-p1",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.PREFILL,
            fabric_profile=_make_qualified_fabric(),
            queue_depth=4,
            rdma_congestion_ratio=0.10,
        )
        decode_pod = CoherentPod(
            pod_id="pod-d1",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.DECODE,
            fabric_profile=_make_qualified_fabric(),
            queue_depth=4,
            rdma_congestion_ratio=0.10,
        )
        unified_pod = CoherentPod(
            pod_id="pod-u1",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            fabric_profile=_make_qualified_fabric(),
            queue_depth=4,
            rdma_congestion_ratio=0.10,
        )
        lb = DynamicLoadBalancer([prefill_pod, decode_pod, unified_pod])

        prefill_dec = lb.route(
            InferenceRequest(request_id="r-p", prefix_hash="p", stage=PodRole.PREFILL),
            TEST_WORKLOAD_REQUIREMENTS,
        )
        self.assertEqual(prefill_dec.selected_pod_id, "pod-p1")
        self.assertTrue(prefill_dec.role_exact_match)
        self.assertIn("pod-d1", prefill_dec.rejected_pods)
        self.assertIn("role_mismatch", prefill_dec.rejected_pods["pod-d1"])

        decode_dec = lb.route(
            InferenceRequest(request_id="r-d", prefix_hash="d", stage=PodRole.DECODE),
            TEST_WORKLOAD_REQUIREMENTS,
        )
        self.assertEqual(decode_dec.selected_pod_id, "pod-d1")
        self.assertTrue(decode_dec.role_exact_match)
        self.assertIn("pod-p1", decode_dec.rejected_pods)
        self.assertIn("role_mismatch", decode_dec.rejected_pods["pod-p1"])

    def test_automatic_exclusion_of_refused_and_degraded_pods(self) -> None:
        """REFUSED, multi-site, and DEGRADED pods are excluded by default."""
        refused_pod = CoherentPod(
            pod_id="pod-refused",
            fabric_status=FabricStatus.REFUSED,
            role=PodRole.UNIFIED,
            fabric_profile=_make_qualified_fabric(),
            kv_prefix_hashes={"hot-prefix"},
        )
        multisite_pod = CoherentPod(
            pod_id="pod-multisite",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            fabric_profile=_make_qualified_fabric(is_single_coherent_site=False),
            kv_prefix_hashes={"hot-prefix"},
        )
        degraded_pod = CoherentPod(
            pod_id="pod-degraded",
            fabric_status=FabricStatus.DEGRADED,
            role=PodRole.UNIFIED,
            fabric_profile=_make_qualified_fabric(),
            kv_prefix_hashes={"hot-prefix"},
        )
        lb = DynamicLoadBalancer([refused_pod, multisite_pod, degraded_pod])

        # Multi-site capacity must count as 0 useful coherent accelerators.
        self.assertEqual(multisite_pod.useful_accelerator_capacity(TEST_WORKLOAD_REQUIREMENTS), 0.0)
        self.assertEqual(refused_pod.useful_accelerator_capacity(TEST_WORKLOAD_REQUIREMENTS), 0.0)

        # Default request refuses all three.
        with self.assertRaises(NoEligiblePodError) as ctx:
            lb.route(
                InferenceRequest(
                    request_id="req-strict",
                    prefix_hash="hot-prefix",
                    stage=PodRole.UNIFIED,
                    allow_degraded_fabric=False,
                ),
                TEST_WORKLOAD_REQUIREMENTS,
            )
        self.assertEqual(ctx.exception.rejected_pods["pod-refused"], "fabric_refused")
        self.assertEqual(ctx.exception.rejected_pods["pod-multisite"], "multi_site_fabric_refused")
        self.assertEqual(ctx.exception.rejected_pods["pod-degraded"], "fabric_degraded_not_allowed")

        # Explicitly allowing degraded still refuses REFUSED and multi-site pods.
        dec = lb.route(
            InferenceRequest(
                request_id="req-degraded-ok",
                prefix_hash="hot-prefix",
                stage=PodRole.UNIFIED,
                allow_degraded_fabric=True,
            ),
            TEST_WORKLOAD_REQUIREMENTS,
        )
        self.assertEqual(dec.selected_pod_id, "pod-degraded")
        self.assertEqual(dec.fabric_status, FabricStatus.DEGRADED)
        self.assertIn("pod-refused", dec.rejected_pods)
        self.assertIn("pod-multisite", dec.rejected_pods)

    def test_degraded_opt_in_requires_a_boolean_and_is_per_request(self) -> None:
        fabric = _make_qualified_fabric()
        lb = DynamicLoadBalancer([
            CoherentPod("warm", FabricStatus.DEGRADED, PodRole.UNIFIED, fabric, {"prefix"}),
            CoherentPod("cold", FabricStatus.QUALIFIED, PodRole.UNIFIED, fabric),
        ])
        for invalid in ("false", "true", "", 1, 0, 1.0, None, [], {"allow": True}):
            with self.subTest(invalid=invalid):
                with self.assertRaisesRegex(RoutingValidationError, "allow_degraded_fabric must be a boolean"):
                    InferenceRequest("bad", "prefix", allow_degraded_fabric=invalid)

        for flag, expected in ((False, "cold"), (True, "warm"), (False, "cold")):
            request = InferenceRequest("retry", "prefix", allow_degraded_fabric=flag)
            decision = lb.route(request, TEST_WORKLOAD_REQUIREMENTS)
            self.assertEqual(decision.selected_pod_id, expected)
            if not flag:
                self.assertEqual(decision.rejected_pods, {"warm": "fabric_degraded_not_allowed"})
        default = lb.route(InferenceRequest("default", "prefix"), TEST_WORKLOAD_REQUIREMENTS)
        self.assertEqual(default.selected_pod_id, "cold")

    def test_circuit_breaker_trip_and_recovery(self) -> None:
        """Repeated SLO timeouts trip OPEN; pod is bypassed until recovery succeeds."""
        cb = CircuitBreaker(failure_threshold=2, recovery_timeout_s=20.0)
        primary = CoherentPod(
            pod_id="pod-primary",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.PREFILL,
            fabric_profile=_make_qualified_fabric(),
            kv_prefix_hashes={"shared-prefix"},
            circuit_breaker=cb,
        )
        backup = CoherentPod(
            pod_id="pod-backup",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.PREFILL,
            fabric_profile=_make_qualified_fabric(),
            kv_prefix_hashes=set(),
        )
        lb = DynamicLoadBalancer([primary, backup])

        # Two consecutive SLO timeouts trip primary OPEN at t=10.0.
        self.assertEqual(
            lb.record_outcome("pod-primary", observed_ttft_ms=250.0, slo_ttft_ms=100.0, now_s=5.0),
            CircuitState.CLOSED,
        )
        self.assertEqual(
            lb.record_outcome("pod-primary", observed_ttft_ms=260.0, slo_ttft_ms=100.0, now_s=10.0),
            CircuitState.OPEN,
        )
        self.assertEqual(cb.trip_count, 1)

        # At t=15.0 (< 10 + 20), primary is skipped with circuit_breaker_open.
        dec_open = lb.route(
            InferenceRequest(
                request_id="req-bypass",
                prefix_hash="shared-prefix",
                stage=PodRole.PREFILL,
                timestamp_s=15.0,
            ),
            TEST_WORKLOAD_REQUIREMENTS,
        )
        self.assertEqual(dec_open.selected_pod_id, "pod-backup")
        self.assertEqual(dec_open.rejected_pods["pod-primary"], "circuit_breaker_open")

        # At t=31.0 (>= 10 + 20), circuit transitions to HALF_OPEN and primary is eligible again.
        self.assertEqual(cb.state_at(31.0), CircuitState.HALF_OPEN)
        dec_half = lb.route(
            InferenceRequest(
                request_id="req-probe",
                prefix_hash="shared-prefix",
                stage=PodRole.PREFILL,
                timestamp_s=31.0,
            ),
            TEST_WORKLOAD_REQUIREMENTS,
        )
        self.assertEqual(dec_half.selected_pod_id, "pod-primary")

        # Probe succeeds -> circuit closes cleanly.
        state_after = lb.record_outcome(
            "pod-primary", observed_ttft_ms=40.0, slo_ttft_ms=100.0, now_s=32.0
        )
        self.assertEqual(state_after, CircuitState.CLOSED)

    def test_non_finite_and_negative_input_refusal(self) -> None:
        """NaN, Inf, -Inf, and negative numeric values are rejected fail-closed."""
        for bad_val in (math.nan, math.inf, -math.inf, -0.1):
            with self.assertRaises(RoutingValidationError):
                CoherentPod(
                    pod_id="pod-bad-rdma",
                    fabric_status=FabricStatus.QUALIFIED,
                    role=PodRole.UNIFIED,
                    fabric_profile=_make_qualified_fabric(),
                    rdma_congestion_ratio=bad_val,
                )
            with self.assertRaises(RoutingValidationError):
                InferenceRequest(
                    request_id="req-bad-slo",
                    prefix_hash="x",
                    slo_ttft_ms=bad_val,
                )
            bad_fabric_pod = CoherentPod(
                pod_id="pod-bad-fabric",
                fabric_status=FabricStatus.QUALIFIED,
                role=PodRole.UNIFIED,
                fabric_profile=_make_qualified_fabric(scale_out_gbps_per_accel=bad_val),
            )
            self.assertEqual(
                bad_fabric_pod.effective_fabric_status(TEST_WORKLOAD_REQUIREMENTS),
                (FabricStatus.REFUSED, "fabric_invalid"),
            )

        with self.assertRaises(RoutingValidationError):
            CoherentPod(
                pod_id="pod-neg-q",
                fabric_status=FabricStatus.QUALIFIED,
                role=PodRole.UNIFIED,
                fabric_profile=_make_qualified_fabric(),
                queue_depth=-1,
            )

        pod = CoherentPod(
            pod_id="pod-ok",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            fabric_profile=_make_qualified_fabric(),
        )
        lb = DynamicLoadBalancer([pod])
        with self.assertRaises(RoutingValidationError):
            lb.record_outcome("pod-ok", observed_ttft_ms=math.nan, slo_ttft_ms=100.0, now_s=1.0)

    def test_rdma_congestion_and_queue_depth_avoidance(self) -> None:
        """Among equal-role, equal-cache pods, router avoids congested RDMA links."""
        congested = CoherentPod(
            pod_id="pod-congested",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.DECODE,
            fabric_profile=_make_qualified_fabric(),
            queue_depth=28,
            rdma_congestion_ratio=0.75,
        )
        clean = CoherentPod(
            pod_id="pod-clean",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.DECODE,
            fabric_profile=_make_qualified_fabric(),
            queue_depth=3,
            rdma_congestion_ratio=0.05,
        )
        lb = DynamicLoadBalancer([congested, clean])
        dec = lb.route(
            InferenceRequest(request_id="req-clean", prefix_hash="cold", stage=PodRole.DECODE),
            TEST_WORKLOAD_REQUIREMENTS,
        )
        self.assertEqual(dec.selected_pod_id, "pod-clean")

    def test_zero_round_robin_goodput_has_no_relative_change(self) -> None:
        for seed, expected in ((5, 1625.44), (20, 0.0)):
            with self.subTest(seed=seed):
                result = simulate_workload_vs_round_robin(num_requests=1, seed=seed)
                report = json.loads(json.dumps(result, allow_nan=False))
                self.assertEqual(report["round_robin"]["goodput_tokens_per_s"], 0.0)
                self.assertEqual(report["dispatch"]["goodput_tokens_per_s"], expected)
                deltas = report["deltas"]
                self.assertIsNone(deltas["goodput_delta_pct"])
                self.assertEqual(deltas["goodput_delta_pct_reason"], "zero_round_robin_goodput")
                self.assertEqual(deltas["goodput_delta_tokens_per_s"], expected)

    def test_positive_round_robin_goodput_preserves_percentage_and_fields(self) -> None:
        for seed, expected in ((0, 0.22), (177, -100.0)):
            with self.subTest(seed=seed):
                result = simulate_workload_vs_round_robin(num_requests=1, seed=seed)
                self.assertGreater(result["round_robin"]["goodput_tokens_per_s"], 0.0)
                deltas = result["deltas"]
                self.assertEqual(deltas["goodput_delta_pct"], expected)
                self.assertNotIn("goodput_delta_pct_reason", deltas)
                self.assertNotIn("goodput_delta_tokens_per_s", deltas)

    def test_deterministic_benchmark_beats_naive_round_robin(self) -> None:
        """DIMAGGI Dispatch deterministically beats naive round-robin on KV hit rate and p99 TTFT."""
        run1 = simulate_workload_vs_round_robin(
            num_requests=200,
            seed=42,
            workload_requirements=SIMULATION_DISPATCH_REQUIREMENTS,
        )
        run2 = simulate_workload_vs_round_robin(
            num_requests=200,
            seed=42,
            workload_requirements=SIMULATION_DISPATCH_REQUIREMENTS,
        )

        # Deterministic reproducibility
        self.assertEqual(run1, run2)
        self.assertEqual(run1["evidence_class"], "SIMULATED")
        self.assertEqual(run1["contract_version"], 1)

        # DIMAGGI Dispatch strictly beats naive round-robin
        self.assertGreater(
            run1["dispatch"]["kv_cache_hit_rate"],
            run1["round_robin"]["kv_cache_hit_rate"],
        )
        self.assertLess(
            run1["dispatch"]["p99_ttft_ms"],
            run1["round_robin"]["p99_ttft_ms"],
        )
        self.assertGreaterEqual(
            run1["dispatch"]["slo_pass_rate"],
            run1["round_robin"]["slo_pass_rate"],
        )
        self.assertGreater(run1["deltas"]["goodput_delta_pct"], 0.0)
        self.assertEqual(run1["dispatch"]["refused_pod_routes"], 0)
        self.assertGreater(run1["round_robin"]["refused_pod_routes"], 0)

    def test_circuit_breaker_pure_read_and_stale_timestamp_replay(self) -> None:
        """Reading eligibility never mutates state; stale outcomes cannot close or re-trip."""
        cb = CircuitBreaker(failure_threshold=1, recovery_timeout_s=30.0)
        self.assertEqual(cb.record_timeout(40.0), CircuitState.OPEN)
        self.assertEqual(cb.trip_count, 1)

        # Pure read at t=70.0 returns HALF_OPEN without mutating internal state.
        self.assertTrue(cb.allow_request(70.0))
        self.assertEqual(cb.state_at(69.0), CircuitState.OPEN)
        self.assertFalse(cb.allow_request(69.0))

        # Stale success at t=50.0 (< 40 + 30) and stale timeout at t=60.0 are ignored.
        self.assertEqual(cb.record_success(50.0), CircuitState.OPEN)
        self.assertEqual(cb.state_at(69.0), CircuitState.OPEN)
        self.assertEqual(cb.record_timeout(60.0), CircuitState.OPEN)
        self.assertEqual(cb.trip_count, 1)

        # Post-cooldown probe failure at t=70.0 re-opens until t=100.0.
        self.assertEqual(cb.record_timeout(70.0), CircuitState.OPEN)
        self.assertEqual(cb.trip_count, 2)
        self.assertEqual(cb.state_at(99.0), CircuitState.OPEN)
        self.assertEqual(cb.record_success(99.0), CircuitState.OPEN)

        # Post-cooldown probe success at t=100.0 closes the breaker cleanly.
        self.assertEqual(cb.state_at(100.0), CircuitState.HALF_OPEN)
        self.assertEqual(cb.record_success(100.0), CircuitState.CLOSED)
        # Stale timeout stamped before recovery (t=80.0 < 100.0) is ignored.
        self.assertEqual(cb.record_timeout(80.0), CircuitState.CLOSED)
        self.assertEqual(cb.trip_count, 2)

    def test_mutated_pod_telemetry_refused_without_poisoning_fleet(self) -> None:
        """Corrupted runtime telemetry yields 0 useful capacity and isolates healthy siblings."""
        pod_bad = CoherentPod(
            pod_id="pod-bad",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            fabric_profile=_make_qualified_fabric(),
            accelerator_count=8,
            goodput_efficiency=0.92,
        )
        pod_ok = CoherentPod(
            pod_id="pod-ok",
            fabric_status=FabricStatus.QUALIFIED,
            role=PodRole.UNIFIED,
            fabric_profile=_make_qualified_fabric(),
            accelerator_count=8,
            goodput_efficiency=0.92,
        )
        lb = DynamicLoadBalancer([pod_bad, pod_ok])
        healthy_single = pod_ok.useful_accelerator_capacity(TEST_WORKLOAD_REQUIREMENTS)
        self.assertEqual(healthy_single, 7.36)

        for attr, bad_val, expect_raw_none in (
            ("goodput_efficiency", 2.0, False),
            ("goodput_efficiency", float("nan"), False),
            ("rdma_congestion_ratio", -0.1, False),
            ("rdma_congestion_ratio", 1.5, False),
            ("queue_depth", -1, False),
            ("max_queue_depth", 0, False),
            ("accelerator_count", -8, True),
            ("accelerator_count", True, True),
        ):
            orig = getattr(pod_bad, attr)
            with self.subTest(attr=attr, bad_val=bad_val):
                setattr(pod_bad, attr, bad_val)
                try:
                    self.assertEqual(
                        pod_bad.effective_fabric_status(TEST_WORKLOAD_REQUIREMENTS),
                        (FabricStatus.REFUSED, "pod_telemetry_invalid"),
                    )
                    self.assertEqual(
                        pod_bad.useful_accelerator_capacity(TEST_WORKLOAD_REQUIREMENTS),
                        0.0,
                    )
                    summary = lb.fleet_capacity_summary(TEST_WORKLOAD_REQUIREMENTS)
                    self.assertEqual(summary["useful_coherent_accelerator_capacity"], healthy_single)
                    self.assertEqual(summary["refused_pod_reasons"]["pod-bad"], "pod_telemetry_invalid")
                    if expect_raw_none:
                        self.assertIsNone(summary["raw_accelerator_count"])
                    else:
                        self.assertEqual(summary["raw_accelerator_count"], 16)
                    dec = lb.route(
                        InferenceRequest(request_id="req-iso", prefix_hash="p"),
                        TEST_WORKLOAD_REQUIREMENTS,
                    )
                    self.assertEqual(dec.selected_pod_id, "pod-ok")
                    self.assertEqual(dec.rejected_pods["pod-bad"], "pod_telemetry_invalid")
                finally:
                    setattr(pod_bad, attr, orig)

        # Restoring valid telemetry recovers full fleet capacity.
        restored = lb.fleet_capacity_summary(TEST_WORKLOAD_REQUIREMENTS)
        self.assertEqual(restored["raw_accelerator_count"], 16)
        self.assertEqual(restored["useful_coherent_accelerator_capacity"], round(2 * healthy_single, 4))

    def test_simulation_request_count_upper_bound(self) -> None:
        """Unbounded synthetic request counts are rejected fail-closed."""
        with self.assertRaisesRegex(RoutingValidationError, "num_requests must be <="):
            simulate_workload_vs_round_robin(num_requests=dynamic_router.MAX_SIMULATION_REQUESTS + 1)


if __name__ == "__main__":
    unittest.main()
