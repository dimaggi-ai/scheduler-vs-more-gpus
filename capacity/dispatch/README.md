# DIMAGGI Dispatch (`capacity/dispatch/`)

Fabric- and KV-cache-aware dynamic load balancer with Prefill/Decode (P/D) disaggregation, per-pod circuit breakers, and fail-closed Contract v1 fabric qualification (`check_workload_requirements`).

- **Contract version:** `1` (`capacity/dispatch/fabric_contract.py` + 22 conformance vectors in `capacity/dispatch/conformance/workload_requirements.json`).
- **Explicit inputs (no defaults):** `FabricProfile` requires explicit `scale_up_domain`, `scale_up_domain_size`, `scale_out_gbps_per_accel`, `oversubscription`, `checkpoint_gbps_per_accel`, `is_single_coherent_site`, `scale_out_network`, and `assumptions_date`. `CoherentPod` requires an explicit `fabric_profile`. `CoherentPod.effective_fabric_status(workload_requirements)` and `DynamicLoadBalancer.route(request, workload_requirements)` require explicit `workload_requirements` (refusing `None` and `{}` with `empty_requirements`).
- **Evidence class:** `SIMULATED` (verified offline contracts & negative controls; not measured production serving telemetry).
- **Run tests:** `python3 -m unittest discover -s capacity/dispatch -t . -v`

## Fabric names and numeric limits

In `FabricProfile`, supply `scale_up_domain` and `scale_out_network` as nonblank, printable Unicode names. Internal spaces and accented text are valid. A label made entirely of spaces or combining marks is invalid. Dispatch also rejects nonprintable characters anywhere in the label, including NUL, line breaks, zero-width format characters, bidirectional overrides and lone surrogates.

Supply `scale_up_domain_size` as a positive integer counting accelerators in one scale-up domain. For example, the simulated profile names its fabrics `NVLink5/NVSwitch` and `InfiniBand-NDR-400G` and separately sets `scale_up_domain_size=8`.

Only the size goes into the numeric Contract v1 key `scale_up_domain`. Dispatch never infers limits from either name. After checking the contract, date, site and pod status, Dispatch refuses malformed names with `scale_up_domain_name_invalid` or `scale_out_network_name_invalid`. An eligible pod can still serve the request.

## Pod dates and capacity

Dispatch checks each pod's `assumptions_date` before aggregating useful capacity or routing. Supply a calendar day as `YYYY-MM-DD` through today in UTC. Missing or blank dates give `assumptions_date_missing`, malformed dates give `assumptions_date_invalid` and later dates give `assumptions_date_future`. Contract v1 workload refusals take precedence.

The summary keeps every pod in the raw inventory. Refused pods contribute zero useful capacity and appear in `refused_pod_ids` and `refused_pod_reasons`. The `pod_assumptions_dates` map covers admitted pods. Its oldest date is the summary's `assumptions_date`, or `null` if all pods were refused. A route carries the selected pod's own date. These dates describe simulation assumptions.

## Degraded pods and simulated goodput

`InferenceRequest.allow_degraded_fabric` defaults to `False`. Only a boolean `True` makes a degraded pod eligible for that request. Strings, numbers and null raise `RoutingValidationError`. All other eligibility checks still apply.

`simulate_workload_vs_round_robin` reports the percentage change in goodput relative to round robin in `deltas.goodput_delta_pct`. If round robin delivers zero tokens per second, the percentage is undefined, even when Dispatch also delivers zero. In that case the JSON report sets the percentage to `null`, sets `goodput_delta_pct_reason` to `zero_round_robin_goodput` and reports Dispatch minus round robin in `goodput_delta_tokens_per_s`. These two extra fields appear only for a zero baseline.
