import hashlib
import importlib.util
import json
import math
from pathlib import Path
import unittest
from xml.etree import ElementTree

spec = importlib.util.spec_from_file_location("study", Path(__file__).with_name("run.py"))
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


class Reproduction(unittest.TestCase):
    def test_reference_and_units(self):
        # Integer tail counts, not rounded percentages, are the reference.
        expected = [
            ("Calibration > 4  (10330/124612)", 100 * 10330 / 124612),
            ("Calibration > 8  (1537/124612)", 100 * 1537 / 124612),
            ("Calibration > 16  (251/124612)", 100 * 251 / 124612),
            ("Calibration > 32  (24/124612)", 100 * 24 / 124612),
            ("Validation > 4  (3709/26820)", 100 * 3709 / 26820),
            ("Validation > 8  (904/26820)", 100 * 904 / 26820),
            ("Validation > 16  (274/26820)", 100 * 274 / 26820),
            ("Validation > 32  (48/26820)", 100 * 48 / 26820),
        ]
        raw = study.INPUT.read_bytes()
        self.assertEqual(study.analyze(raw.decode("utf-8")), expected)
        digest = "c6e26de8aa9a935883f7191a85de20b327cbc791a621c310700db6893747d6e6"
        self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
        result = study.outputs(raw)
        evidence = "DERIVED · historical attempts"
        unit = "Percent of attempts wider than threshold"
        self.assertEqual(json.loads(result["values.json"]), {
            "evidence": evidence, "unit": unit, "source_sha256": digest,
            "as_of": "2026-12-13", "results": dict(expected),
        })
        svg = ElementTree.fromstring(result["plot.svg"])
        text = [node.text for node in svg.findall(".//{*}text")]
        self.assertEqual(text[1], f"{evidence}  /  {unit}")
        labels = [cell for name, value in expected for cell in (name, f"{value:.3f}")]
        self.assertEqual(text[2:], labels + ["0", "15"])

    def test_refuse_drift_and_recover(self):
        raw = study.INPUT.read_bytes()
        with self.assertRaisesRegex(ValueError, "source drift"):
            study.outputs(raw + b" ")
        result = study.outputs(raw)
        for name, content in result.items():
            self.assertEqual((study.HERE / name).read_text(), content)

    def test_tail_percentages_match_direct_probability_sums(self):
        data = study.INPUT.read_text()
        probabilities = json.loads(data)
        rows = study.analyze(data)
        for i, split in enumerate(("calibration", "validation")):
            sizes = probabilities[split]["size_probability"]
            for j, width in enumerate((4, 8, 16, 32)):
                tail = math.fsum(p for size, p in sizes.items() if int(size) > width)
                self.assertAlmostEqual(rows[4 * i + j][1], 100 * tail, places=12)

    def test_unrepresentable_counts_refused_before_rounding(self):
        for n, sizes in ((True, {"1": 1}), (2, {"1": 1.01, "2": -0.01}),
                         (2, {"1": True}), (2, {"1": 0.62, "2": 0.38})):
            source = json.loads(study.INPUT.read_text())
            source["validation"].update(attempts=n, size_probability=sizes)
            with self.subTest(n=n, sizes=sizes), self.assertRaises(ValueError):
                study.analyze(json.dumps(source))
