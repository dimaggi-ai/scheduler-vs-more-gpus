"""Fabric qualification for the stranded-capacity calculator (tracker #143).

Run: python3 calculator/test_fabric_qualification.py
"""

import copy
import datetime as dt
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fabric import FabricQualificationError, load_profile, qualification, validate_profile  # noqa: E402
from stranded_capacity import PRESETS, compute  # noqa: E402

PROFILES = sorted((HERE / "fabric_profiles").glob("*.json"))

# Strict provenance fixtures shared with the other fabric-qualification consumers.
INVALID_DATES = (
    "2099-01-01", "20261207", "2024-W01-1", "2023-02-29", "2024-2-9",
    " 2024-02-29", "2024-02-29 ", "2024-02-29T00:00:00Z", "late 2026",
    None, True, 20261207, dt.datetime(2024, 2, 29),
)


def cli(*args):
    return subprocess.run([sys.executable, str(HERE / "stranded_capacity.py"), *args],
                          capture_output=True, text=True)


class ProfileValidation(unittest.TestCase):
    def test_shipped_profiles_qualify(self):
        self.assertEqual(len(PROFILES), 3)
        for p in PROFILES:
            with self.subTest(profile=p.name):
                doc = load_profile(p)
                self.assertEqual(doc["id"], p.stem)

    def test_each_required_field_missing_undated_or_bad_is_refused(self):
        base = json.loads(PROFILES[0].read_text())
        paths = list(base["provenance"])
        for path in paths:
            section, field = path.split(".")
            for mutation in ("drop_value", "drop_source", "bad_date", "nan", "negative", "bool"):
                doc = copy.deepcopy(base)
                if mutation == "drop_value":
                    del doc[section][field]
                elif mutation == "drop_source":
                    doc["provenance"][path]["source"] = " "
                elif mutation == "bad_date":
                    doc["provenance"][path]["as_of"] = "late 2026"
                elif mutation == "nan":
                    doc[section][field] = float("nan")
                elif mutation == "negative":
                    doc[section][field] = -1
                else:
                    doc[section][field] = True
                with self.subTest(path=path, mutation=mutation):
                    with self.assertRaises(FabricQualificationError) as error:
                        validate_profile(doc)
                    expected = {
                        "drop_value": f"{path} is missing",
                        "drop_source": f"provenance[{path!r}].source must be non-empty",
                        "bad_date": f"provenance[{path!r}].as_of must be YYYY-MM-DD",
                        "nan": f"{path} must be finite",
                        "negative": f"{path} must be",
                        "bool": f"{path} must be a number",
                    }
                    self.assertIn(expected[mutation], str(error.exception))

    def test_dates_are_calendar_days_through_today_utc(self):
        doc = load_profile(PROFILES[0])
        today = dt.datetime.now(dt.timezone.utc).date()
        tomorrow = (today + dt.timedelta(days=1)).isoformat()
        for path, entry in doc["provenance"].items():
            for bad in (*INVALID_DATES, tomorrow, dt.date(2024, 2, 29)):
                entry["as_of"] = bad
                with self.subTest(path=path, bad=bad):
                    with self.assertRaises(FabricQualificationError) as failure:
                        validate_profile(doc)
                    self.assertIn(f"provenance[{path!r}].as_of", str(failure.exception))
                    self.assertIn("YYYY-MM-DD", str(failure.exception))
            for good in ("2024-02-29", today.isoformat()):
                entry["as_of"] = good
                self.assertEqual(validate_profile(doc), doc)

    def test_direct_qualification_checks_dates_used_in_output(self):
        doc = load_profile(PROFILES[0])
        for path in ("scale_up.domain_size", "storage.checkpoint_bandwidth_gbps_per_accelerator"):
            doc["provenance"][path] = {"source": "test fixture", "as_of": "2099-01-01"}
            with self.subTest(path=path), self.assertRaisesRegex(FabricQualificationError, "as_of"):
                qualification(8, doc)
            doc["provenance"][path]["as_of"] = "2020-02-29"
            self.assertEqual(qualification(8, doc)["oldest_as_of"], "2020-02-29")

    def test_number_types_and_magnitudes_are_checked_before_conversion(self):
        for path in ("scale_up.domain_size", "scale_out.max_accelerators_per_fabric",
                     "scale_out.oversubscription", "scale_out.bandwidth_gbps_per_accelerator",
                     "scale_up.bandwidth_gbps_per_accelerator_unidirectional"):
            section, field = path.split(".")
            doc = load_profile(PROFILES[0])
            cases = [(10**400, "magnitude"), (10**15 + 1, "magnitude"), (float("inf"), "finite")]
            if field in ("domain_size", "max_accelerators_per_fabric"):
                cases.append((float(doc[section][field]), "positive integer"))
            for bad, reason in cases:
                doc[section][field] = bad
                with self.subTest(path=path, reason=reason), self.assertRaisesRegex(FabricQualificationError, reason):
                    qualification(155410, doc)
            doc[section][field] = 10**15
            self.assertEqual(validate_profile(doc), doc)

    def test_malformed_numeric_values_are_not_formatted(self):
        class Unprintable:
            def __repr__(self):
                raise RuntimeError("unexpected formatting")

        for bad in ([10**5000], {"nested": 10**5000}, Unprintable()):
            doc = load_profile(PROFILES[0])
            doc["scale_up"]["domain_size"] = bad
            for check in (validate_profile, lambda profile: qualification(8, profile)):
                with self.subTest(kind=type(bad).__name__), self.assertRaisesRegex(
                        FabricQualificationError, "scale_up.domain_size must be a number"):
                    check(doc)

    def test_unserializable_profile_extensions_fail_closed_and_recover(self):
        doc = load_profile(PROFILES[0])
        cyclic = []
        cyclic.append(cyclic)
        for section in ("scale_up", "scale_out", "storage", "provenance"):
            for key in (1, False, ("test",), 10**5000, "", "  ", "foo\nbar", "x\x00", "\u202e"):
                for nested in (False, True):
                    profile = copy.deepcopy(doc)
                    entry = {key: {"source": "test", "as_of": "2020-01-01"}}
                    if nested:
                        profile[section]["extra"] = [{"metadata": entry}]
                    else:
                        profile[section].update(entry)
                    for check in (validate_profile, lambda p: qualification(8, p)):
                        with self.subTest(section=section, nested=nested, key_type=type(key).__name__):
                            with self.assertRaises(FabricQualificationError):
                                check(profile)
            for bad in (float("nan"), float("inf"), b"bytes", object(), cyclic, "\ud800"):
                profile = copy.deepcopy(doc)
                profile[section]["extra"] = [{"metadata": bad}]
                with self.subTest(section=section, value_type=type(bad).__name__):
                    with self.assertRaises(FabricQualificationError):
                        qualification(8, profile)
            profile[section]["extra"] = [{"model / rev.": "GPU 𐐀", "note": None, "flags": [True, 2]}]
            self.assertEqual(validate_profile(profile), profile)
            result = qualification(8, profile)
            self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)

    def test_deeply_nested_profile_json_refuses_without_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile.json"
            path.write_text("[" * 5000 + "0" + "]" * 5000)
            # Some decoders finish parsing this depth. The profile is
            # invalid either way, and neither path should leak a parser error.
            with self.assertRaises(FabricQualificationError):
                load_profile(path)
            path.write_bytes(PROFILES[0].read_bytes())
            with patch("fabric.json.load", side_effect=RecursionError):
                with self.assertRaisesRegex(FabricQualificationError, "not valid JSON"):
                    load_profile(path)
            self.assertEqual(load_profile(path), load_profile(PROFILES[0]))

    def test_blank_provenance_key_cannot_backdate_cli_declaration(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = load_profile(PROFILES[0])
            path = Path(tmp) / "profile.json"
            args = ("--preset", "typical-composite", "--require-fabric", "--fabric", str(path), "--json")
            doc["provenance"]["  "] = {"source": "test", "as_of": "2020-01-01"}
            path.write_text(json.dumps(doc))
            result = cli(*args)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, "")
            self.assertIn("provenance", result.stderr)
            del doc["provenance"]["  "]
            path.write_text(json.dumps(doc))
            self.assertEqual(cli(*args).returncode, 0)

    def test_storage_and_failure_domains_are_mandatory(self):
        for key in ("storage", "failure_domains"):
            for value in (None, [], {}):
                doc = load_profile(PROFILES[0])
                doc[key] = value
                with self.subTest(key=key, value=value), self.assertRaisesRegex(FabricQualificationError, key):
                    validate_profile(doc)
        doc = load_profile(PROFILES[0])
        doc["storage"] = {"checkpoint_bandwidth_gbps_per_accelerator": None, "note": " "}
        with self.assertRaisesRegex(FabricQualificationError, "note"):
            validate_profile(doc)
        doc["storage"] = {"note": "source supplies no bandwidth"}
        with self.assertRaisesRegex(FabricQualificationError, "checkpoint_bandwidth"):
            validate_profile(doc)

    def test_checkpoint_value_requires_valid_dated_source_and_recovers(self):
        path = "storage.checkpoint_bandwidth_gbps_per_accelerator"
        field = path.split(".")[1]
        doc = load_profile(PROFILES[0])
        doc["storage"][field] = 1
        with self.assertRaisesRegex(FabricQualificationError, "provenance.*checkpoint_bandwidth"):
            validate_profile(doc)
        for bad, reason in (({"source": "", "as_of": "2024-02-29"}, "source"),
                            ({"source": "scenario", "as_of": "2099-01-01"}, "as_of")):
            doc["provenance"][path] = bad
            with self.assertRaisesRegex(FabricQualificationError, reason):
                validate_profile(doc)
        doc["provenance"][path] = {"source": "scenario", "as_of": "2024-02-29"}
        for bad in (0, -1, True, float("nan"), float("inf"), 10**400):
            doc["storage"][field] = bad
            with self.subTest(value=bad), self.assertRaisesRegex(FabricQualificationError, "storage.checkpoint"):
                validate_profile(doc)
        doc["storage"][field] = 0.5
        self.assertEqual(qualification(8, doc)["storage"][field], 0.5)

    def test_profile_sources_and_storage_are_current(self):
        rubin = load_profile(HERE / "fabric_profiles" / "vera-rubin-nvl72-1600g.json")
        for path in ("scale_up.bandwidth_gbps_per_accelerator_unidirectional", "scale_out.bandwidth_gbps_per_accelerator"):
            self.assertIn("developer.nvidia.com/blog/", rubin["provenance"][path]["source"])
        h100 = load_profile(HERE / "fabric_profiles" / "hgx-h100-8gpu-400g-roce.json")
        self.assertEqual(h100["storage"]["checkpoint_bandwidth_gbps_per_accelerator"], 0.977)

    def test_oversubscription_below_one_is_refused(self):
        doc = json.loads(PROFILES[0].read_text())
        doc["scale_out"]["oversubscription"] = 0.5
        with self.assertRaisesRegex(FabricQualificationError, "oversubscription must be >= 1"):
            validate_profile(doc)

    def test_wrong_schema_is_refused(self):
        doc = json.loads(PROFILES[0].read_text())
        doc["schema"] = "fabric-qualification/v0"
        with self.assertRaisesRegex(FabricQualificationError, "not a fabric-qualification/v1 profile"):
            validate_profile(doc)


class DeclarationBoundary(unittest.TestCase):
    def test_site_fields_belong_only_to_claims_regardless_of_value(self):
        doc = load_profile(PROFILES[0])
        expected = qualification(64, doc)
        for section in (None, "scale_up", "scale_out", "storage"):
            block = doc if section is None else doc[section]
            for name, values in (("sites", (1, 2, None)), ("single_fabric", (True, False, None)),
                                 ("site_claims", ([], [{"sites": 1}], None))):
                path = f"{section}.{name}" if section else name
                for value in values:
                    block[name] = value
                    for check in (validate_profile, lambda profile: qualification(64, profile)):
                        with self.subTest(path=path, value=value, check=check.__name__):
                            with self.assertRaises(FabricQualificationError) as failure:
                                check(doc)
                            self.assertIn(path, str(failure.exception))
                    del block[name]
                    self.assertEqual(qualification(64, doc), expected)

    def test_site_checks_leave_unrelated_metadata_intact(self):
        doc = load_profile(PROFILES[0])
        doc["provenance"]["sites"] = {"source": "fixture", "as_of": "2024-01-01"}
        doc["scale_out"]["note"] = "Separate sites need distinct fabrics."
        doc["scale_out"]["extra"] = {"sites": ["source A", "source B"]}
        doc["scale_out"]["reference_sites"] = 2
        self.assertEqual(validate_profile(doc), doc)
        self.assertEqual(qualification(64, doc)["scale_out"], doc["scale_out"])

    def test_site_checks_cover_both_mapping_and_serialized_snapshot(self):
        class FieldOnlyInJson(dict):
            def items(self):
                yield from super().items()
                yield "sites", 2

        class FieldOnlyInMapping(dict):
            def items(self):
                return ((k, v) for k, v in super().items() if k != "sites")

        doc = load_profile(PROFILES[0])
        block = doc["scale_out"]
        for variant in (FieldOnlyInJson(block), FieldOnlyInMapping(block, sites=2)):
            doc["scale_out"] = variant
            for check in (validate_profile, lambda profile: qualification(64, profile)):
                with self.subTest(variant=type(variant).__name__, check=check.__name__):
                    with self.assertRaisesRegex(FabricQualificationError, r"scale_out\.sites"):
                        check(doc)

    def test_cli_refuses_site_fields_before_accounting_and_recovers(self):
        doc = load_profile(HERE / "fabric_profiles" / "hgx-h100-8gpu-400g-roce.json")
        conflict = {"sites": 2, "single_fabric": False}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile.json"
            for flags in ((), ("--require-fabric",)):
                args = ("--preset", "harvard-aug2026", "--fabric", str(path), "--json", *flags)
                path.write_text(json.dumps(doc))
                clean = cli(*args)
                self.assertEqual(clean.returncode, 0, clean.stderr)
                for section, fields in ((None, conflict), ("scale_out", conflict),
                                        ("scale_up", {"single_fabric": True}), ("storage", {"site_claims": []})):
                    bad = copy.deepcopy(doc)
                    (bad if section is None else bad[section]).update(fields)
                    path.write_text(json.dumps(bad))
                    with self.subTest(section=section, flags=flags):
                        result = cli(*args)
                        self.assertEqual(result.returncode, 2)
                        self.assertEqual(result.stdout, "")
                        self.assertTrue(result.stderr.startswith("REFUSE:"), result.stderr)
                        self.assertIn("claim", result.stderr)
                        self.assertNotIn("Traceback", result.stderr)
                path.write_text(json.dumps(doc))
                recovered = cli(*args)
                self.assertEqual(recovered.returncode, 0, recovered.stderr)
                self.assertEqual(recovered.stdout, clean.stdout)

    def test_duplicate_json_names_are_refused_at_every_depth(self):
        doc = json.loads(PROFILES[0].read_text())
        original = json.dumps(doc)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.json"
            for raw in (
                '{"id": "old",' + original[1:],
                original.replace('"domain_size":', '"domain_size": 1, "domain_size":'),
                original.replace('"domain_size":', r'"domain\u005fsize": 1, "domain_size":'),
                original.replace('"as_of":', '"as_of": "2020-01-01", "as_of":', 1),
                '{"extra": [[{"tag": 1, "tag": 1}]],' + original[1:],
                '{"evidence_class": "MEASURED",' + original[1:],
            ):
                path.write_text(raw)
                self.assertNotEqual(raw, original)
                with self.assertRaisesRegex(FabricQualificationError, "duplicate"):
                    load_profile(path)
            path.write_text(original)
            self.assertEqual(load_profile(path), doc)

    def test_declared_profiles_cannot_promote_measurements_or_embed_receipts(self):
        receipt = {"source": "fixture", "as_of": "2024-01-01", "cluster_id": "c", "run_id": "r"}
        invalid = [
            {"evidence_class": level} for level in
            ("MEASURED", "EMULATED-MEASURED", "production_qualified", "ＭＥＡＳＵＲＥＤ", "measured ", {}, True)
        ]
        invalid += [{name: "MEASURED"} for name in
                    ("evidence class", "evidence.class", "evidenceClass", "ｅvidenceClass", "evidence\u200bclass")]
        invalid += [{name: receipt} for name in
                    ("measurement_receipt", "receipt", "evidenceReceipt", "Measurement.Receipt", "measurｅment receipt")]
        invalid += [{name: True} for name in ("measured", "isMeasured", "measured_at", "measuredValue", "measurementSource")]
        invalid += [{"observation": receipt}, {"labels": ["eMulaTed-measURed"]}]
        for fields in invalid:
            for section in (None, "storage", "scale_up", "scale_out", "provenance"):
                doc = load_profile(PROFILES[0])
                if section is None:
                    doc.update(fields)
                else:
                    doc[section]["extra"] = [{"inner": [fields]}]
                for check in (validate_profile, lambda profile: qualification(64, profile)):
                    with self.subTest(section=section, fields=fields), self.assertRaises(FabricQualificationError):
                        check(doc)
        for label in ("ASSUMPTION", "scenario", "SIMULATED"):
            doc = load_profile(PROFILES[0])
            doc["evidence_class"] = label
            doc["provenance"]["scale_up.domain_size"]["source"] = "Published estimates, not measured throughput"
            self.assertEqual(qualification(64, doc)["evidence_class"], label)

    def test_nested_metadata_is_a_snapshot_in_both_directions(self):
        doc = load_profile(PROFILES[0])
        doc["storage"]["extra"] = [{"chip": {"revision": "A"}}]
        validated = validate_profile(doc)
        result = qualification(64, doc)
        doc["storage"]["extra"][0]["chip"]["revision"] = "B"
        for returned in (validated, result):
            self.assertEqual(returned["storage"]["extra"][0]["chip"], {"revision": "A"})
            returned["storage"]["extra"][0]["chip"]["revision"] = "C"
            self.assertEqual(doc["storage"]["extra"][0]["chip"]["revision"], "B")

    def test_cli_declared_only_refuses_before_accounting_and_recovers(self):
        doc = load_profile(PROFILES[0])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.json"
            args = ("--preset", "typical-composite", "--fabric", str(path), "--require-fabric", "--json")
            for raw in (
                json.dumps(doc).replace('"domain_size":', '"domain_size": 1, "domain_size":'),
                json.dumps(dict(doc, evidence_class="MEASURED")),
                json.dumps(dict(doc, storage=dict(doc["storage"], measurement_receipt={"value": 1}))),
            ):
                path.write_text(raw)
                result = cli(*args)
                self.assertEqual(result.returncode, 2)
                self.assertIn("REFUSE:", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(result.stdout, "")
            path.write_text(json.dumps(doc))
            result = cli(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            expected = qualification(PRESETS["typical-composite"].gpus, doc)
            self.assertEqual(json.loads(result.stdout)["fabric_qualification"], expected)


class Qualification(unittest.TestCase):
    def test_without_profile_result_is_unqualified_not_silent(self):
        q = qualification(1024, None)
        self.assertEqual(q["status"], "UNQUALIFIED")

    def test_fleet_larger_than_one_fabric_is_refused(self):
        doc = load_profile(HERE / "fabric_profiles" / "gb300-nvl72-800g.json")
        limit = doc["scale_out"]["max_accelerators_per_fabric"]
        self.assertEqual(qualification(limit, doc)["status"], "FABRIC_DECLARED")
        with self.assertRaisesRegex(FabricQualificationError, "exceed the profile's max_accelerators_per_fabric"):
            qualification(limit + 1, doc)

    def test_result_schema_and_status_only_declare_the_fabric(self):
        doc = load_profile(PROFILES[0])
        doc["scale_out"]["bandwidth_gbps_per_accelerator"] = 0.001
        for profile, expected in ((doc, "FABRIC_DECLARED"), (None, "UNQUALIFIED")):
            q = qualification(8, profile)
            self.assertEqual(q["schema"], "scheduler-fabric-accounting/v1")
            self.assertEqual(q["status"], expected)
            self.assertIn("fabric-independent accounting", q["note"])
            if profile:
                self.assertEqual(q["failure_domains"], doc["failure_domains"])

    def test_rerun_reproduces_all_rows_without_reporting_refused_hours(self):
        # The generator writes beside its own script. Start without a result file.
        with tempfile.TemporaryDirectory() as tmp:
            scratch = Path(tmp)
            for name in ("fabric_rerun.py", "fabric.py", "stranded_capacity.py"):
                shutil.copyfile(HERE / name, scratch / name)
            shutil.copytree(HERE / "fabric_profiles", scratch / "fabric_profiles")
            run = subprocess.run([sys.executable, "fabric_rerun.py"], cwd=scratch, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            generated = (scratch / "fabric_rerun.json").read_bytes()
        self.assertEqual(generated, (HERE / "fabric_rerun.json").read_bytes())
        output = json.loads(generated)
        self.assertEqual(len(output["rows"]), 24)
        refused = [r for r in output["rows"] if r["fabric_status"].startswith("REFUSED")]
        self.assertEqual(len(refused), 6)
        for row in refused:
            self.assertIsNone(row["usable_gpu_hours"])
            self.assertIsNone(row["stranded_gpu_hours"])
        declared = [r for r in output["rows"] if r["fabric_status"] == "FABRIC_DECLARED"]
        self.assertTrue(declared)
        for row in output["rows"]:
            if row["fabric_status"] in ("FABRIC_DECLARED", "UNQUALIFIED"):
                result = compute(PRESETS[row["preset"]])
                self.assertEqual(row["usable_gpu_hours"], result.usable_gpu_hours)
                self.assertEqual(row["stranded_gpu_hours"], result.stranded_gpu_hours)

    def test_direct_callers_must_supply_a_bounded_gpu_count(self):
        for profile in (load_profile(PROFILES[0]), None):
            for count in (float("nan"), float("-inf"), float("inf"), 0, -5, True, False,
                          8.5, 8.0, "8", None, 10**15 + 1, 10**5000):
                with self.subTest(type=type(count)), self.assertRaisesRegex(FabricQualificationError, "gpus"):
                    qualification(count, profile)
            self.assertEqual(qualification(1, profile)["accelerators"], 1)
        self.assertEqual(qualification(10**15, None)["accelerators"], 10**15)

    def test_extra_provenance_and_domains_require_meaningful_text(self):
        for value in ("", "  ", True, 123, None, ["x"]):
            doc = load_profile(PROFILES[0])
            doc["failure_domains"].append(value)
            with self.subTest(value=value), self.assertRaisesRegex(FabricQualificationError, "failure_domains"):
                qualification(8, doc)
            doc["failure_domains"] = ["rack"]
            doc["provenance"]["extra"] = {"source": value, "as_of": "2020-01-01"}
            with self.subTest(value=value), self.assertRaisesRegex(FabricQualificationError, "extra.*source"):
                qualification(8, doc)
            doc["provenance"]["extra"]["source"] = "synthetic fixture"
            self.assertEqual(qualification(8, doc)["oldest_as_of"], "2020-01-01")

    def test_programmatic_provenance_keys_must_be_strings_before_formatting(self):
        original = load_profile(PROFILES[0])
        reference = qualification(8, original)
        for key in (1, None, False, ("source",), 10**5000):
            for entry in ({"source": "synthetic", "as_of": "2020-01-01"},
                          {"source": " ", "as_of": "2020-01-01"}, {}):
                with self.subTest(key_type=type(key).__name__, entry=entry):
                    doc = copy.deepcopy(original)
                    doc["provenance"][key] = entry
                    for check in (validate_profile, lambda profile: qualification(8, profile)):
                        with self.assertRaisesRegex(FabricQualificationError, "provenance.*string"):
                            check(doc)
                    del doc["provenance"][key]
                    self.assertEqual(qualification(8, doc), reference)

    def test_qualification_does_not_change_gpu_hours(self):
        s = PRESETS["typical-composite"]
        before = compute(s).as_dict()
        qualification(s.gpus, load_profile(PROFILES[0]))
        self.assertEqual(compute(s).as_dict(), before)


class Cli(unittest.TestCase):
    def test_require_fabric_refuses_unqualified(self):
        run = cli("--preset", "typical-composite", "--require-fabric", "--json")
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stdout, "")
        self.assertIn("REFUSE: --require-fabric: no fabric profile given", run.stderr)

    def test_fabric_profile_qualifies_json_output(self):
        run = cli("--preset", "typical-composite", "--fabric", str(HERE / "fabric_profiles" / "vera-rubin-nvl72-1600g.json"),
                  "--require-fabric", "--json")
        self.assertEqual(run.returncode, 0, run.stderr)
        out = json.loads(run.stdout)
        self.assertEqual(out["fabric_qualification"]["status"], "FABRIC_DECLARED")
        self.assertEqual(out["fabric_qualification"]["profile_id"], "vera-rubin-nvl72-1600g")
        self.assertEqual(out["result"], compute(PRESETS["typical-composite"]).as_dict())

    def test_named_fabric_text_is_accounting_only(self):
        run = cli("--preset", "typical-composite", "--fabric", str(PROFILES[0]))
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("FABRIC_DECLARED", run.stdout)
        self.assertIn("fabric-independent accounting", run.stdout)
        self.assertNotIn("UNQUALIFIED", run.stdout)

    def test_default_output_is_flagged_unqualified(self):
        run = cli("--preset", "typical-composite")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("fabric: UNQUALIFIED", run.stdout)

    def test_broken_or_missing_profile_is_refused_then_recovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            doc = json.loads(PROFILES[0].read_text())
            del doc["provenance"]["scale_out.oversubscription"]
            bad.write_text(json.dumps(doc))
            run = cli("--preset", "typical-composite", "--fabric", str(bad), "--json")
            self.assertEqual(run.returncode, 2)
            self.assertIn("provenance['scale_out.oversubscription'] is missing", run.stderr)
            run = cli("--preset", "typical-composite", "--fabric", str(Path(tmp) / "missing.json"), "--json")
            self.assertEqual(run.returncode, 2)
            self.assertIn("REFUSE: cannot read fabric profile", run.stderr)
            doc["provenance"]["scale_out.oversubscription"] = json.loads(PROFILES[0].read_text())["provenance"]["scale_out.oversubscription"]
            bad.write_text(json.dumps(doc))
            run = cli("--preset", "typical-composite", "--fabric", str(bad), "--json")
            self.assertEqual(run.returncode, 0, run.stderr)

    def test_invalid_profile_date_refused_before_reporting_capacity_then_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "profile.json"
            doc = load_profile(PROFILES[0])
            args = ("--preset", "typical-composite", "--require-fabric", "--fabric", str(path), "--json")
            for bad in ("2099-01-01", "20261207"):
                doc["provenance"]["scale_out.oversubscription"]["as_of"] = bad
                path.write_text(json.dumps(doc))
                run = cli(*args)
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertEqual(run.stdout, "")
                self.assertIn("provenance['scale_out.oversubscription'].as_of", run.stderr)
            doc["provenance"]["scale_out.oversubscription"]["as_of"] = "2024-02-29"
            path.write_text(json.dumps(doc))
            run = cli(*args)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(json.loads(run.stdout)["fabric_qualification"]["status"], "FABRIC_DECLARED")

    def test_fleet_over_fabric_limit_is_refused_via_cli(self):
        run = cli("--gpus", "30000", "--fabric", str(HERE / "fabric_profiles" / "gb300-nvl72-800g.json"))
        self.assertEqual(run.returncode, 2)
        self.assertIn("not one coherent cluster", run.stderr)


if __name__ == "__main__":
    unittest.main()
