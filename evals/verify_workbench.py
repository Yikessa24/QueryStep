"""Run the offline SQL regression checks in a new directory, with no model calls."""

import argparse
from pathlib import Path
import subprocess
import sys


def steps(folder, concurrency):
    audit, inputs, properties, parity = (folder/name for name in (
        "audit.json", "inputs.json", "properties.json", "parity.json"))
    yield ("workbench", "--suite", "v3", "--split", "all", "--validate-labels",
           "--concurrency", str(concurrency), "--output", audit)
    yield ("nonstandard", "--output", inputs)
    yield ("property_audit", "--output", properties)
    yield ("online_parity", "--audit", audit, "--concurrency", str(concurrency), "--output", parity)
    yield ("workbench_report", "--audit", audit, "--inputs", inputs, "--properties", properties,
           "--parity", parity, "--require-regression-pass", "--output", folder/"summary.json")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, required=True, help="New local directory, never overwrites an earlier run.")
    cli.add_argument("--concurrency", type=int, choices=(1, 2, 3), default=2,
                     help="Number of workers for the label and online audits.")
    opts = cli.parse_args()
    if opts.output.exists():
        cli.error("Choose a new output directory. Earlier runs are preserved.")
    opts.output.mkdir(parents=True, mode=0o700)
    for module, *args in steps(opts.output, opts.concurrency):
        print(f"Running evals.{module}", flush=True)
        result = subprocess.run([sys.executable, "-m", f"evals.{module}", *args], check=False)
        if result.returncode:
            raise SystemExit(f"{module} failed. Partial results retained in {opts.output}.")
    print("Passed", opts.output/"summary.json")


if __name__ == "__main__":
    main()
