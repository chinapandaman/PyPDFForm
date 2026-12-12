# -*- coding: utf-8 -*-

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux resource limits")
@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            "tests/behavior/test_basic.py::test_unsupported_feature_error_on_open_names_field[checkbox]",
            id="invalid-flags",
        ),
        pytest.param(
            "tests/behavior/field_tree/test_parent_cycles.py::test_pages_with_parent_not_a_dictionary[missing]",
            id="missing-parent",
        ),
        pytest.param(
            "tests/scenario/test_issues.py::test_ppf_2153_malformed_appearance_dictionaries[default]",
            id="invalid-appearances",
        ),
        pytest.param(
            "tests/behavior/test_basic.py::test_unsupported_feature_error_on_remove_names_field",
            id="self-reference",
        ),
        pytest.param(
            "tests/behavior/field_tree/test_parent_cycles.py::test_full_widget_name_with_parent_cycle[named-b.a.test-test]",
            id="named-parent-cycle",
        ),
        pytest.param(
            "tests/behavior/field_tree/test_parent_cycles.py::test_pages_in_parent_cycle[True-three-names2]",
            id="three-field-cycle",
        ),
    ],
)
def test_isolated(case, tmp_path):
    passed = tmp_path / "passed"
    # The original case already runs under coverage. On Python 3.12, tracing
    # pypdf's glyph table import alone can exhaust the worker's CPU limit.
    env = {**os.environ, "PYTEST_ADDOPTS": "", "PYTEST_PLUGINS": ""}
    env.pop("COVERAGE_PROCESS_CONFIG", None)
    env.pop("COVERAGE_PROCESS_START", None)
    # Keep worker output in a size-limited file, including on a timeout.
    with (tmp_path / "worker.log").open("w+b") as log:
        try:
            subprocess.run(
                [sys.executable, "-m", "tests.support.isolated", case, str(passed)],
                cwd=Path(__file__).resolve().parents[2],
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=30,
                check=True,
            )
            assert passed.exists(), f"Worker did not pass {case}"
        finally:
            if not passed.exists():
                log.seek(0)
                sys.stderr.write(log.read(8192).decode(errors="replace"))
