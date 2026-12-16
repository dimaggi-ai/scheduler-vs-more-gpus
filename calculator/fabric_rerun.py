#!/usr/bin/env python3
"""Rerun every calculator preset against each shipped fabric profile (tracker #143).

The calculator performs fabric-independent accounting without testing workload fit.
- FABRIC_DECLARED when the fleet fits within one fabric;
- REFUSED when the fleet is larger than one fabric's limit;
- UNQUALIFIED when no profile is given.

Writes calculator/fabric_rerun.json. SIMULATED/scenario evidence only.
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from fabric import FabricQualificationError, load_profile, qualification  # noqa: E402
from stranded_capacity import LEGACY_PRESET_ALIASES, PRESETS, compute  # noqa: E402

rows = []
profiles = {p.stem: load_profile(p) for p in sorted((HERE / "fabric_profiles").glob("*.json"))}
for name, s in PRESETS.items():
    if name in LEGACY_PRESET_ALIASES:
        continue
    r = compute(s)
    for pid, prof in [(None, None), *profiles.items()]:
        try:
            status = qualification(s.gpus, prof)["status"]
            usable, stranded = r.usable_gpu_hours, r.stranded_gpu_hours
        except FabricQualificationError:
            status = "REFUSED (fleet exceeds one fabric)"
            usable = stranded = None
        rows.append({"preset": name, "gpus": s.gpus, "profile": pid or "(none)", "usable_gpu_hours": usable,
                     "stranded_gpu_hours": stranded, "fabric_status": status})
out = {"tracker": "internal tracker #143", "evidence_class": "scenario",
       "note": "GPU-hours are fabric-independent accounting. Refused rows omit both usable and stranded GPU-hour estimates.",
       "rows": rows}
(HERE / "fabric_rerun.json").write_text(json.dumps(out, indent=1) + "\n")
for x in rows:
    display = "n/a" if x["usable_gpu_hours"] is None else f'{x["usable_gpu_hours"]:,.0f}'
    print(f"{x['preset']:28} {x['gpus']:>7} {x['profile']:24} usable {display:>14}  {x['fabric_status']}")
