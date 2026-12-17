"""Slow tests that run real simulated machines in Docker: python -m pytest -m slow"""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

import detbox

pytestmark = pytest.mark.slow
ROOT = Path(__file__).resolve().parents[1]


def run(compose, *options, **env):
    before = set((ROOT / "runs").glob("*"))
    os.environ.update(env)
    try:
        code = detbox.main(["run", str(ROOT / compose), *options])
    finally:
        for name in env:
            del os.environ[name]
    out, = set((ROOT / "runs").glob("*")) - before
    return code, out, (out / "report.md").read_text(encoding="utf-8")


def test_finds_and_repeats_the_planted_bug():
    code, out, report = run("examples/register/docker-compose.yaml", "--seconds", "240")
    assert code == 1
    assert re.search(r"\| 1 \| Reads never go back in time \| \d+ \| yes \|", report)
    assert "machine-errors" not in report
    assert detbox.main(["replay", str(out), "1"]) == 0


def test_corrected_version_has_no_failures():
    code, _, report = run("examples/register/docker-compose.yaml", "--seconds", "120",
                          "--faults", "network,pause,kill,clock", REPAIR="1")
    assert code == 0 and "No failures found" in report and "machine-errors" not in report


def test_command_rules_and_crashes():
    code, out, report = run("tests/rules/docker-compose.yaml", "--seconds", "90")
    assert code == 1 and "machine-errors" not in report
    found = {bug["name"] for bug in json.loads((out / "report.json").read_text())["bugs"]}
    assert found == {"fragile should not crash", "parallel_driver_bad.sh should succeed"}
    assert "fragile should not crash | " in report and "exit code 3" in report and "exit code 4" in report
    check = subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "python3", "-v", f"{out}:/out",
                            "-v", f"{ROOT / 'tests'}:/tests:ro", detbox.RUNNER, "-u", "/tests/check_rules.py"],
                           capture_output=True, text=True)
    assert check.returncode == 0, check.stderr
