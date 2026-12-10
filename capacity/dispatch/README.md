# DIMAGGI Dispatch (`capacity/dispatch/`)

Fabric- and KV-cache-aware dynamic load balancer with Prefill/Decode (P/D) disaggregation, per-pod circuit breakers, and fail-closed exclusion of `DEGRADED`/`REFUSED`/multi-site fabrics.

- **Evidence class:** `SIMULATED` (verified offline contracts & negative controls; not measured production serving telemetry).
- **Run tests:** `python3 -m unittest discover -s capacity/dispatch -t . -v`
