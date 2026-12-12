# -*- coding: utf-8 -*-
"""Run one existing pytest case under Linux resource limits."""

import faulthandler
import resource
import signal
import sys
from pathlib import Path

import pytest


def limit(kind, maximum, *, warn_at=None):
    # Respect a tighter limit inherited from the test runner.
    soft, hard = resource.getrlimit(kind)
    value = min(n for n in (soft, hard, maximum) if n != resource.RLIM_INFINITY)
    soft = value if warn_at is None else min(warn_at, value)
    resource.setrlimit(kind, (soft, value))


class Results:
    def __init__(self):
        super().__init__()
        self.passed = []

    def pytest_runtest_logreport(self, report):
        if report.when == "call" and report.passed:
            self.passed.append(report.nodeid)


if __name__ == "__main__":
    _, case, result = sys.argv
    limit(resource.RLIMIT_CPU, 12, warn_at=10)
    limit(resource.RLIMIT_AS, 512 * 1024**2)
    limit(resource.RLIMIT_FSIZE, 8 * 1024**2)
    limit(resource.RLIMIT_CORE, 0)

    # Dump the stack before the default SIGXCPU action terminates the worker.
    faulthandler.register(signal.SIGXCPU, chain=True)
    # Include time spent collecting the test and shutting down.
    faulthandler.dump_traceback_later(25)

    results = Results()
    status = pytest.main(
        ["--disable-plugin-autoload", "-p", "no:cacheprovider", "-s", "-q", case],
        plugins=[results],
    )
    # A skip or an early exit with status zero mustn't count as a pass.
    if status == pytest.ExitCode.OK and results.passed == [case]:
        Path(result).touch()
    sys.exit(status)
