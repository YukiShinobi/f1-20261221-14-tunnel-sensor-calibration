import json
from pathlib import Path
import subprocess
import sys
import unittest

from calibration import Register, instant, pascals, report


def files(*extras):
    return {k: Path(k + ".csv").read_bytes() for k in ("register", "runs", "readings", *extras)}


def at(hms):
    return instant("2026-04-10T" + hms + "Z")


class Calibration(unittest.TestCase):
    def test_utc_and_exclusive_end(self):
        reg = Register(files()["register"])
        self.assertEqual(reg.state("P1", at("09:59:59"))["certificates"], ["C1"])
        self.assertEqual(reg.state("P1", instant("2026-04-10T11:00:00+01:00"))["reasons"],
                         ["uncovered"])
        self.assertEqual(reg.state("P1", at("10:05:00"))["certificates"], ["C2"])

    def test_overlap_is_ambiguous(self):
        data = files()
        data["register"] = data["register"].replace(b"10:05:00", b"09:58:00")
        r = report(data)
        self.assertEqual(r["readings"][0]["certificates"], ["C1", "C2"])
        self.assertEqual(r["gaps"][0]["seconds"], 120)
        self.assertEqual(r["readings"][0]["reasons"], ["overlap"])

    def test_exact_conversion_and_inclusive_range(self):
        self.assertEqual(pascals("-0.01", "bar"), pascals("-1", "kPa"))
        r = report(files())
        self.assertEqual(r["readings"][3]["reasons"], [])
        self.assertEqual(r["readings"][5]["reasons"], ["outside_range"])

    def test_missing_sensor_and_value_differ(self):
        data = files()
        data["readings"] = data["readings"].replace(b"-0.5,kPa", b",kPa")
        r = report(data)
        self.assertEqual(r["missing"], [dict(run="R2", sensor="P2")])
        self.assertEqual(r["readings"][-1]["reasons"], ["missing_value"])
        self.assertIsNone(r["readings"][-1]["pressure_pa"])

    def test_gap_without_samples(self):
        data = files()
        data["readings"] = b"\n".join(line for line in data["readings"].splitlines()
                                      if b"T10:00:00" not in line)
        r = report(data)
        self.assertEqual([g["seconds"] for g in r["gaps"]], [300])
        self.assertEqual(r["flagged"], 1)

    def test_holds_preserve_certificates(self):
        r = report(files("holds"))
        self.assertEqual(r["readings"][-1]["holds"], ["DRIFT-1"])
        self.assertEqual(r["readings"][-1]["certificates"], ["C2"])
        self.assertEqual(r["gaps"][-1]["seconds"], 300)

    def test_amendment_reclassifies_without_altering_baseline(self):
        r = report(files("amended"))
        a = r["amendment"]
        self.assertEqual([c["kind"] for c in a["changes"]], ["released", "flagged", "changed"])
        self.assertEqual(a["changes"][1]["after"]["withdrawn"], ["C3"])
        self.assertEqual(r["gaps"][0]["sensor"], "P1")
        self.assertEqual({g["sensor"] for g in a["amended_gaps"]}, {"P2"})

    def test_plan_first_block_and_clear_runs(self):
        data = files("plan")
        data["plan"] += b"R5,2026-04-15T00:00:00Z,2026-05-01T00:00:00Z,P2\n"
        plan = report(data)["plan"]
        self.assertEqual(plan["first_blocked_utc"]["P1"], "2026-05-01T00:00:00Z")
        self.assertEqual(plan["first_blocked_utc"]["P3"], "2026-05-02T09:00:00Z")
        self.assertEqual(plan["clear_runs"], ["R5"])

    def test_reject_malformed_inputs(self):
        for field, old, new in [
            ("readings", b",bar", b",psi"), ("readings", b"0.01", b"NaN"),
            ("readings", b"09:59:00Z", b"09:59:00"), ("readings", b"09:59:00", b"10:10:00"),
            ("readings", b"R1,P2", b"R1,P3"), ("runs", b"P1 P2", b"P1 P1"),
            ("runs", b"T09:55", b"T10:10"), ("register", b"C2", b"C1"),
            ("register", b"-2000,2000", b"2000,2000")]:
            with self.subTest(new=new), self.assertRaises(ValueError):
                data = files()
                data[field] = data[field].replace(old, new)
                report(data)

    def test_duplicate_in_different_offset(self):
        data = files()
        data["readings"] += b"R1,P1,2026-04-10T10:59:00+01:00,9,Pa\n"
        with self.assertRaises(ValueError):
            report(data)

    def test_cli(self):
        output = subprocess.check_output([sys.executable, "calibration.py", "register.csv",
                                          "runs.csv", "readings.csv", "--holds", "holds.csv",
                                          "--amended", "amended.csv", "--plan", "plan.csv"])
        r = json.loads(output)
        self.assertEqual(len(r["sha256"]), 6)
        self.assertEqual(r["flagged"], 3)
        self.assertEqual(r["review_runs"], ["R1", "R2"])
