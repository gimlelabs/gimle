"""CLI configuration and identity output."""

import sys

import httpx

from gimle_client import cli


def test_cli(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["gimle", "whoami"])
    monkeypatch.delenv("GIMLE_API_KEY", raising=False)
    assert cli.main() == 2
    monkeypatch.setenv("GIMLE_API_KEY", "test")
    monkeypatch.setenv("GIMLE_API_URL", "https://[")
    assert cli.main() == 2
    monkeypatch.setenv("GIMLE_API_URL", "https://test.local")
    client_class = httpx.Client

    def response(request):
        assert request.headers["authorization"] == "Bearer test"
        return httpx.Response(200, json={"id": "account", "login": "captain"})

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: client_class(
            transport=httpx.MockTransport(response), **kwargs
        ),
    )
    assert cli.main() == 0
    assert "captain" in capsys.readouterr().out


def test_no_admin_commands(monkeypatch, capsys):
    """The worker exposes only local verification."""
    import pytest

    from gimle_client import worker

    monkeypatch.setattr(sys, "argv", ["gimle-worker", "--help"])
    with pytest.raises(SystemExit) as result:
        worker.client_main()
    assert result.value.code == 0
    help_text = capsys.readouterr().out
    assert "run" in help_text
    assert "enroll" not in help_text and "revoke-all" not in help_text


def test_doctor_is_offline(monkeypatch, capsys):
    """Check configuration without sending or echoing credentials."""
    monkeypatch.setenv("GIMLE_API_KEY", "never-print-this")
    monkeypatch.setenv("GIMLE_API_URL", "https://api.gimlelabs.com")
    monkeypatch.setattr(sys, "argv", ["gimle", "doctor"])
    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: sys.exit("unexpected network")
    )
    assert cli.main() == 0
    out = capsys.readouterr().out
    assert "api.gimlelabs.com" in out and "never-print-this" not in out
    assert "Glitnir" in out and "Codex" in out and "Claude Code" in out


def test_doctor_rejects_bad_origin(monkeypatch, capsys):
    """Report invalid configuration without disclosing embedded secrets."""
    monkeypatch.setenv("GIMLE_API_URL", "https://user:secret@example.com")
    monkeypatch.setattr(sys, "argv", ["gimle", "doctor"])
    assert cli.main() == 2
    captured = capsys.readouterr()
    assert "secret" not in captured.err + captured.out


def test_explicit_origin(monkeypatch, capsys) -> None:
    """A missing endpoint must never forward credentials to a local process."""
    monkeypatch.delenv("GIMLE_API_URL", raising=False)
    monkeypatch.setenv("GIMLE_API_KEY", "example")
    monkeypatch.setattr(
        httpx, "Client", lambda **kwargs: sys.exit("unexpected network")
    )
    monkeypatch.setattr(sys, "argv", ["gimle", "whoami"])
    assert cli.main() == 2
    assert "GIMLE_API_URL" in capsys.readouterr().err
    assert cli.doctor() == 0
    assert "unset" in capsys.readouterr().out
    monkeypatch.setenv("GIMLE_API_URL", "http://localhost:8000")
    assert cli.api_origin() == "http://localhost:8000"
