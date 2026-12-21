"""Offline pressure calibration review. All intervals include start and exclude end."""
import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict
import csv
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
import io
import json
from pathlib import Path
import re


def rows(raw, header):
    reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    fields = header.split()
    if next(reader, None) != fields:
        raise ValueError("expected " + ",".join(fields))
    for row in reader:
        if len(row) != len(fields):
            raise ValueError(f"invalid row width on line {reader.line_num}")
        yield row


def key(value):
    if not re.fullmatch("[A-Za-z0-9_-]{1,40}", value):
        raise ValueError("invalid identifier")
    return value


def instant(value):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", value):
        raise ValueError("expected whole seconds with UTC offset")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def stamp(value):
    return value.isoformat().replace("+00:00", "Z")


def span(start, end):
    left, right = instant(start), instant(end)
    if right <= left:
        raise ValueError("empty or reversed interval")
    return left, right


def pascals(value, unit):
    scale = {"Pa": 1, "kPa": 1000, "bar": 100000}
    if unit not in scale or not re.fullmatch(r"-?[0-9]{1,12}(\.[0-9]{1,8})?", value):
        raise ValueError("expected decimal Pa, kPa or bar")
    return Decimal(value) * scale[unit]


def manifest(raw):
    result = {}
    for run, start, end, roster in rows(raw, "run start end sensors"):
        sensors = [key(s) for s in roster.split()]
        if run in result or not sensors or len(sensors) != len(set(sensors)):
            raise ValueError("duplicate run or invalid sensor list")
        result[key(run)] = (*span(start, end), sensors)
    if not result:
        raise ValueError("empty manifest")
    return result


class Register:
    def __init__(self, raw, holds=None):
        self.certs = {}
        self.indices = {}
        changes = defaultdict(lambda: defaultdict(list))
        for cert, sensor, start, end, low, high, unit, withdrawn in rows(
                raw, "certificate sensor start end low high unit withdrawn"):
            left, right = span(start, end)
            limits = pascals(low, unit), pascals(high, unit)
            if limits[0] >= limits[1] or cert in self.certs:
                raise ValueError("invalid limits or duplicate certificate")
            self.certs[key(cert)] = limits
            changes[key(sensor)][left].append(("valid", cert, True))
            changes[sensor][right].append(("valid", cert, False))
            if withdrawn:
                at = instant(withdrawn)
                if not left <= at < right:
                    raise ValueError("withdrawal outside certificate")
                changes[sensor][at].append(("withdrawn", cert, True))
                changes[sensor][right].append(("withdrawn", cert, False))
        notices = set()
        if holds is not None:
            for notice, sensor, start, end in rows(holds, "notice sensor start end"):
                if notice in notices:
                    raise ValueError("duplicate notice")
                notices.add(key(notice))
                left, right = span(start, end)
                changes[key(sensor)][left].append(("holds", notice, True))
                changes[sensor][right].append(("holds", notice, False))
        # Resolve every simultaneous change before classifying the new interval.
        for sensor, events in changes.items():
            active = dict(valid=set(), withdrawn=set(), holds=set())
            times = sorted(events)
            states = []
            for t in times:
                for name, ref, add in events[t]:
                    group = active[name]
                    (group.add if add else group.remove)(ref)
                usable = active["valid"] - active["withdrawn"]
                reasons = []
                if not usable:
                    reasons.append("withdrawn" if active["withdrawn"] else "uncovered")
                elif len(usable) > 1:
                    reasons.append("overlap")
                if active["holds"]:
                    reasons.append("hold")
                states.append(dict(certificates=sorted(usable), holds=sorted(active["holds"]),
                                   withdrawn=sorted(active["withdrawn"]), reasons=reasons))
            self.indices[sensor] = times, states

    def state(self, sensor, when):
        times, states = self.indices.get(sensor, ([], []))
        index = bisect_right(times, when) - 1
        if index < 0:
            return dict(certificates=[], withdrawn=[], holds=[], reasons=["uncovered"])
        return states[index]

    def windows(self, sensor, start, end):
        times, _ = self.indices.get(sensor, ([], []))
        edges = [start] + times[bisect_right(times, start):bisect_left(times, end)] + [end]
        for a, b in zip(edges, edges[1:]):
            status = self.state(sensor, a)
            if status["reasons"]:
                yield dict(start=stamp(a), end=stamp(b), seconds=int((b - a).total_seconds()), **status)


def schedule(reg, runs):
    conflicts = []
    for run, (start, end, sensors) in runs.items():
        for sensor in sensors:
            for gap in reg.windows(sensor, start, end):
                conflicts.append(dict(run=run, sensor=sensor, **gap))
    return sorted(conflicts, key=lambda x: (x["start"], x["run"], x["sensor"]))


def audit(reg, runs, raw):
    seen = set()
    present = set()
    results = []
    for run, sensor, time, value, unit in rows(raw, "run sensor time pressure unit"):
        t = instant(time)
        if run not in runs or sensor not in runs[run][2]:
            raise ValueError("unlisted run or sensor")
        if not runs[run][0] <= t < runs[run][1] or (run, sensor, t) in seen:
            raise ValueError("outside run or duplicate reading")
        seen.add((run, sensor, t))
        present.add((run, sensor))
        status = reg.state(sensor, t)
        reasons = list(status["reasons"])
        pressure = None
        if not value:
            if unit:
                pascals("0", unit)
            reasons.append("missing_value")
        else:
            pressure = pascals(value, unit)
            if len(status["certificates"]) == 1:
                low, high = reg.certs[status["certificates"][0]]
                if not low <= pressure <= high:
                    reasons.append("outside_range")
        results.append({**status, "run": run, "sensor": sensor, "time": stamp(t),
                        "pressure_pa": None if pressure is None else format(pressure, "f"),
                        "reasons": reasons})
    missing = [dict(run=run, sensor=s) for run, (_, _, sensors) in runs.items()
               for s in sensors if (run, s) not in present]
    gaps = schedule(reg, runs)
    flagged = [item for item in results if item["reasons"]]
    return dict(readings=results, flagged=len(flagged), missing=missing, gaps=gaps,
                review_runs=sorted({r["run"] for r in flagged + gaps + missing}))


def compare(before, after):
    changes = []
    for old, new in zip(before["readings"], after["readings"]):
        if old != new:
            kind = "changed"
            if bool(old["reasons"]) != bool(new["reasons"]):
                kind = "flagged" if new["reasons"] else "released"
            changes.append(dict(kind=kind, before=old, after=new))
    return dict(changes=changes, amended_gaps=after["gaps"], review_runs=after["review_runs"])


def report(files):
    runs = manifest(files["runs"])
    reg = Register(files["register"], files.get("holds"))
    result = audit(reg, runs, files["readings"])
    result["sha256"] = {k: sha256(v).hexdigest() for k, v in files.items()}
    if "amended" in files:
        new = Register(files["amended"], files.get("holds"))
        result["amendment"] = compare(result, audit(new, runs, files["readings"]))
    if "plan" in files:
        plan = manifest(files["plan"])
        if plan.keys() & runs.keys():
            raise ValueError("plan reuses a recorded run")
        conflicts = schedule(reg, plan)
        first = {}
        for gap in conflicts:
            first.setdefault(gap["sensor"], gap["start"])
        result["plan"] = dict(conflicts=conflicts, first_blocked_utc=first,
                              clear_runs=sorted(plan.keys() - {g["run"] for g in conflicts}))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("register", "runs", "readings", "--holds", "--plan", "--amended"):
        parser.add_argument(argument, type=Path)
    args = parser.parse_args()
    try:
        data = {k: v.read_bytes() for k, v in vars(args).items() if v is not None}
        print(json.dumps(report(data), indent=2))
    except (ValueError, OverflowError, OSError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
