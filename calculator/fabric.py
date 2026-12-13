"""Fabric qualification for the stranded-capacity calculator (tracker #143).

Capacity means coherent clusters, not raw accelerators. The calculator counts
usable GPU-hours. Those hours are useful capacity only inside a fabric that can
carry the workload: a scale-up domain, enough scale-out bandwidth per
accelerator, and a bounded number of accelerators that share one fabric.

A fabric profile is a ``fabric-qualification/v1`` profile document. The
canonical schema and validator live in dimaggi-ai/usable-compute (``fabric/``);
this module checks the same required fields with the standard library only.

* With a valid profile the result is FABRIC_DECLARED. GPU-hour accounting
  is independent of bandwidth. No workload qualification is implied.
* Without ``--fabric`` the result is labelled UNQUALIFIED.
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
RESULT_SCHEMA = "scheduler-fabric-accounting/v1"
ACCOUNTING_NOTE = "GPU-hours are fabric-independent accounting. Workload fit and throughput are unverified."
CHECKPOINT = "checkpoint_bandwidth_gbps_per_accelerator"
MAX_MAGNITUDE = 10**15
INTEGER_FIELDS = {"domain_size", "max_accelerators_per_fabric"}


class FabricQualificationError(ValueError):
    """Capacity was requested without a qualifying, dated fabric."""


def _number(path: str, value: Any) -> float:
    if type(value) not in (int, float):
        # Repr of malformed input can fail (e.g. a list with a huge int).
        raise FabricQualificationError(f"{path} must be a number")
    if isinstance(value, int) and abs(value) > MAX_MAGNITUDE:
        raise FabricQualificationError(f"{path} magnitude must not exceed 1e15")
    if not math.isfinite(value):
        raise FabricQualificationError(f"{path} must be finite, got {value!r}")
    if abs(value) > MAX_MAGNITUDE:
        raise FabricQualificationError(f"{path} magnitude must not exceed 1e15")
    field = path.split(".")[-1]
    if field in INTEGER_FIELDS and (not isinstance(value, int) or value < 1):
        raise FabricQualificationError(f"{path} must be a positive integer, got {value!r}")
    if field == "oversubscription":
        if value < 1:
            raise FabricQualificationError(f"{path} must be >= 1 (1:N), got {value!r}")
    elif value <= 0:
        raise FabricQualificationError(f"{path} must be > 0, got {value!r}")
    return float(value)


def _check_date(path: str, value: Any) -> None:
    error = f"provenance[{path!r}].as_of must be YYYY-MM-DD on or before today (UTC)"
    if not isinstance(value, str):
        raise FabricQualificationError(error)
    try:
        day = _dt.date.fromisoformat(value)
    except ValueError as exc:
        raise FabricQualificationError(error) from exc
    # fromisoformat also accepts compact dates and ISO week dates on newer Python.
    if day.isoformat() != value or day > _dt.datetime.now(_dt.timezone.utc).date():
        raise FabricQualificationError(error)


def _valid_key(key: Any) -> bool:
    return type(key) is str and key.isprintable() and bool(key.strip())


def _checked_document(doc: Mapping[str, Any]) -> Dict[str, Any]:
    """Include optional metadata in validation before returning or copying it."""
    profile = dict(doc)
    try:
        # Reject cycles, unsupported values, non-finite numbers and lone surrogates.
        json.dumps(profile, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise FabricQualificationError("profile must be finite UTF-8 JSON") from exc

    # JSON encoding alone silently converts integer, boolean and null keys
    # to strings and can collapse distinct fields with the same spelling.
    pending = [profile]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            if not all(_valid_key(key) for key in value):
                raise FabricQualificationError("profile keys must be nonblank printable strings")
            pending.extend(value.values())
        elif isinstance(value, (list, tuple)):
            pending.extend(value)
    return profile


def validate_profile(doc: Mapping[str, Any]) -> Dict[str, Any]:
    """Check a fabric profile; raise FabricQualificationError when it does not qualify."""
    if not isinstance(doc, Mapping) or doc.get("schema") != SCHEMA or doc.get("kind") != "profile":
        raise FabricQualificationError(f"not a {SCHEMA} profile document")
    if not isinstance(doc.get("id"), str) or not doc["id"].strip():
        raise FabricQualificationError("profile id must be a non-empty string")
    prov = doc.get("provenance")
    if not isinstance(prov, Mapping):
        raise FabricQualificationError("profile has no provenance block")
    storage = doc.get("storage")
    if not isinstance(storage, Mapping) or CHECKPOINT not in storage:
        raise FabricQualificationError(f"storage.{CHECKPOINT} must be supplied or explicitly null")
    if storage[CHECKPOINT] is None:
        if not isinstance(storage.get("note"), str) or not storage["note"].strip():
            raise FabricQualificationError("storage must explain a null checkpoint bandwidth in a note")
    domains = doc.get("failure_domains")
    if (not isinstance(domains, list) or not domains
            or any(not isinstance(item, str) or not item.strip() for item in domains)):
        raise FabricQualificationError("failure_domains must be a non-empty list of non-blank strings")
    required = list(REQUIRED)
    if storage[CHECKPOINT] is not None:
        required.append(("storage", CHECKPOINT))
    for section, field in required:
        path = f"{section}.{field}"
        block = doc.get(section)
        if not isinstance(block, Mapping) or field not in block:
            raise FabricQualificationError(f"{path} is missing")
        _number(path, block[field])
        entry = prov.get(path)
        if not isinstance(entry, Mapping):
            raise FabricQualificationError(f"provenance[{path!r}] is missing")
        if "as_of" not in entry:
            raise FabricQualificationError(f"provenance[{path!r}].as_of is missing")
    # Extra dated entries also contribute to oldest_as_of.
    for path, entry in prov.items():
        # Direct calls can bypass JSON object keys. Reject before formatting
        # a key, which can itself fail for oversized integers.
        if not _valid_key(path):
            raise FabricQualificationError("provenance keys must be nonblank printable strings")
        if isinstance(entry, Mapping) and "as_of" in entry:
            if not isinstance(entry.get("source"), str) or not entry["source"].strip():
                raise FabricQualificationError(f"provenance[{path!r}].source must be non-empty")
            _check_date(path, entry["as_of"])
    return _checked_document(doc)


def load_profile(path: str | Path) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        try:
            doc = json.load(fh)
        except (ValueError, RecursionError) as exc:
            raise FabricQualificationError("fabric profile is not valid JSON") from exc
    return validate_profile(doc)


def qualification(gpus: int, profile: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Describe the declared fabric separately from the profile input schema."""
    if type(gpus) is not int or not 1 <= gpus <= MAX_MAGNITUDE:
        raise FabricQualificationError("gpus must be a positive integer at most 1e15")
    if profile is None:
        return {
            "schema": RESULT_SCHEMA, "status": "UNQUALIFIED", "note": ACCOUNTING_NOTE, "accelerators": gpus,
            "reason": "no fabric profile given: usable GPU-hours count accelerators, not a coherent cluster",
        }
    # Programmatic callers can bypass load_profile or mutate a previously valid mapping.
    profile = validate_profile(profile)
    limit = int(profile["scale_out"]["max_accelerators_per_fabric"])
    if gpus > limit:
        raise FabricQualificationError(
            f"{gpus} GPUs exceed the profile's max_accelerators_per_fabric ({limit}); "
            "several fabrics are not one coherent cluster. Split the fleet per fabric.")
    dates = sorted(str(v["as_of"]) for v in profile["provenance"].values() if isinstance(v, Mapping) and "as_of" in v)
    return {
        "schema": RESULT_SCHEMA, "status": "FABRIC_DECLARED", "accelerators": gpus, "profile_id": profile["id"],
        "evidence_class": profile.get("evidence_class", "unknown"),
        "scale_up": dict(profile["scale_up"]), "scale_out": dict(profile["scale_out"]),
        "oldest_as_of": dates[0] if dates else None,
        "storage": dict(profile["storage"]), "failure_domains": list(profile["failure_domains"]),
        "note": ACCOUNTING_NOTE,
    }
