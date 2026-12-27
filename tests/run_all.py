"""Run every suite and write test-report.json / test-report.md with numbers.

  python3 -m tests.run_all
Exit code is non-zero if anything fails.
"""
from __future__ import annotations

import io
import shutil
import subprocess
import json
import pathlib
import sys
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests import test_failure, test_integration, test_load, test_unit  # noqa: E402

SUITES = [("unit", test_unit), ("integration", test_integration),
          ("failure", test_failure), ("load", test_load)]


def main() -> int:
    report = {"suites": {}, "total": 0, "passed": 0, "failed": 0, "errors": 0}
    for name, module in SUITES:
        suite = unittest.defaultTestLoader.loadTestsFromModule(module)
        stream = io.StringIO()
        started = time.monotonic()
        result = unittest.TextTestRunner(stream=stream, verbosity=1).run(suite)
        entry = {
            "tests": result.testsRun,
            "passed": result.testsRun - len(result.failures) - len(result.errors),
            "failures": [str(f[0]) for f in result.failures],
            "errors": [str(e[0]) for e in result.errors],
            "seconds": round(time.monotonic() - started, 2),
        }
        report["suites"][name] = entry
        report["total"] += entry["tests"]
        report["passed"] += entry["passed"]
        report["failed"] += len(result.failures)
        report["errors"] += len(result.errors)
        print(f"{name}: {entry['passed']}/{entry['tests']} passed in {entry['seconds']}s")
        if result.failures or result.errors:
            print(stream.getvalue())
    report["load"] = test_load.RESULTS
    if shutil.which("node"):
        proc = subprocess.run(["node", "tests/run_code_nodes.js"], cwd=ROOT,
                              capture_output=True, text=True)
        report["code_node_js"] = proc.stdout.strip().splitlines()[-1]
        print("code-node JS:", report["code_node_js"])
        if proc.returncode != 0:
            report["failed"] += 1
    else:
        report["code_node_js"] = "skipped (Node.js not found)"
    report["environment"] = "local mocks only; n8n/docker not available on this machine"
    (ROOT / "test-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    lines = ["# Test report (executed locally, mock Sheets/Telegram)", "",
             f"**{report['passed']}/{report['total']} tests passed** "
             f"({report['failed']} failures, {report['errors']} errors).", "",
             "| Suite | Passed | Total | Seconds |", "|---|---|---|---|"]
    for name, e in report["suites"].items():
        lines.append(f"| {name} | {e['passed']} | {e['tests']} | {e['seconds']} |")
    if report["load"]:
        ld = report["load"]
        lines += ["", "## Light load (local mocks, not a production capacity claim)", "",
                  f"- {ld['requests']} unique leads, {ld['workers']} concurrent clients",
                  f"- accepted {ld['accepted']}, errors {ld['errors']}",
                  f"- {ld['requests_per_s']} req/s, p50 {ld['p50_ms']} ms, "
                  f"p95 {ld['p95_ms']} ms, p99 {ld['p99_ms']} ms"]
    lines += ["", f"n8n Code-node JavaScript executed directly: {report['code_node_js']}.",
              "", "Environment: " + report["environment"] + ".",
              "Live Google Sheets / Telegram / n8n import were NOT tested "
              "(no accounts, no n8n/docker on this machine)."]
    (ROOT / "test-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"TOTAL {report['passed']}/{report['total']}")
    return 0 if report["failed"] == 0 and report["errors"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
