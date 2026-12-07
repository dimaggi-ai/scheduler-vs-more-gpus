"""Fabric qualification for the stranded-capacity calculator (tracker #143).

Capacity means coherent clusters, not raw accelerators. The calculator counts
usable GPU-hours. Those hours are useful capacity only inside a fabric that can
carry the workload: a scale-up domain, enough scale-out bandwidth per
accelerator, and a bounded number of accelerators that share one fabric.

A fabric profile is a ``fabric-qualification/v1`` profile document. The
canonical schema and validator live in dimaggi-ai/usable-compute (``fabric/``);
this module checks the same required fields with the standard library only.

* Without ``--fabric`` the result is labelled UNQUALIFIED: it counts
  accelerators, not a coherent cluster.
* With ``--require-fabric`` an unqualified run is refused.
* A fleet larger than the profile's ``max_accelerators_per_fabric`` is refused,
  because several fabrics are not one cluster.
"""

from __future__ import annotations

import datetime as _dt
import json
import math
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

SCHEMA = "fabric-qualification/v1"
REQUIRED = (
    ("scale_up", "domain_size"),
    ("scale_up", "bandwidth_gbps_per_accelerator_unidirectional"),
    ("scale_out", "bandwidth_gbps_per_accelerator"),
    ("scale_out", "oversubscription"),
    ("scale_out", "max_accelerators_per_fabric"),
)
INTEGER_FIELDS = {"domain_size", "max_accelerators_per_fabric"}


class FabricQualificationError(ValueError):
    """Capacity was requested without a qualifying, dated fabric."""


def _number(path: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FabricQualificationError(f"{path} must be a number, got {value!r}")
    if not math.isfinite(value):
        raise FabricQualificationError(f"{path} must be finite, got {value!r}")
    field = path.split(".")[-1]
    if field in INTEGER_FIELDS and (value != int(value) or value < 1):
        raise FabricQualificationError(f"{path} must be a positive integer, got {value!r}")
    if field == "oversubscription":
        if value < 1:
            raise FabricQualificationError(f"{path} must be >= 1 (1:N), got {value!r}")
    elif value <= 0:
        raise FabricQualificationError(f"{path} must be > 0, got {value!r}")
    return float(value)


def validate_profile(doc: Mapping[str, Any]) -> Dict[str, Any]:
    """Check a fabric profile; raise FabricQualificationError when it does not qualify."""
    if not isinstance(doc, Mapping) or doc.get("schema") != SCHEMA or doc.get("kind") != "profile":
        raise FabricQualificationError(f"not a {SCHEMA} profile document")
    if not isinstance(doc.get("id"), str) or not doc["id"].strip():
        raise FabricQualificationError("profile id must be a non-empty string")
    prov = doc.get("provenance")
    if not isinstance(prov, Mapping):
        raise FabricQualificationError("profile has no provenance block")
    for section, field in REQUIRED:
        path = f"{section}.{field}"
        block = doc.get(section)
        if not isinstance(block, Mapping) or field not in block:
            raise FabricQualificationError(f"{path} is missing")
        _number(path, block[field])
        entry = prov.get(path)
        if not isinstance(entry, Mapping):
            raise FabricQualificationError(f"provenance[{path!r}] is missing")
        if not isinstance(entry.get("source"), str) or not entry["source"].strip():
            raise FabricQualificationError(f"provenance[{path!r}].source must be non-empty")
        try:
            _dt.date.fromisoformat(str(entry.get("as_of")))
        except ValueError as exc:
            raise FabricQualificationError(f"provenance[{path!r}].as_of must be an ISO date") from exc
    return dict(doc)


def load_profile(path: str | Path) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        try:
            doc = json.load(fh)
        except json.JSONDecodeError as exc:
            raise FabricQualificationError(f"fabric profile is not valid JSON: {exc}") from exc
    return validate_profile(doc)


def qualification(gpus: int, profile: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Return the fabric-qualification/v1 block that travels with a result."""
    if profile is None:
        return {
            "schema": SCHEMA, "status": "UNQUALIFIED", "accelerators": gpus,
            "reason": "no fabric profile given: usable GPU-hours count accelerators, not a coherent cluster",
        }
    limit = int(profile["scale_out"]["max_accelerators_per_fabric"])
    if gpus > limit:
        raise FabricQualificationError(
            f"{gpus} GPUs exceed the profile's max_accelerators_per_fabric ({limit}); "
            "several fabrics are not one coherent cluster. Split the fleet per fabric.")
    dates = sorted(str(v["as_of"]) for v in profile["provenance"].values() if isinstance(v, Mapping) and "as_of" in v)
    return {
        "schema": SCHEMA, "status": "QUALIFIED", "accelerators": gpus, "profile_id": profile["id"],
        "evidence_class": profile.get("evidence_class", "unknown"),
        "scale_up": dict(profile["scale_up"]), "scale_out": dict(profile["scale_out"]),
        "oldest_as_of": dates[0] if dates else None,
        "note": "Qualification states the fabric the GPU-hours assume; it is not a measurement of that fabric.",
    }
