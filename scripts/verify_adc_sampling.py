"""Reproduce the ADC example and compare numerical integration with the analytic result."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
from pathlib import Path

from eprj3_eco_pilot.divider_dc import ADCRequest, plan_dc
from eprj3_eco_pilot.parser import load_project

ROOT = Path(__file__).resolve().parents[1]
CASES = {
    "checked": {450: "no_solution", 500: "no_solution", 503: "no_solution", 504: "propose", 600: "propose", 1000: "propose"},
    "verified": {450: "no_solution", 500: "no_solution", 503: "no_solution", 504: "keep", 600: "keep", 1000: "keep"},
}
MEASUREMENT = re.compile(r"^error_(before|after)_v\s*=\s*(\S+)", re.MULTILINE)
LIMIT_LSB = 0.001


def check_log(log: str, answer: dict) -> list[dict]:
    a = answer["assumptions"]
    step = a["reference_v"] / (2 ** a["bits"])
    readings = MEASUREMENT.findall(log)
    expected = ["before", "after"] if answer["candidate"] else ["before"]
    if sorted(name for name, _ in readings) != sorted(expected):
        raise ValueError(f"Missing or duplicate measurements, expected {expected}")
    rows = []
    for name, raw in readings:
        state = answer["current" if name == "before" else "candidate"]["sampling"]
        voltage = float(raw)
        delta_v = abs(voltage - state["error_v"])
        if not math.isfinite(voltage) or voltage < 0 or delta_v / step > LIMIT_LSB:
            raise ValueError(f"{name} numerical result outside tolerance, {raw} V")
        if (voltage <= step / 2) != state["settling_ok"]:
            raise ValueError(f"{name} half-LSB classifications differ")
        rows.append(dict(node=name, calculated_v=state["error_v"], measured_v=voltage,
                         abs_error_v=delta_v, abs_error_lsb=delta_v/step,
                         settling_ok=state["settling_ok"]))
    return rows


def verify(out: Path, ngspice: str | None, check_logs: bool) -> dict:
    out.mkdir(exist_ok=True, parents=True)
    records = []
    samples = []
    for tag, windows in CASES.items():
        board = load_project(ROOT / "eval" / ("LoadTap-" + tag))
        for ns, expected in windows.items():
            req = ADCRequest(tap="MON_OUT", load_ref="R45", vin=5, target=2, percent=2,
                             bits=12, reference_v=3.3, sample_pf=12, switch_ohm=1000, acquisition_ns=ns)
            answer = plan_dc(board, req)
            if answer["decision"] != expected:
                raise ValueError(f"Unexpected decision for {tag} at {ns} ns")
            deck = out / f"{tag}-{ns}.cir"
            data = answer["transient_spice"].encode("ascii")
            log = out / (deck.name + ".log")
            if check_logs:
                if deck.read_bytes() != data:
                    raise ValueError(f"Deck changed, rerun ngspice on {deck.name}")
            else:
                deck.write_bytes(data)
            if ngspice:
                # Only freshly generated decks using fixed node names are passed to ngspice.
                proc = subprocess.run([ngspice, "-n", "-b", str(deck.resolve())], check=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
                log.write_bytes(proc.stdout)
            row = dict(board=tag, acquisition_ns=ns, decision=expected,
                       deck_sha256=hashlib.sha256(data).hexdigest())
            if check_logs or ngspice:
                row["readings"] = check_log(log.read_text(encoding="utf-8", errors="replace"), answer)
                samples.extend(row["readings"])
            records.append(row)
    result = dict(decks=len(records), measurements=len(samples), limit_lsb=LIMIT_LSB,
                  max_abs_error_v=max((r["abs_error_v"] for r in samples), default=None),
                  max_abs_error_lsb=max((r["abs_error_lsb"] for r in samples), default=None),
                  records=records)
    if samples:
        (out / "summary.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="Dedicated directory for generated decks and logs")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--ngspice", help="Run this ngspice executable on each fresh deck")
    group.add_argument("--check-logs", action="store_true", help="Check *.cir.log from an earlier ngspice run")
    opts = parser.parse_args()
    result = verify(opts.out, opts.ngspice, opts.check_logs)
    print(json.dumps({k: v for k, v in result.items() if k != "records"}, indent=2))


if __name__ == "__main__":
    main()
