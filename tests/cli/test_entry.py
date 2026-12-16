# -*- coding: utf-8 -*-

import logging
import sys
from types import SimpleNamespace

import pytest

from PyPDFForm.cli.entry import main
from tests.support.builders import damaged_lazy_object, shifted_startxref


@pytest.mark.cli_test
def test_entrypoint_missing_cli_dependency(monkeypatch, capsys):
    def missing_cli_dependency(module_name):
        assert module_name == "PyPDFForm.cli.root"
        message = "No module named 'typer'"
        raise ModuleNotFoundError(
            message,
            name="typer",
        )

    monkeypatch.setattr(
        "PyPDFForm.cli.entry.importlib.import_module",
        missing_cli_dependency,
    )

    with pytest.raises(SystemExit) as exc_info:
        main()

    captured = capsys.readouterr()

    assert exc_info.value.code == 1
    assert "PyPDFForm CLI dependencies are not installed" in captured.err
    assert 'pipx install "PyPDFForm[cli]"' in captured.err
    assert "pip install 'PyPDFForm[cli]'" in captured.err


@pytest.mark.cli_test
def test_entrypoint_reraises_non_cli_dependency(monkeypatch, capsys):
    def missing_non_cli_dependency(module_name):
        assert module_name == "PyPDFForm.cli.root"
        message = "No module named 'missing_dependency'"
        raise ModuleNotFoundError(
            message,
            name="missing_dependency",
        )

    monkeypatch.setattr(
        "PyPDFForm.cli.entry.importlib.import_module",
        missing_non_cli_dependency,
    )

    with pytest.raises(ModuleNotFoundError) as exc_info:
        main()

    captured = capsys.readouterr()

    assert exc_info.value.name == "missing_dependency"
    assert captured.err == ""


@pytest.mark.cli_test
def test_entrypoint_runs_cli_app(monkeypatch):
    state = {"called": False}

    def cli_app():
        state["called"] = True

    def import_cli_module(module_name):
        assert module_name == "PyPDFForm.cli.root"
        return SimpleNamespace(cli_app=cli_app)

    monkeypatch.setattr(
        "PyPDFForm.cli.entry.importlib.import_module",
        import_cli_module,
    )

    main()

    assert state["called"]


@pytest.mark.cli_test
def test_truncated_pdf(tmp_path, monkeypatch, capsys):
    source = tmp_path / "broken.pdf"
    source.write_bytes(b"%PDF-1.7\n")
    monkeypatch.setattr(sys, "argv", ["pypdfform", "inspect", "schema", str(source)])
    # Exercise logging's stderr fallback even when pytest captures root logs.
    logger = logging.getLogger("pypdf")
    monkeypatch.setattr(logger, "propagate", False)
    handlers = logger.handlers.copy()
    with pytest.raises(SystemExit) as caught:
        main()
    assert caught.value.code == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err.startswith("Error: Cannot read PDF:")
    assert len(output.err.splitlines()) == 1
    assert logger.handlers == handlers


@pytest.mark.cli_test
@pytest.mark.parametrize(
    "args",
    [
        ["create", "extract", "input.pdf", "-s", "1", "-e", "1"],
        ["create", "merge", "input.pdf", "input.pdf"],
        ["create", "grid", "input.pdf"],
        ["fill", "input.pdf", "-f", "data.yaml"],
        ["remove", "field", "input.pdf", "--field", "a"],
        ["update", "rename", "input.pdf", "--field", "a", "--new_key", "b"],
    ],
    ids=["extract", "merge", "grid", "fill", "remove", "rename"],
)
def test_command_damaged_metadata(args, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "input.pdf").write_bytes(shifted_startxref(damaged_lazy_object("info")))
    (tmp_path / "data.yaml").write_text("a: x\n", encoding="utf-8")
    destination = tmp_path / "out.pdf"
    monkeypatch.setattr(sys, "argv", ["pypdfform", *args, "-o", str(destination)])
    monkeypatch.setattr(logging.getLogger("pypdf"), "propagate", False)
    with pytest.raises(SystemExit) as caught:
        main()
    assert caught.value.code == 1
    output = capsys.readouterr()
    assert output.err.startswith("Error: Cannot read PDF:")
    assert len(output.err.splitlines()) == 1
    assert not destination.exists()


@pytest.mark.cli_test
def test_successful_inspection_reports_repairs(
    template_stream, tmp_path, monkeypatch, capsys
):
    source = tmp_path / "repair.pdf"
    source.write_bytes(shifted_startxref(template_stream))
    monkeypatch.setattr(sys, "argv", ["pypdfform", "inspect", "schema", str(source)])
    monkeypatch.setattr(logging.getLogger("pypdf"), "propagate", False)
    with pytest.raises(SystemExit) as caught:
        main()
    assert caught.value.code == 0
    output = capsys.readouterr()
    assert "properties" in output.out
    assert "incorrect startxref pointer" in output.err
