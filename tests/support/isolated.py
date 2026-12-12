# -*- coding: utf-8 -*-
"""Run one existing pytest case under Linux resource limits."""

import resource
import sys
from pathlib import Path

import pytest


def limit(kind, maximum):
    # Respect a tighter limit inherited from the test runner.
    soft, hard = resource.getrlimit(kind)
    value = min(n for n in (soft, hard, maximum) if n != resource.RLIM_INFINITY)
    resource.setrlimit(kind, (value, value))


class Results:
    def __init__(self):
        super().__init__()
        self.passed = []

    def pytest_runtest_logreport(self, report):
        if report.when == "call" and report.passed:
            self.passed.append(report.nodeid)


if __name__ == "__main__":
    _, case, result = sys.argv
    limit(resource.RLIMIT_CPU, 10)
    limit(resource.RLIMIT_AS, 512 * 1024**2)
    limit(resource.RLIMIT_FSIZE, 8 * 1024**2)
    limit(resource.RLIMIT_CORE, 0)

    results = Results()
    status = pytest.main(
        ["--disable-plugin-autoload", "-p", "no:cacheprovider", "-s", "-q", case],
        plugins=[results],
    )
    # A skip or an early exit with status zero mustn't count as a pass.
    if status == pytest.ExitCode.OK and results.passed == [case]:
        Path(result).touch()
    sys.exit(status)
