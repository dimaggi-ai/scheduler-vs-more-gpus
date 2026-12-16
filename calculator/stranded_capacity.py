#!/usr/bin/env python3
"""Stranded-capacity calculator.

Accounting model:

    usable = nominal x A x E x P

where, over an analysis window of H hours on N accelerators:

    A  (scheduler availability)  fraction of wallclock the allocation plane
       can admit and place work. Reduced by hard control-plane outages and,
       partially, by degraded-operation windows (weighted).
    E  (allocation efficiency)   fraction of schedulable accelerator-hours
       actually allocated to workloads (losses: fragmentation, queue gaps,
       gang-admission stalls, oversized standing reservations).
    P  (productive ratio)        fraction of allocated accelerator-hours that
       produce forward progress (losses: failure rework, checkpoint overhead,
       restarts). Meta's Effective Training Time Ratio (ETTR) also counts
       eligible queue waiting in its denominator; it is not this P.

Losses attribute layer by layer (they sum exactly to nominal - usable):

    L_sched = N*H * (1 - A)
    L_alloc = N*H * A * (1 - E)
    L_prod  = N*H * A * E * (1 - P)

Every preset parameter below is either taken from a primary source cited in
REFERENCES.md or is an explicitly labeled assumption you can override.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import sys

from fabric import FabricQualificationError, load_profile, qualification


@dataclasses.dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    gpus: int
    window_hours: float
    hard_outage_hours: float = 0.0
    degraded_hours: float = 0.0
    # Fraction of scheduling capability lost during a degraded window.
    # 0.15 means the window costs 15% of its scheduler-availability value.
    degradation_weight: float = 0.15
    allocation_efficiency: float = 1.0
    productive_ratio: float = 1.0
    usd_per_gpu_hour: float = 2.00  # assumption; override with --usd-per-gpu-hour

    def validate(self) -> None:
        # Scenario remains a data container; validate again at each calculation
        # boundary, including objects modified after construction.
        for field in NUMERIC_FIELDS:
            value = getattr(self, field)
            if type(value) not in (int, float):
                raise ValueError(f"{field} must be a finite number (not boolean)")
            try:
                finite = math.isfinite(value)
            except OverflowError:
                finite = False
            if not finite:
                raise ValueError(f"{field} must be finite and representable")
        if self.gpus <= 0 or self.gpus != int(self.gpus):
            raise ValueError("gpus must be a positive integer")
        if self.window_hours <= 0:
            raise ValueError("window_hours must be positive")
        for field in ("hard_outage_hours", "degraded_hours", "usd_per_gpu_hour"):
            if getattr(self, field) < 0:
                raise ValueError(f"{field} must be nonnegative")
        for field in ("degradation_weight", "allocation_efficiency", "productive_ratio"):
            if not 0 <= getattr(self, field) <= 1:
                raise ValueError(f"{field} must be in [0, 1]")

    def availability(self) -> float:
        self.validate()
        lost = self.hard_outage_hours + self.degraded_hours * self.degradation_weight
        if lost > self.window_hours or not math.isfinite(lost):
            raise ValueError("weighted outage hours exceed analysis window or numeric range")
        return 1.0 - lost / self.window_hours


NUMERIC_FIELDS = (
    "gpus", "window_hours", "hard_outage_hours", "degraded_hours",
    "degradation_weight", "allocation_efficiency", "productive_ratio", "usd_per_gpu_hour",
)


@dataclasses.dataclass(frozen=True)
class Result:
    nominal_gpu_hours: float
    availability: float
    usable_gpu_hours: float
    loss_scheduler: float
    loss_allocation: float
    loss_productivity: float
    usd_per_gpu_hour: float

    @property
    def stranded_gpu_hours(self) -> float:
        return self.loss_scheduler + self.loss_allocation + self.loss_productivity

    @property
    def stranded_usd(self) -> float:
        return self.stranded_gpu_hours * self.usd_per_gpu_hour

    def as_dict(self) -> dict:
        d = dataclasses.asdict(self)
        d["stranded_gpu_hours"] = self.stranded_gpu_hours
        d["stranded_usd"] = self.stranded_usd
        return d


def compute(s: Scenario) -> Result:
    if not isinstance(s, Scenario):
        raise ValueError("compute requires a Scenario")
    a = s.availability()
    try:
        nominal = s.gpus * s.window_hours
        if not math.isfinite(nominal):
            raise ValueError("computed values exceed finite numeric range")
    except OverflowError:
        raise ValueError("computed values exceed finite numeric range") from None
    e = s.allocation_efficiency
    p = s.productive_ratio
    if not (0.0 <= e <= 1.0 and 0.0 <= p <= 1.0):
        raise ValueError("allocation_efficiency and productive_ratio must be in [0, 1]")
    result = Result(
        nominal_gpu_hours=nominal,
        availability=a,
        usable_gpu_hours=nominal * a * e * p,
        loss_scheduler=nominal * (1.0 - a),
        loss_allocation=nominal * a * (1.0 - e),
        loss_productivity=nominal * a * e * (1.0 - p),
        usd_per_gpu_hour=s.usd_per_gpu_hour,
    )
    try:
        if not all(math.isfinite(value) for value in result.as_dict().values()):
            raise ValueError("computed values exceed finite numeric range")
    except OverflowError:
        raise ValueError("computed values exceed finite numeric range") from None
    return result


# Worked examples. Sources in REFERENCES.md; bracketed numbers are reference ids.
PRESETS: dict[str, Scenario] = {
    # [4a] Aug 18, 2026: emergency Slurm patch, whole cluster paused 8:15-11:57
    # (~3.7 h major outage). GPU count: Cannon-proper "1,000+ GPUs" [4].
    # Window: a 30-day operating month around the event.
    "harvard-aug2026": Scenario(
        name="harvard-aug2026",
        description="Emergency scheduler patch pauses the whole fleet for ~3.7 h "
        "(SchedMD bug 25685). Control-plane maintenance as a capacity tax.",
        gpus=1000,
        window_hours=720.0,
        hard_outage_hours=3.7,
    ),
    # [1] May 29 - Jun 1, 2026: sacct query OOMs the Slurm DB host; hard outage
    # ~52 min (8:21->9:13 PM UTC); degraded operation (1-day query cap, triage)
    # until resolution ~65.5 h later. Degradation weight 0.15 is an assumption.
    "harvard-may2026": Scenario(
        name="harvard-may2026",
        description="sacct -> DB OOM -> scheduler crash: 52 min hard outage plus "
        "~65.5 h degraded operation (weighted 15%).",
        gpus=1000,
        window_hours=720.0,
        hard_outage_hours=52.0 / 60.0,
        degraded_hours=65.5,
    ),
    # Assumed productivity illustration, not an estimate of P from Meta ETTR.
    "assumed-productivity-90": Scenario(
        name="assumed-productivity-90",
        description="Illustrative 16,000-GPU fleet with assumed productive/allocated "
        "ratio P=0.90 over an assumed 720 hours; not a Meta ETTR conversion.",
        gpus=16000,
        window_hours=720.0,
        productive_ratio=0.90,
    ),
    # [37] Fig. 9: high-priority (HP) population only, not a pre-optimization fleet.
    "alibaba-high-priority": Scenario(
        name="alibaba-high-priority",
        description="Illustrative 155,410-GPU fleet at the reported 68% HP-only "
        "allocation ratio, held constant for an assumed 720 hours with A=P=1. This does not "
        "measure productive work or capacity unavailable to lower-priority jobs.",
        gpus=155410,
        window_hours=720.0,
        allocation_efficiency=0.68,
    ),
    # [37] Same Fig. 9: HP plus reclaimable low-priority (LP) work.
    "alibaba-with-interruptible": Scenario(
        name="alibaba-with-interruptible",
        description="Same illustrative fleet at 93% HP+interruptible-LP allocation "
        "for an assumed 720 hours with A=P=1. The extra allocation is reclaimable LP work, "
        "not equivalent HP guarantees or measured productive GPU-hours.",
        gpus=155410,
        window_hours=720.0,
        allocation_efficiency=0.93,
    ),
    # Composite scenario: A/E/P are authored assumptions, not transferred
    # measurements, not a midpoint between workload classes, and not Meta ETTR.
    "typical-composite": Scenario(
        name="typical-composite",
        description="Composite 4,096-GPU cluster, 30 days: one 4 h control-plane "
        "event, allocation 80%, productive ratio 90%; all authored assumptions.",
        gpus=4096,
        window_hours=720.0,
        hard_outage_hours=4.0,
        allocation_efficiency=0.80,
        productive_ratio=0.90,
    ),
}


# Retain old CLI keys without retaining their misleading before/after or ETTR
# interpretation. Output uses the canonical scenario name and explicit scope.
LEGACY_PRESET_ALIASES = {
    "meta-ettr": "assumed-productivity-90",
    "alibaba-allocation-before": "alibaba-high-priority",
    "alibaba-allocation-after": "alibaba-with-interruptible",
}
for legacy, canonical in LEGACY_PRESET_ALIASES.items():
    PRESETS[legacy] = PRESETS[canonical]


def format_result(s: Scenario, r: Result) -> str:
    lines = [
        f"scenario: {s.name}",
        f"  {s.description}",
        f"  fleet: {s.gpus:,} GPUs x {s.window_hours:,.0f} h = "
        f"{r.nominal_gpu_hours:,.0f} nominal GPU-hours",
        f"  A (scheduler availability) = {r.availability:.4f}",
        f"  E (allocation efficiency)  = {s.allocation_efficiency:.4f}",
        f"  P (productive ratio)       = {s.productive_ratio:.4f}",
        f"  usable GPU-hours           = {r.usable_gpu_hours:,.0f}",
        f"  stranded, scheduler layer  = {r.loss_scheduler:,.0f} GPU-h "
        f"(${r.loss_scheduler * r.usd_per_gpu_hour:,.0f})",
        f"  stranded, allocation layer = {r.loss_allocation:,.0f} GPU-h "
        f"(${r.loss_allocation * r.usd_per_gpu_hour:,.0f})",
        f"  stranded, productivity     = {r.loss_productivity:,.0f} GPU-h "
        f"(${r.loss_productivity * r.usd_per_gpu_hour:,.0f})",
        f"  stranded total             = {r.stranded_gpu_hours:,.0f} GPU-h "
        f"(${r.stranded_usd:,.0f} at ${r.usd_per_gpu_hour:.2f}/GPU-h)",
    ]
    return "\n".join(lines)


def format_fabric(fq: dict) -> str:
    if fq["status"] != "FABRIC_DECLARED":
        return ("  fabric: UNQUALIFIED: usable GPU-hours count accelerators, not a coherent cluster "
                "(pass --fabric PROFILE.json)")
    up, out = fq["scale_up"], fq["scale_out"]
    return (f"  fabric: FABRIC_DECLARED {fq['profile_id']} (oldest source {fq['oldest_as_of']}): scale-up domain "
            f"{up['domain_size']} x {up['bandwidth_gbps_per_accelerator_unidirectional']:,.0f} Gb/s, "
            f"scale-out {out['bandwidth_gbps_per_accelerator']:,.0f} Gb/s per GPU at 1:{out['oversubscription']:g}, "
            f"max {out['max_accelerators_per_fabric']:,} GPUs per fabric. {fq['note']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--preset", choices=sorted(PRESETS), help="run a worked example")
    ap.add_argument("--list-presets", action="store_true")
    ap.add_argument("--gpus", type=int)
    ap.add_argument("--window-hours", type=float)
    ap.add_argument("--hard-outage-hours", type=float)
    ap.add_argument("--degraded-hours", type=float)
    ap.add_argument("--degradation-weight", type=float)
    ap.add_argument("--allocation-efficiency", type=float)
    ap.add_argument("--productive-ratio", type=float)
    ap.add_argument("--usd-per-gpu-hour", type=float)
    ap.add_argument("--json", action="store_true", help="emit JSON instead of text")
    ap.add_argument("--fabric", metavar="PROFILE.json",
                    help="fabric-qualification/v1 profile the GPU-hours assume (see calculator/fabric_profiles/)")
    ap.add_argument("--require-fabric", action="store_true",
                    help="require a valid declared fabric for accounting, without checking workload fit")
    args = ap.parse_args(argv)

    if args.list_presets:
        for name, sc in sorted(PRESETS.items()):
            print(f"{name}: {sc.description}")
        return 0

    overrides = {field: getattr(args, field) for field in NUMERIC_FIELDS
                 if getattr(args, field) is not None}
    try:
        if args.preset:
            s = PRESETS[args.preset]
            if overrides:
                s = dataclasses.replace(
                    s, **overrides, name=s.name + "-overridden",
                    description=("Assumption-derived overrides of preset " + s.name +
                                 " (" + ", ".join(overrides) + "). These inputs are not the "
                                 "cited preset measurements. Original context: " + s.description),
                )
        elif args.gpus is not None:
            values = dict(window_hours=720.0)
            values.update(overrides)
            s = Scenario(name="custom", description="custom scenario from CLI flags", **values)
        else:
            ap.error("provide --preset or --gpus (or --list-presets)")

        if args.require_fabric and not args.fabric:
            raise FabricQualificationError(
                "--require-fabric: no fabric profile given; capacity means a coherent cluster, not an accelerator count")
        profile = load_profile(args.fabric) if args.fabric else None
        r = compute(s)
        fq = qualification(s.gpus, profile)
        if args.json:
            output = json.dumps({"scenario": dataclasses.asdict(s), "result": r.as_dict(),
                                 "fabric_qualification": fq}, indent=2, allow_nan=False)
        else:
            output = format_result(s, r) + "\n" + format_fabric(fq)
    except OSError as exc:
        print("REFUSE: cannot read fabric profile: " + str(exc), file=sys.stderr)
        return 2
    except (ValueError, OverflowError) as exc:
        print("REFUSE: " + str(exc), file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
