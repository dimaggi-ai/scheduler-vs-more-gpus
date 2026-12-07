# Fabric qualification (internal tracker #143)

**Principle (Maggie, 7 December 2026; critical):** capacity means coherent clusters, never a raw accelerator count.

## Stranded-capacity calculator

`calculator/stranded_capacity.py` counts usable GPU-hours. Those hours are useful capacity only inside a fabric that can carry the workload.

Every result now carries a `fabric-qualification/v1` block:

| Invocation | Result |
|---|---|
| no `--fabric` | Labelled **UNQUALIFIED** (text and JSON). The run is not refused, so existing users keep working, but the result is never silent about counting accelerators only. |
| `--fabric PROFILE.json` | The profile must give a dated source for each of: scale-up domain size and bandwidth, scale-out bandwidth per GPU, oversubscription, and `max_accelerators_per_fabric`. A missing or undated field, or a NaN, negative, boolean or out-of-domain value, is refused (exit 2). |
| `--require-fabric` without a profile | Refused (exit 2). |
| fleet larger than `max_accelerators_per_fabric` | Refused: several fabrics are not one coherent cluster. |

The GPU-hour arithmetic is unchanged. `test_calculator_validation.py` now expects the UNQUALIFIED block in preset JSON output, and its exact-output assertion is otherwise unchanged.

## Shipped fabric profiles

These are in `calculator/fabric_profiles/`. They are vendored copies of `dimaggi-ai/usable-compute` `fabric/profiles/`, which is the canonical location, together with its validator.

| Profile | Scale-up | Scale-out per GPU | Oversubscription | Max GPUs per fabric |
|---|---|---|---|---|
| hgx-h100-8gpu-400g-roce | 8 × 3,600 Gb/s | 400 Gb/s RoCE | 1:7 (Llama 3) | 24,576 (Llama 3 cluster) |
| gb300-nvl72-800g | 72 × 7,200 Gb/s | 800 Gb/s (ConnectX-8) | 1:1 (assumed) | 18,432 (assumed) |
| vera-rubin-nvl72-1600g | 72 × 14,400 Gb/s | 1,600 Gb/s (ConnectX-9) | 1:1 (assumed) | 18,432 (assumed) |

- Bandwidths are unidirectional line rate per accelerator.
- Vendor figures are vendor claims, with retrieval dates.
- Limits marked as assumed are scenario inputs, not vendor limits.
- Storage and checkpoint bandwidth is not stated in the sources and is recorded as `null`. It must be supplied before any checkpoint-sensitive capacity claim.

## Rerun (`calculator/fabric_rerun.py`, output `calculator/fabric_rerun.json`)

- Every preset that fits within one fabric (1,000 to 16,000 GPUs) is QUALIFIED under each profile.
- The two Alibaba presets (155,410 GPUs, a fleet-wide trace) are **refused** under every profile. A fleet inventory is not one coherent cluster, so their usable GPU-hours must be split per fabric before they can be reported as cluster capacity.
- GPU-hours are identical with and without qualification.

## Inference envelope

`capacity/inference.py` models one device. Its docstring now states that it is not a cluster-capacity claim: it has no scale-up or scale-out fabric, no tensor or expert parallelism, and no disaggregated prefill and decode. This bears on AIR-scheduler-vs-more-gpus-002, which stays open. Modelling multi-device serving over a fabric is a separate follow-up.
