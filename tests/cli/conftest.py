import pytest

from PyPDFForm._cli import signing
from tests.support.builders import build_look_alike_form, make_digital_id, make_signer
from tests.support.cli import PASSWORD


@pytest.fixture
def template(tmp_path, sample_template_with_signature):
    path = tmp_path / "input.pdf"
    path.write_bytes(sample_template_with_signature)
    return path


@pytest.fixture
def identity(tmp_path):
    # Jane Roe's digital ID, protected by PASSWORD
    path = tmp_path / "signer.p12"
    path.write_bytes(
        make_digital_id(*make_signer("Jane Roe"), password=PASSWORD.encode())
    )
    return path


@pytest.fixture
def unprotected(tmp_path):
    # John Doe's digital ID, without a password
    path = tmp_path / "unprotected.p12"
    path.write_bytes(make_digital_id(*make_signer("John Doe")))
    return path


@pytest.fixture
def no_prompt(monkeypatch):
    # fails a test that asks for a password
    def ask(prompt):
        pytest.fail(f"asked {prompt!r}")

    monkeypatch.setattr(signing, "getpass", ask)
    monkeypatch.setattr(signing, "has_terminal", lambda: True)


@pytest.fixture
def terminal(monkeypatch):
    # a terminal on which each password asked for is the next of "answers",
    # or raises it if it is an exception; returns the prompts asked
    prompts = []
    answers = []

    def ask(prompt):
        prompts.append(prompt)
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(signing, "getpass", ask)
    monkeypatch.setattr(signing, "has_terminal", lambda: True)
    return prompts, answers


@pytest.fixture
def look_alike_template(tmp_path):
    # build_look_alike_form's PDF, with the signature fields "Review\nSignature"
    # and "Review\\nSignature"
    path = tmp_path / "look_alike.pdf"
    path.write_bytes(build_look_alike_form())
    return path
