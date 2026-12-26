"""Unit tests for Prefill/Decode disaggregation & coherent-cluster economics."""

from __future__ import annotations

import copy
import json
import unittest

from capacity.pd_disaggregation import (
    CoherentServingFabric,
    DatedParameter,
    ServingWorkloadSpec,
    build_reference_scenario,
    compare_serving_architectures,
    evaluate_serving_architecture,
    qualify_serving_fabric,
    serialize_report_json,
)

REF_DATE = "2026-12-26"
CLK_DATE = "2026-12-26"


def _make_fabric(**overrides):
    base, _ = build_reference_scenario(as_of="2026-12-01")
    params = {
        "fabric_id": base.fabric_id,
        "single_coherent_site": base.single_coherent_site,
        "accelerators": base.accelerators,
        "max_accelerators_per_fabric": base.max_accelerators_per_fabric,
        "scale_up_domain_size": base.scale_up_domain_size,
        "failure_domains": base.failure_domains,
        "scale_up_bw_gbps_unidir": base.scale_up_bw_gbps_unidir,
        "scale_out_bw_gbps": base.scale_out_bw_gbps,
        "scale_out_oversubscription": base.scale_out_oversubscription,
        "hbm_bw_tbps_per_accel": base.hbm_bw_tbps_per_accel,
        "kv_transfer_protocol": base.kv_transfer_protocol,
    }
    params.update(overrides)
    return CoherentServingFabric(**params)


def _make_workload(**overrides):
    _, base = build_reference_scenario(as_of="2026-12-01")
    params = base.to_dict()
    params.update(overrides)
    return ServingWorkloadSpec(**params)


class TestPDDisaggregationEconomics(unittest.TestCase):
    def test_disaggregated_pd_beats_colocated_and_naive_on_qualified_fabric(self):
        fabric, workload = build_reference_scenario(as_of="2026-12-01")
        report = compare_serving_architectures(
            fabric, workload, reference_date=REF_DATE, clock_date=CLK_DATE
        )
        self.assertEqual(report["evidence_class"], "SIMULATED")
        self.assertTrue(report["coherent_fabric_qualified"])
        self.assertEqual(report["refusal_reasons"], [])

        pd = report["architectures"]["intra_site_disaggregated_pd"]
        coloc = report["architectures"]["colocated_monolithic"]
        naive = report["architectures"]["naive_raw_gpu_pool"]

        self.assertTrue(pd["slo_met"])
        self.assertTrue(pd["kv_transfer_budget_met"])
        self.assertEqual(
            pd["prefill_accelerators"] + pd["decode_accelerators"],
            fabric.accelerators,
        )
        self.assertEqual(pd["colocated_accelerators"], 0)
        self.assertEqual(coloc["prefill_accelerators"], 0)
        self.assertEqual(coloc["decode_accelerators"], 0)
        self.assertEqual(coloc["colocated_accelerators"], fabric.accelerators)

        self.assertGreater(
            pd["tokens_per_minute_at_slo"], coloc["tokens_per_minute_at_slo"]
        )
        self.assertGreater(
            coloc["tokens_per_minute_at_slo"], naive["tokens_per_minute_at_slo"]
        )
        self.assertLess(
            pd["cost_per_million_useful_tokens_usd"],
            coloc["cost_per_million_useful_tokens_usd"],
        )
        self.assertTrue(report["summary"]["pd_beats_colocated_on_tpm"])
        self.assertTrue(report["summary"]["pd_beats_colocated_on_cost"])
        self.assertGreater(report["summary"]["equivalent_extra_raw_gpus_saved"], 0.0)
        self.assertGreater(
            report["summary"]["equivalent_extra_raw_gpus_saved_vs_naive"],
            report["summary"]["equivalent_extra_raw_gpus_saved"],
        )
        # Strict JSON serialization without NaN/Infinity
        serialized = serialize_report_json(report)
        self.assertEqual(json.loads(serialized)["input_digest"], report["input_digest"])

    def test_insufficient_scale_out_fabric_fails_qualification_cleanly(self):
        fabric = _make_fabric(
            scale_out_bw_gbps=DatedParameter(50.0, "weak-eth", "2026-12-01", "ASSUMPTION"),
            scale_out_oversubscription=DatedParameter(
                8.0, "oversub-tree", "2026-12-01", "ASSUMPTION"
            ),
        )
        workload = _make_workload()
        res = evaluate_serving_architecture(
            fabric, workload, reference_date=REF_DATE, clock_date=CLK_DATE
        )
        self.assertFalse(res["coherent_fabric_qualified"])
        self.assertEqual(res["tokens_per_minute_at_slo"], 0.0)
        self.assertIsNone(res["cost_per_million_useful_tokens_usd"])
        self.assertIsNotNone(res["zero_useful_output_reason"])
        joined = " ".join(res["refusal_reasons"])
        self.assertIn("scale_out_bw_below_minimum", joined)
        self.assertIn("scale_out_oversubscription_exceeded", joined)
        json.dumps(res, allow_nan=False)

    def test_kv_transfer_saturation_fails_budget_cleanly(self):
        # Fabric passes static minimums, but TCP + huge KV cache saturates intra-site BW
        fabric = _make_fabric(
            scale_out_bw_gbps=DatedParameter(
                25.0, "low-bw-eth", "2026-12-01", "ASSUMPTION"
            ),
            scale_out_oversubscription=DatedParameter(
                4.0, "4to1-tree", "2026-12-01", "ASSUMPTION"
            ),
            kv_transfer_protocol=DatedParameter(
                "ethernet_tcp", "tcp-stack", "2026-12-01", "ASSUMPTION"
            ),
        )
        workload = _make_workload(
            min_scale_out_bw_gbps=10.0,
            max_oversubscription=8.0,
            prompt_tokens=16384,
            kv_bytes_per_token=262_144,
        )
        res = evaluate_serving_architecture(
            fabric, workload, reference_date=REF_DATE, clock_date=CLK_DATE
        )
        self.assertFalse(res["kv_transfer_budget_met"])
        self.assertFalse(res["coherent_fabric_qualified"])
        self.assertGreater(
            res["kv_transfer_utilization_ratio"], workload.max_kv_fabric_utilization
        )
        self.assertEqual(res["tokens_per_minute_at_slo"], 0.0)
        self.assertIsNone(res["cost_per_million_useful_tokens_usd"])
        self.assertIn("kv_transfer_fabric_saturated", res["zero_useful_output_reason"])
        json.dumps(res, allow_nan=False)

    def test_multi_site_cross_site_disaggregation_refused(self):
        fabric = _make_fabric(single_coherent_site=False)
        workload = _make_workload()
        res = evaluate_serving_architecture(
            fabric, workload, reference_date=REF_DATE, clock_date=CLK_DATE
        )
        self.assertFalse(res["coherent_fabric_qualified"])
        self.assertEqual(res["tokens_per_minute_at_slo"], 0.0)
        self.assertIsNone(res["cost_per_million_useful_tokens_usd"])
        self.assertTrue(
            any("cross_site_disaggregation_refused" in r for r in res["refusal_reasons"])
        )
        json.dumps(res, allow_nan=False)

    def test_over_cap_fabric_refused(self):
        fabric = _make_fabric(accelerators=512, max_accelerators_per_fabric=256)
        workload = _make_workload()
        res = evaluate_serving_architecture(
            fabric, workload, reference_date=REF_DATE, clock_date=CLK_DATE
        )
        self.assertFalse(res["coherent_fabric_qualified"])
        self.assertEqual(res["tokens_per_minute_at_slo"], 0.0)
        self.assertIsNone(res["cost_per_million_useful_tokens_usd"])
        self.assertTrue(any("over_cap" in r for r in res["refusal_reasons"]))

    def test_scale_up_domain_exceeding_max_fabric_refused(self):
        with self.assertRaises(ValueError):
            _make_fabric(scale_up_domain_size=128, max_accelerators_per_fabric=64)

    def test_non_integer_domain_and_invalid_failure_domains_refused(self):
        with self.assertRaises(ValueError):
            _make_fabric(scale_up_domain_size=0.5)
        with self.assertRaises(ValueError):
            _make_fabric(accelerators=8.0)
        with self.assertRaises(ValueError):
            _make_fabric(failure_domains=(None,))
        with self.assertRaises(ValueError):
            _make_fabric(failure_domains=(" ",))
        with self.assertRaises(ValueError):
            _make_fabric(failure_domains=())
        with self.assertRaises(ValueError):
            _make_fabric(failure_domains=["rack-a"])

    def test_strict_bool_enforced_for_site_and_disaggregation_flags(self):
        with self.assertRaises(ValueError):
            _make_fabric(single_coherent_site="false")
        with self.assertRaises(ValueError):
            _make_fabric(single_coherent_site=1)
        with self.assertRaises(ValueError):
            _make_workload(enable_disaggregation="false")
        with self.assertRaises(ValueError):
            _make_workload(enable_disaggregation=0)

    def test_canonical_iso_dates_and_future_retrospective_guards(self):
        with self.assertRaises(ValueError):
            DatedParameter(400.0, "src", "2026-W23-1", "ASSUMPTION")
        with self.assertRaises(ValueError):
            DatedParameter(400.0, "src", "2026-02-30", "ASSUMPTION")
        with self.assertRaises(ValueError):
            DatedParameter(400.0, "   ", "2026-12-01", "ASSUMPTION")
        with self.assertRaises(ValueError):
            DatedParameter(400.0, "src", "2026-12-01", "MEASURED")

        # Hard clock_date future check (rejected even with retrospective flag)
        future_fabric = _make_fabric(
            scale_out_bw_gbps=DatedParameter(
                400.0, "future-spec", "2026-12-27", "ASSUMPTION"
            )
        )
        workload = _make_workload()
        with self.assertRaises(ValueError):
            qualify_serving_fabric(
                future_fabric,
                workload,
                reference_date="2026-12-26",
                clock_date="2026-12-26",
                allow_retrospective_assumptions=True,
            )

        # Retrospective assumption newer than reference_date (<= clock_date)
        retro_fabric = _make_fabric(
            scale_out_bw_gbps=DatedParameter(
                400.0, "later-spec", "2026-12-20", "ASSUMPTION"
            )
        )
        with self.assertRaises(ValueError):
            evaluate_serving_architecture(
                retro_fabric,
                workload,
                reference_date="2026-12-10",
                clock_date="2026-12-26",
                allow_retrospective_assumptions=False,
            )

        res = evaluate_serving_architecture(
            retro_fabric,
            workload,
            reference_date="2026-12-10",
            clock_date="2026-12-26",
            allow_retrospective_assumptions=True,
        )
        self.assertTrue(res["allow_retrospective_assumptions"])
        self.assertEqual(res["retrospective_parameters"], ["scale_out_bw_gbps"])
        self.assertTrue(res["assumptions_snapshot"]["allow_retrospective_assumptions"])

    def test_extreme_subnormal_nonfinite_and_bool_numeric_inputs_rejected(self):
        for bad_val in (1e-309, 5e-324, 1e308, float("nan"), float("inf"), True):
            with self.subTest(bad_val=bad_val):
                with self.assertRaises(ValueError):
                    _make_workload(prefill_fraction=bad_val)
                with self.assertRaises(ValueError):
                    _make_workload(hourly_cost_per_accelerator_usd=bad_val)
                with self.assertRaises(ValueError):
                    DatedParameter(bad_val, "src", "2026-12-01", "ASSUMPTION")

        with self.assertRaises(ValueError):
            _make_workload(prefill_fraction=0.0)
        with self.assertRaises(ValueError):
            _make_workload(prefill_fraction=1.0)

    def test_zero_useful_output_on_unmet_slo_returns_none_and_strict_json(self):
        fabric = _make_fabric()
        # Impossible TTFT SLO (1.0 ms) forces zero useful output at SLO
        workload = _make_workload(ttft_slo_ms=1.0)
        res = evaluate_serving_architecture(
            fabric, workload, reference_date=REF_DATE, clock_date=CLK_DATE
        )
        self.assertTrue(res["coherent_fabric_qualified"])
        self.assertFalse(res["slo_met"])
        self.assertEqual(res["tokens_per_minute_at_slo"], 0.0)
        self.assertEqual(res["useful_output_tokens_total"], 0.0)
        self.assertIsNone(res["cost_per_million_useful_tokens_usd"])
        self.assertIsNotNone(res["zero_useful_output_reason"])
        self.assertIn("slo_not_met", res["zero_useful_output_reason"])
        serialized = serialize_report_json(res)
        self.assertIsNone(json.loads(serialized)["cost_per_million_useful_tokens_usd"])

    def test_report_mutation_isolation_and_digest_determinism(self):
        fabric, workload = build_reference_scenario(as_of="2026-12-01")
        r1 = compare_serving_architectures(
            fabric, workload, reference_date=REF_DATE, clock_date=CLK_DATE
        )
        original_snapshot = copy.deepcopy(r1["assumptions_snapshot"])

        # Mutate returned nested structures aggressively
        r1["assumptions_snapshot"]["model_constants"]["hbm_roofline_efficiency"] = 999.0
        r1["assumptions_snapshot"]["fabric"]["accelerators"] = 999999
        r1["assumptions_snapshot"]["protocol_specs"]["rdma_nvlink_ib"]["efficiency"] = 0.01

        r2 = compare_serving_architectures(
            fabric, workload, reference_date=REF_DATE, clock_date=CLK_DATE
        )
        self.assertEqual(r2["assumptions_snapshot"], original_snapshot)
        self.assertEqual(r2["input_digest"], r1["input_digest"])

    def test_disaggregation_disabled_and_insufficient_replicas_refused(self):
        fabric = _make_fabric(accelerators=8, scale_up_domain_size=8)
        workload = _make_workload(tensor_parallel=8, enable_disaggregation=True)
        res_small = evaluate_serving_architecture(
            fabric, workload, reference_date=REF_DATE, clock_date=CLK_DATE
        )
        self.assertFalse(res_small["coherent_fabric_qualified"])
        self.assertTrue(
            any(
                "insufficient_replicas_for_pd_split" in r
                for r in res_small["refusal_reasons"]
            )
        )

        fabric64 = _make_fabric(accelerators=64)
        workload_disabled = _make_workload(enable_disaggregation=False)
        res_disabled = evaluate_serving_architecture(
            fabric64, workload_disabled, reference_date=REF_DATE, clock_date=CLK_DATE
        )
        self.assertFalse(res_disabled["coherent_fabric_qualified"])
        self.assertTrue(
            any(
                "disaggregation_disabled_by_workload_spec" in r
                for r in res_disabled["refusal_reasons"]
            )
        )

    def test_stale_parameter_and_future_reference_date_rejected(self):
        stale_fabric = _make_fabric(
            scale_out_bw_gbps=DatedParameter(
                400.0, "old-spec", "2024-01-01", "ASSUMPTION"
            )
        )
        workload = _make_workload()
        with self.assertRaises(ValueError):
            qualify_serving_fabric(
                stale_fabric,
                workload,
                reference_date=REF_DATE,
                clock_date=CLK_DATE,
                max_age_days=365,
            )
        fresh_fabric = _make_fabric()
        with self.assertRaises(ValueError):
            qualify_serving_fabric(
                fresh_fabric,
                workload,
                reference_date="2026-12-27",
                clock_date="2026-12-26",
            )

    def test_kv_protocol_efficiency_ordering_and_tp_divisibility_gate(self):
        workload = _make_workload()
        rdma = evaluate_serving_architecture(
            _make_fabric(
                kv_transfer_protocol=DatedParameter(
                    "rdma_nvlink_ib", "ib", "2026-12-01", "ASSUMPTION"
                )
            ),
            workload,
            reference_date=REF_DATE,
            clock_date=CLK_DATE,
        )
        roce = evaluate_serving_architecture(
            _make_fabric(
                kv_transfer_protocol=DatedParameter(
                    "roce_rdma", "roce", "2026-12-01", "ASSUMPTION"
                )
            ),
            workload,
            reference_date=REF_DATE,
            clock_date=CLK_DATE,
        )
        tcp = evaluate_serving_architecture(
            _make_fabric(
                kv_transfer_protocol=DatedParameter(
                    "ethernet_tcp", "tcp", "2026-12-01", "ASSUMPTION"
                )
            ),
            workload,
            reference_date=REF_DATE,
            clock_date=CLK_DATE,
        )
        self.assertLess(
            rdma["kv_transfer_utilization_ratio"], roce["kv_transfer_utilization_ratio"]
        )
        self.assertLess(
            roce["kv_transfer_utilization_ratio"], tcp["kv_transfer_utilization_ratio"]
        )
        self.assertLess(rdma["ttft_p99_ms"], roce["ttft_p99_ms"])
        self.assertLess(roce["ttft_p99_ms"], tcp["ttft_p99_ms"])

        non_divisible = evaluate_serving_architecture(
            _make_fabric(accelerators=18),
            workload,
            reference_date=REF_DATE,
            clock_date=CLK_DATE,
        )
        self.assertFalse(non_divisible["coherent_fabric_qualified"])
        self.assertTrue(
            any("accelerators_not_divisible_by_tp" in r for r in non_divisible["refusal_reasons"])
        )


if __name__ == "__main__":
    unittest.main()
