# Fabric qualification (internal tracker #143)

**Principle (Maggie, 7 December 2026; critical):** capacity means coherent clusters, never a raw accelerator count.

## Stranded-capacity calculator

`calculator/stranded_capacity.py` counts usable GPU-hours. Those hours are useful capacity only inside a fabric that can carry the workload.

The input schema is `fabric-qualification/v1`. The output block uses `scheduler-fabric-accounting/v1`. It describes fabric-independent accounting. The calculator does not check bandwidth against a workload or certify a cluster.

| Invocation | Result |
|---|---|
| no `--fabric` | Labelled **UNQUALIFIED** (text and JSON). The run is not refused, so existing users keep working, but the result is never silent about counting accelerators only. |
| `--fabric PROFILE.json` | **FABRIC_DECLARED** requires a dated source for scale-up domain size and bandwidth, scale-out bandwidth per GPU, oversubscription and `max_accelerators_per_fabric`. Give failure domains and either dated checkpoint bandwidth or an explanation of why it is null. Invalid profiles fail with exit 2. |
| `--require-fabric` without a profile | Refused (exit 2). |
| fleet larger than `max_accelerators_per_fabric` | Refused: several fabrics are not one coherent cluster. |

Each provenance `as_of` must be a calendar date in `YYYY-MM-DD` form on or before today in UTC. The calculator checks dates again when it produces a qualification, including any additional dated entries used in `oldest_as_of`. A compact date, week date, timestamp or future date causes a refusal naming the field. Correct the date from the source and rerun the calculator.

Numeric values must be finite with magnitude at most 10¹⁵. GPU counts, domain sizes and fabric sizes must be positive integers. Each failure domain needs a name. Every date used to calculate `oldest_as_of` needs a source. Oversubscription must be at least 1. A slower link can still be declared, even if that link would limit throughput. The GPU-hour arithmetic is unchanged.

## Shipped fabric profiles

These are in `calculator/fabric_profiles/`. They are vendored copies of `dimaggi-ai/usable-compute` `fabric/profiles/`, which is the canonical location, together with its validator.

Source revision for all three profiles is `40940f7cf05c4790204da7628069995ea40ad269`.

| Profile | Scale-up | Scale-out per GPU | Oversubscription | Max GPUs per fabric |
|---|---|---|---|---|
| hgx-h100-8gpu-400g-roce | 8 × 3,600 Gb/s | 400 Gb/s RoCE | 1:7 (Llama 3) | 24,576 (Llama 3 cluster) |
| gb300-nvl72-800g | 72 × 7,200 Gb/s | 800 Gb/s (ConnectX-8) | 1:1 (assumed) | 18,432 (assumed) |
| vera-rubin-nvl72-1600g | 72 × 14,400 Gb/s | 1,600 Gb/s (ConnectX-9) | 1:1 (assumed) | 18,432 (assumed) |

- Bandwidths are unidirectional line rate per accelerator.
- Vendor figures are vendor claims, with retrieval dates.
- Limits marked as assumed are scenario inputs, not vendor limits.
- The H100 checkpoint assumption uses [the Llama 3 storage paper, §3.3.1](https://arxiv.org/pdf/2407.21783) at 2 TB/s shared across 16,384 GPUs, or 0.977 Gb/s per GPU after rounding. Both NVL72 profiles record checkpoint bandwidth as `null`, so neither passes the separate workload check.
- For Vera Rubin, the [NVIDIA technical blog](https://developer.nvidia.com/blog/inside-the-nvidia-rubin-platform-six-new-chips-one-ai-supercomputer/) specifies 3.6 TB/s bidirectional NVLink per GPU. Taking half in each direction yields 14,400 Gb/s. The [reference architecture](https://docs.nvidia.com/reference-architectures/vera-rubin-nvl72-ai-factory/system-hardware) supports up to 1.6 Tb/s per GPU, interpreted as line rate. The profile also records the differing product page figure.

## Rerun (`calculator/fabric_rerun.py`, output `calculator/fabric_rerun.json`)

- Every preset that fits within one fabric (1,000 to 16,000 GPUs) shows `FABRIC_DECLARED` under each profile.
- The two Alibaba presets (155,410 GPUs, a fleet-wide trace) are **refused** under every profile. A fleet inventory is not one coherent cluster, so their usable GPU-hours must be split per fabric before they can be reported as cluster capacity.
- The rerun writes `null` for both `usable_gpu_hours` and `stranded_gpu_hours` on refused rows. Either value could be calculated from the other and the nominal hours. The separate `UNQUALIFIED` rows retain fleet-wide accounting only.

## Inference envelope

`capacity/inference.py` labels every result with `fabric_qualification.status = "NOT_A_CLUSTER"`. The simulation models one device. It omits network traffic, tensor and expert parallelism, and disaggregated prefill and decode. The historical inference scenarios file predates this output label.
