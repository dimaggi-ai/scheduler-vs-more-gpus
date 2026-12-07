"""Fabric qualification for the stranded-capacity calculator (tracker #143).

Run: python3 calculator/test_fabric_qualification.py
"""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fabric import FabricQualificationError, load_profile, qualification, validate_profile  # noqa: E402
from stranded_capacity import PRESETS, compute  # noqa: E402

PROFILES = sorted((HERE / "fabric_profiles").glob("*.json"))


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
                with self.subTest(path=path, mutation=mutation), self.assertRaises(FabricQualificationError):
                    validate_profile(doc)

    def test_oversubscription_below_one_is_refused(self):
        doc = json.loads(PROFILES[0].read_text())
        doc["scale_out"]["oversubscription"] = 0.5
        with self.assertRaises(FabricQualificationError):
            validate_profile(doc)

    def test_wrong_schema_is_refused(self):
        doc = json.loads(PROFILES[0].read_text())
        doc["schema"] = "fabric-qualification/v0"
        with self.assertRaises(FabricQualificationError):
            validate_profile(doc)


class Qualification(unittest.TestCase):
    def test_without_profile_result_is_unqualified_not_silent(self):
        q = qualification(1024, None)
        self.assertEqual(q["status"], "UNQUALIFIED")

    def test_fleet_larger_than_one_fabric_is_refused(self):
        doc = load_profile(HERE / "fabric_profiles" / "gb300-nvl72-800g.json")
        limit = doc["scale_out"]["max_accelerators_per_fabric"]
        self.assertEqual(qualification(limit, doc)["status"], "QUALIFIED")
        with self.assertRaises(FabricQualificationError):
            qualification(limit + 1, doc)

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
        self.assertIn("REFUSE", run.stderr)

    def test_fabric_profile_qualifies_json_output(self):
        run = cli("--preset", "typical-composite", "--fabric", str(HERE / "fabric_profiles" / "vera-rubin-nvl72-1600g.json"),
                  "--require-fabric", "--json")
        self.assertEqual(run.returncode, 0, run.stderr)
        out = json.loads(run.stdout)
        self.assertEqual(out["fabric_qualification"]["status"], "QUALIFIED")
        self.assertEqual(out["fabric_qualification"]["profile_id"], "vera-rubin-nvl72-1600g")
        self.assertEqual(out["result"], compute(PRESETS["typical-composite"]).as_dict())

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
            run = cli("--preset", "typical-composite", "--fabric", str(Path(tmp) / "missing.json"), "--json")
            self.assertEqual(run.returncode, 2)
            doc["provenance"]["scale_out.oversubscription"] = json.loads(PROFILES[0].read_text())["provenance"]["scale_out.oversubscription"]
            bad.write_text(json.dumps(doc))
            run = cli("--preset", "typical-composite", "--fabric", str(bad), "--json")
            self.assertEqual(run.returncode, 0, run.stderr)

    def test_fleet_over_fabric_limit_is_refused_via_cli(self):
        run = cli("--gpus", "30000", "--fabric", str(HERE / "fabric_profiles" / "gb300-nvl72-800g.json"))
        self.assertEqual(run.returncode, 2)
        self.assertIn("not one coherent cluster", run.stderr)


if __name__ == "__main__":
    unittest.main()
