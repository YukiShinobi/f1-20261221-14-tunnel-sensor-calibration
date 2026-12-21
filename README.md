# Wind-tunnel pressure calibration review

A pressure reading can look plausible and still need review. In run R1, sensor P1 records 1 kPa at exactly 10:00 UTC. Its first certificate has just expired. The next one begins five minutes later.

![Pressure sensor P1 lacks coverage between 10:00 and 10:05. An amendment closes the gap.](coverage.svg)

## Reproduce the audit

Use Python 3.10+ with the standard library. All dates, sensors, certificates and readings in these examples are synthetic.

```sh
python calibration.py register.csv runs.csv readings.csv
python calibration.py register.csv runs.csv readings.csv --holds holds.csv --amended amended.csv --plan plan.csv
python -m unittest -v
```

The first command flags **two of seven readings**. One falls in the gap. The other reaches 2,001 Pa against an inclusive 2,000 Pa ceiling. Run R2 also lacks every expected P2 reading. The JSON report keeps absent sensors separate from blank values.

## Investigate a change

| Question | Where to look in the second report |
| --- | --- |
| Was the entire run covered? | `gaps` splits the run at each change in certificate or hold status, even between samples. |
| Which samples need a second look after a drift investigation? | `holds` on each reading lists applicable notice IDs. DRIFT-1 affects P1 on R2 despite a valid C2. |
| What did a corrected register change? | `amendment.changes` pairs the old and new decisions. The P1 gap closes, but withdrawing C3 at 10:05 flags a P2 reading. A third reading remains flagged for a different reason. |
| When does each sensor first block planned work? | `plan.first_blocked_utc` shows when to have replacement evidence ready. R3 crosses the May expiry at midnight. P3 has no record for R4. |

The plan always uses the original register and any supplied holds. Pass the amended register as the first argument to plan against it. A release means that the reading cleared these checks only. The report cannot establish sensor accuracy or approve a tunnel run.

## Review your own records

Keep permitted captures in `local-data/`. Use the example UTF-8 CSV headers in order. Every input has a SHA-256 digest in the report. Keep acquisition details and rights with the source files. IDs use 1–40 ASCII letters, digits, hyphens or underscores. Supply whole seconds with Z or a numeric UTC offset. All intervals include the start and exclude the end.

- **Register** — one unique certificate ID per row. Enter a signed low and high on the same pressure reference as the sensor. Leaving withdrawal empty keeps the certificate usable until expiry. Two simultaneously usable certificates require review.
- **Runs and plan** — list each run once with its space-separated expected sensors. Use distinct IDs for planned runs. The audit checks presence and calibration coverage. It assumes no sampling frequency.
- **Readings** — use one row per run, sensor and instant. Decimal Pa, kPa and bar convert exactly to pascals with up to eight fractional digits in the input. Blank pressure stays missing. Duplicate instants, unknown sensors, unsupported units and out-of-run samples stop the audit.
- **Holds** — supply explicit review intervals by sensor with unique notice IDs. Holds can overlap. They preserve the underlying certificate history.
