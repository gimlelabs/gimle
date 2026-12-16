"""Local account and worker lifecycle tests, without real credentials."""

import sys
import time

import httpx
import pytest

from gimle_client import cli, services


def invoke(monkeypatch, *args):
    """Call the installed command parser."""
    monkeypatch.setattr(sys, "argv", ["gimle", *args])
    return cli.main()


def test_login(monkeypatch, capsys):
    """Only save valid credentials and isolate them by origin."""
    entries = {}

    class Vault:
        get_password = staticmethod(lambda site, name: entries.get((site, name)))
        set_password = staticmethod(
            lambda site, name, key: entries.update({(site, name): key})
        )
        delete_password = staticmethod(lambda site, name: entries.pop((site, name)))

    monkeypatch.setattr(services, "vault", lambda: Vault)
    monkeypatch.delenv("GIMLE_API_KEY", raising=False)
    monkeypatch.setenv("GIMLE_API_URL", "https://api.example.org")
    monkeypatch.setattr(services, "prompt", lambda label: "private-test-key")
    monkeypatch.setattr(
        cli,
        "whoami",
        lambda client, key: httpx.Response(
            401, request=httpx.Request("GET", "https://api.example.org")
        ).raise_for_status(),
    )
    assert invoke(monkeypatch, "login") == 1 and not entries
    monkeypatch.setattr(
        cli, "whoami", lambda client, key: {"id": "1", "login": "captain"}
    )
    assert invoke(monkeypatch, "login") == 0
    assert invoke(monkeypatch, "whoami") == 0
    monkeypatch.setenv("GIMLE_API_URL", "https://other.example.org")
    assert invoke(monkeypatch, "whoami") == 2
    monkeypatch.setenv("GIMLE_API_URL", "https://api.example.org/")
    assert invoke(monkeypatch, "logout") == 0 and not entries
    captured = capsys.readouterr()
    assert "private-test-key" not in captured.err + captured.out


def test_background(monkeypatch, tmp_path, capsys):
    """A detached process owns its lock, drains on stop and never persists a key."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIMLE_API_URL", "http://localhost:8000")
    monkeypatch.setenv("GIMLE_WORKER_KEY", "fake-worker-key")
    monkeypatch.setenv("GIMLE_API_KEY", "other-secret")
    child = tmp_path / "stub.py"
    child.write_text("""import os,sys,time
assert 'GIMLE_API_KEY' not in os.environ
assert 'GIMLE_WORKER_KEY' not in os.environ
assert sys.stdin.readline().strip()=='fake-worker-key'
os.write(int(sys.argv[1]), b'1')
while os.pread(int(sys.argv[2]),1,0)!=b'S':
    time.sleep(.02)
""")
    monkeypatch.setattr(
        services,
        "child_command",
        lambda ready, lock, *args: [sys.executable, str(child), str(ready), str(lock)],
    )
    assert invoke(monkeypatch, "start", "glitnir") == 0
    try:
        assert invoke(monkeypatch, "start", "glitnir") == 1
        assert invoke(monkeypatch, "status") == 0
        assert "glitnir: running" in capsys.readouterr().out
        monkeypatch.setenv("GIMLE_API_URL", "https://other.example.org")
        assert invoke(monkeypatch, "status") == 0
        assert "glitnir: stopped" in capsys.readouterr().out
    finally:
        monkeypatch.setenv("GIMLE_API_URL", "http://localhost:8000")
        assert invoke(monkeypatch, "stop", "glitnir") == 0
    for _ in range(100):
        invoke(monkeypatch, "status")
        if "glitnir: stopped" in capsys.readouterr().out:
            break
        time.sleep(0.03)
    else:
        raise AssertionError("worker still running")
    assert all(
        b"fake-worker-key" not in p.read_bytes()
        for p in tmp_path.rglob("*")
        if p.is_file() and p != child
    )


def test_failed_start(monkeypatch, tmp_path):
    """Bad project paths must fail before reporting readiness."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIMLE_API_URL", "http://localhost:8000")
    monkeypatch.setenv("GIMLE_WORKER_KEY", "fake")
    assert invoke(monkeypatch, "start", "glitnir", "--project", "invalid") == 1
    assert invoke(monkeypatch, "stop", "glitnir") == 0


@pytest.mark.parametrize("response", [200, 401])
def test_real_odin_process(tmp_path, monkeypatch, capsys, response):
    """Run the actual detached entry point against a loopback queue with no jobs."""
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Event, Thread

    claimed = Event()

    class Queue(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            if self.headers.get("Authorization") == "Bearer local-runner":
                claimed.set()
            self.send_response(response)
            self.end_headers()
            self.wfile.write(b"null")

    codex = tmp_path / "codex"
    codex.write_text("#!/bin/sh\nexit 1\n")
    codex.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIMLE_ODIN_KEY", "local-runner")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with HTTPServer(("127.0.0.1", 0), Queue) as server:
        monkeypatch.setenv("GIMLE_API_URL", f"http://127.0.0.1:{server.server_port}")
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            assert invoke(monkeypatch, "start", "odin", "--research") == 0
            assert claimed.wait(5)
            if response == 200:
                invoke(monkeypatch, "status")
                assert "odin: running" in capsys.readouterr().out
            else:
                for _ in range(100):
                    invoke(monkeypatch, "status")
                    if "last run failed" in capsys.readouterr().out:
                        break
                    time.sleep(0.03)
                else:
                    pytest.fail("lost failed authentication")
        finally:
            invoke(monkeypatch, "stop", "odin")
            server.shutdown()
            thread.join()
    for _ in range(100):
        invoke(monkeypatch, "status")
        if "odin: stopped" in capsys.readouterr().out:
            return
        time.sleep(0.05)
    raise AssertionError("runner still running")


def test_environment_login(monkeypatch, capsys):
    """Refuse ambiguous login and handle desktops without a credential store."""
    monkeypatch.setenv("GIMLE_API_URL", "https://api.example.org")
    monkeypatch.setenv("GIMLE_API_KEY", "existing")
    monkeypatch.setattr(services, "prompt", lambda label: sys.exit("unexpected prompt"))
    assert invoke(monkeypatch, "login") == 1
    assert "unset GIMLE_API_KEY" in capsys.readouterr().err
    monkeypatch.delenv("GIMLE_API_KEY")

    def unavailable():
        raise RuntimeError("no bus")

    monkeypatch.setattr(services, "vault", unavailable)
    assert invoke(monkeypatch, "whoami") == 2
    assert "GIMLE_API_KEY" in capsys.readouterr().err


def test_cancel_start(monkeypatch, tmp_path):
    """A stop request while prompting must prevent launch."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIMLE_API_URL", "http://localhost:8000")
    monkeypatch.delenv("GIMLE_ODIN_KEY", raising=False)

    def cancel(label):
        assert invoke(monkeypatch, "stop", "odin") == 0
        return "example"

    monkeypatch.setattr(services, "prompt", cancel)
    monkeypatch.setattr(
        services, "child_command", lambda *args: sys.exit("unexpected launch")
    )
    assert invoke(monkeypatch, "start", "odin") == 1


def test_device_login(monkeypatch, capsys):
    """An approved role can start without another key prompt."""
    entries = {}

    class Vault:
        get_password = staticmethod(lambda site, name: entries.get((site, name)))
        set_password = staticmethod(
            lambda site, name, key: entries.update({(site, name): key})
        )
        delete_password = staticmethod(lambda site, name: entries.pop((site, name)))

    origin = "https://api.gimlelabs.com"
    monkeypatch.setenv("GIMLE_API_URL", origin)
    monkeypatch.delenv("GIMLE_API_KEY", raising=False)
    monkeypatch.setattr(services, "vault", lambda: Vault)
    keys = {"api": "gimle_" + "x" * 43, "odin": "gimle_odin_" + "y" * 43}
    monkeypatch.setattr(services, "authorize", lambda *args: keys)
    assert invoke(monkeypatch, "login") == 0
    assert services.credential(origin) == keys["api"]
    assert services.credential(origin, role="odin") == keys["odin"]
    assert services.credential(origin, role="glitnir") is None
    assert invoke(monkeypatch, "logout") == 0 and not entries
    assert "gimle_" not in capsys.readouterr().out


def test_browser_exchange(monkeypatch, capsys):
    """The browser sees only a fixed URL, the terminal sees only the code."""
    from gimle_client import signin

    secret = "S" * 43
    keys = {"api": "gimle_" + "x" * 43, "glitnir": "gimle_worker_" + "w" * 43}
    requests = []

    def api(request):
        requests.append(request)
        assert request.method == "POST"
        if request.url.path == "/v1/device":
            return httpx.Response(
                200, json={"secret": secret, "code": "AAAA-BBBB-1234"}
            )
        assert request.headers["authorization"] == "Bearer " + secret
        return (
            httpx.Response(202)
            if len(requests) == 2
            else httpx.Response(200, json=keys)
        )

    browser = []
    client = httpx.Client
    monkeypatch.setattr(signin.webbrowser, "open", browser.append)
    monkeypatch.setattr(
        signin.httpx,
        "Client",
        lambda **kwargs: client(transport=httpx.MockTransport(api), **kwargs),
    )
    monkeypatch.setattr(signin.time, "sleep", lambda _: None)
    assert signin.authorize(signin.PRODUCTION) == keys
    assert browser == ["https://app.gimlelabs.com/signin?section=connect"]
    out = capsys.readouterr().out
    assert "AAAA-BBBB-1234" in out and "gimle_" not in out and secret not in out


def test_saved_worker_fallback(monkeypatch):
    """Missing desktop services must not prevent a manual start."""

    def unavailable():
        raise RuntimeError("no bus")

    monkeypatch.setattr(services, "vault", unavailable)
    assert services.saved_worker("https://api.gimlelabs.com", "odin") is None


def test_manual_save_failure(monkeypatch):
    """Do not lose an approved desktop when saving a manual key fails."""

    class Vault:
        def get_password(self, service, name):
            return "saved"

        def set_password(self, service, name, key):
            raise RuntimeError("locked")

        def delete_password(self, service, name):
            pytest.fail("removed working credential")

    monkeypatch.setattr(services, "vault", Vault)
    monkeypatch.delenv("GIMLE_API_KEY", raising=False)
    monkeypatch.setattr(services, "prompt", lambda _: "test")
    monkeypatch.setattr(cli, "whoami", lambda *_: {"id": "1", "login": "reader"})
    with pytest.raises(ValueError, match="store unavailable"):
        services.credential("https://api.gimlelabs.com", "manual")


def test_editor_reuses_only_client(monkeypatch, capsys):
    """Reuse a client login over the local channel without exporting worker keys."""
    import socket

    origin = "https://api.gimlelabs.com"
    key = "gimle_" + "a" * 43

    def read(site, action="read", *, role="api"):
        assert (site, action, role) == (origin, "read", "api")
        return key

    monkeypatch.setattr(services, "credential", read)
    monkeypatch.setattr(
        cli,
        "whoami",
        lambda client, value: (
            {"login": "reader", "id": "1"} if value == key else pytest.fail()
        ),
    )
    reader, writer = socket.socketpair()
    with reader, writer:
        monkeypatch.setattr(socket, "socket", lambda fileno: writer)
        assert services.editor_login(origin) == 0
        assert reader.recv(512) == (key + "\n").encode()
    assert "gimle_" not in capsys.readouterr().out


def test_background_saved_role(monkeypatch, tmp_path):
    """Pass only the selected grant to a detached worker."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIMLE_API_URL", "https://api.gimlelabs.com")
    monkeypatch.delenv("GIMLE_ODIN_KEY", raising=False)
    monkeypatch.setenv("GIMLE_WORKER_KEY", "different-role")
    monkeypatch.setattr(
        services, "credential", lambda site, role: {"odin": "saved-odin"}[role]
    )
    child = tmp_path / "probe.py"
    child.write_text("""import os,sys
assert 'GIMLE_WORKER_KEY' not in os.environ
assert sys.stdin.readline().strip()=='saved-odin'
os.write(int(sys.argv[1]), b'1')
""")
    monkeypatch.setattr(
        services,
        "child_command",
        lambda ready, *args: [sys.executable, str(child), str(ready)],
    )
    assert invoke(monkeypatch, "start", "odin") == 0
