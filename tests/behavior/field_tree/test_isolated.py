# -*- coding: utf-8 -*-

import os
import subprocess
import sys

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
def test_isolated(case, tmp_path, pytestconfig):
    passed = tmp_path / "passed"
    # The original case already runs under coverage. On Python 3.12, tracing
    # pypdf's glyph table import alone can exhaust the worker's CPU limit.
    env = {**os.environ, "PYTEST_ADDOPTS": "", "PYTEST_PLUGINS": ""}
    env.pop("COVERAGE_PROCESS_CONFIG", None)
    env.pop("COVERAGE_PROCESS_START", None)
    # Run by path so pytest imports tests.support after installing its
    # assertion rewriting hook, even with PYTHONSAFEPATH set.
    with (tmp_path / "worker.log").open("w+b") as log:
        try:
            subprocess.run(
                [sys.executable, "-u", "tests/support/isolated.py", case, str(passed)],
                cwd=pytestconfig.rootpath,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=30,
                check=True,
            )
            assert passed.exists(), f"Worker did not pass {case}"
        except BaseException:
            # Include the final error even if shutdown failed after the test passed.
            log.seek(max(0, log.seek(0, os.SEEK_END) - 8192))
            sys.stderr.write(log.read().decode(errors="replace"))
            raise
