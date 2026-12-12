# DIMAGGI Dispatch (`capacity/dispatch/`)

Fabric- and KV-cache-aware dynamic load balancer with Prefill/Decode (P/D) disaggregation, per-pod circuit breakers, and fail-closed Contract v1 fabric qualification (`check_workload_requirements`).

- **Contract version:** `1` (`capacity/dispatch/fabric_contract.py` + 22 conformance vectors in `capacity/dispatch/conformance/workload_requirements.json`).
- **Explicit inputs (no defaults):** `FabricProfile` requires explicit raw `scale_up_domain`, `scale_out_gbps_per_accel`, `oversubscription`, `checkpoint_gbps_per_accel`, `is_single_coherent_site`, `scale_out_network`, and `assumptions_date`. `CoherentPod` requires an explicit `fabric_profile`. `CoherentPod.effective_fabric_status(workload_requirements)` and `DynamicLoadBalancer.route(request, workload_requirements)` require explicit `workload_requirements` (refusing `None` and `{}` with `empty_requirements`).
- **Evidence class:** `SIMULATED` (verified offline contracts & negative controls; not measured production serving telemetry).
- **Run tests:** `python3 -m unittest discover -s capacity/dispatch -t . -v`
