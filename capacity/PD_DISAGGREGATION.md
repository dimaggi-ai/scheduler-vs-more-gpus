# Prefill/Decode Disaggregation & Coherent-Cluster Economics

**Evidence class:** `SIMULATED` (analytical throughput, KV-cache transfer, tail-latency, and unit-economics model; not a production SLA or measured hardware benchmark).

## What this is and who uses it

`capacity/pd_disaggregation.py` evaluates whether an intra-site disaggregated Prefill/Decode (P/D) serving architecture outperforms colocated monolithic serving and a naive raw-GPU pool on a qualified coherent cluster fabric.

It is intended for AI infrastructure architects, capacity planners, and automated planning workflows (invoked under Tool Guard at execution boundaries) that need to compare Token Factory serving designs using **coherent cluster useful capacity** (`tokens_per_minute_at_slo`, `cost_per_million_useful_tokens_usd`, `cost_per_useful_accelerator_hour_usd`, and `equivalent_extra_raw_gpus_saved`) rather than raw accelerator counts.

## Coherent-cluster & safety invariants

1. **Coherent-fabric gate first:** Every evaluation runs `qualify_serving_fabric` before computing economics. Cross-site pools (`single_coherent_site=False`), over-cap clusters (`accelerators > max_accelerators_per_fabric`), TP domains exceeding `scale_up_domain_size`, non-divisible TP pools, or fabrics violating workload bandwidth/oversubscription minimums are explicitly refused (`coherent_fabric_qualified=False`, `tokens_per_minute_at_slo=0.0`, `cost_per_million_useful_tokens_usd=None`, explicit `refusal_reasons`).
2. **Dated fabric parameters:** Scale-up bandwidth (`scale_up_bw_gbps_unidir`), scale-out bandwidth (`scale_out_bw_gbps`), oversubscription (`scale_out_oversubscription`), HBM bandwidth (`hbm_bw_tbps_per_accel`), and KV transport protocol (`rdma_nvlink_ib`, `roce_rdma`, `ethernet_tcp`) are validated `DatedParameter` records with canonical `YYYY-MM-DD` dates, hard future-date guards against `clock_date`, freshness bounds against `reference_date`, and explicit opt-in (`allow_retrospective_assumptions=True`) when an assumption post-dates `reference_date`.
3. **Conserved accelerator accounting:** Disaggregated P/D strictly conserves `prefill_accelerators + decode_accelerators == raw_accelerators`. Colocated and naive pools report `prefill_accelerators == 0`, `decode_accelerators == 0`, and `colocated_accelerators == raw_accelerators`.
4. **KV-cache fabric budget:** Disaggregated P/D computes aggregate prompt KV transfer demand (`Gbps`) against effective intra-site cross-pool scale-out capacity (`min(prefill_accelerators, decode_accelerators) * (scale_out_bw_gbps / oversubscription) * protocol_efficiency`). Saturation above `max_kv_fabric_utilization` fails the KV transfer budget cleanly.
5. **Strict finiteness and isolation:** Non-finite numbers, subnormals (`1e-309`, `5e-324`), overflow extremes (`1e308`), and booleans in numeric fields raise `ValueError`. Outputs never emit `NaN` or `Infinity` (`json.dumps(..., allow_nan=False)`), include a canonical SHA-256 `input_digest`, and return `copy.deepcopy`-isolated `assumptions_snapshot` records.

## Run from a clean clone

Pure Python standard library (Python 3.11+); no extra packages required:

```sh
# Run the reference synthetic comparison (prints strict JSON)
PYTHONDONTWRITEBYTECODE=1 python3 -B -W error -m capacity.pd_disaggregation

# Run the unit test suite via stdlib unittest or pytest
PYTHONDONTWRITEBYTECODE=1 python3 -B -W error -m unittest capacity/tests/test_pd_disaggregation.py -v
PYTHONDONTWRITEBYTECODE=1 python3 -B -W error -m pytest capacity/tests/test_pd_disaggregation.py -q
```

## Typed agent-callable entry points

- `qualify_serving_fabric(fabric, workload, *, mode, reference_date, clock_date, max_age_days=365, allow_retrospective_assumptions=False) -> FabricQualificationResult`
- `evaluate_serving_architecture(fabric, workload, *, mode, reference_date, clock_date, max_age_days=365, allow_retrospective_assumptions=False) -> dict[str, Any]`
- `compare_serving_architectures(fabric, workload, *, reference_date, clock_date, max_age_days=365, allow_retrospective_assumptions=False) -> dict[str, Any]`
- `serialize_report_json(report) -> str`

All entry points are pure, deterministic, offline, and side-effect-free. Model outputs remain `SIMULATED` until corroborated by independent measured cluster telemetry.
