"""OS-backed login and per-user background workers for macOS and Linux."""

import argparse
import fcntl
import getpass
import hashlib
import json
import os
import select
import socket
import stat
import subprocess
import sys
import warnings
from pathlib import Path
from typing import Any

import httpx
from keyring.errors import KeyringError

from .signin import PRODUCTION, SITES, authorize, saved_bundle

ROLES = {"glitnir": "GIMLE_WORKER_KEY", "odin": "GIMLE_ODIN_KEY"}


def vault() -> Any:
    """Only use the platform credential store, never a plaintext fallback."""
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
    else:
        from keyring.backends.SecretService import Keyring
    _ = Keyring.priority  # Check OS support before opening a desktop session.
    return Keyring()


def prompt(label: str) -> str:
    """Refuse an echoed credential prompt."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(label).strip()
        except (getpass.GetPassWarning, EOFError):
            raise ValueError("Open an interactive terminal to enter the key.") from None


def save_device(origin: str, keys: dict[str, str]) -> None:
    """Save all roles in one entry, replacing any manual login."""
    service = "Gimle " + origin.rstrip("/")
    store = vault()
    store.set_password(service, "device", json.dumps(keys))
    if store.get_password(service, "api"):
        store.delete_password(service, "api")


def credential(
    origin: str,
    action: str = "read",
    *,
    role: str = "api",
    channel: socket.socket | None = None,
) -> str | None:
    """Keep the approved roles together, isolated by API origin."""
    from .cli import whoami

    origin = origin.rstrip("/")
    service = "Gimle " + origin
    if action in ("login", "manual") and os.getenv("GIMLE_API_KEY"):
        raise ValueError(
            "Run unset GIMLE_API_KEY before login. Environment keys take precedence."
        )
    try:
        store = vault()
        if action == "logout":
            for name in ("api", "device"):
                if store.get_password(service, name):
                    store.delete_password(service, name)
            return None
        if action == "read":
            saved = store.get_password(service, "device")
            if saved:
                return saved_bundle(saved).get(role)
            return store.get_password(service, "api") if role == "api" else None
        if action == "login" and origin in SITES:
            keys = authorize(origin, channel)
            save_device(origin, keys)
            return keys["api"]
        key = prompt(f"API key for {origin}: ")
        if not key:
            raise ValueError("Enter an API key from Setup.")
        with httpx.Client(base_url=origin, timeout=10) as client:
            whoami(client, key)
        store.set_password(service, "api", key)
        if store.get_password(service, "device"):
            store.delete_password(service, "device")
        return key
    except (ImportError, KeyringError, RuntimeError, OSError) as error:
        raise ValueError(
            f"Credential store unavailable ({type(error).__name__}). Use GIMLE_API_KEY for headless access."
        ) from None


def editor_login(origin: str) -> int:
    """Send only the client credential over VS Code's inherited local socket."""
    if origin.rstrip("/") != PRODUCTION:
        raise ValueError("VS Code requires the production Gimle server.")
    with socket.socket(fileno=3) as channel:
        if channel.family != socket.AF_UNIX or channel.type != socket.SOCK_STREAM:
            raise ValueError("Expected a local VS Code channel.")
        key = credential(origin)
        if key:
            from .cli import whoami

            with httpx.Client(base_url=origin, timeout=10) as client:
                try:
                    whoami(client, key)
                except httpx.HTTPStatusError as error:
                    if error.response.status_code != 401:
                        raise
                    key = None
        if not key:
            key = credential(origin, "login", channel=channel)
        if not key:
            raise ValueError("Sign-in failed.")
        channel.sendall((key + "\n").encode())
    return 0


def add_commands(commands: argparse._SubParsersAction) -> None:
    """Expose management without changing foreground worker commands."""
    login = commands.add_parser("login", help="Sign in with Gimle in your browser")
    mode = login.add_mutually_exclusive_group()
    mode.add_argument(
        "--api-key", action="store_true", help="Paste a client key instead"
    )
    mode.add_argument("--vscode", action="store_true", help=argparse.SUPPRESS)
    commands.add_parser("logout", help="Remove this API address's saved key")
    commands.add_parser(
        "status", help="List local background workers for this API address"
    )
    commands.add_parser("stop", help="Stop after the current assignment").add_argument(
        "role", choices=ROLES
    )
    start = commands.add_parser(
        "start", help="Start Glitnir or the Codex runner in the background"
    )
    start.add_argument("role", choices=ROLES)
    start.add_argument("--project", action="append", default=[], metavar="NAME=ROOT")
    for flag in ("research", "auto-plan", "claude-research", "claude-proofs"):
        start.add_argument(
            "--" + flag,
            action="store_true",
            help="Odin only. See gimle-odin --help for sharing details.",
        )


def child_command(ready: int, lock: int, role: str, flags: list[str]) -> list[str]:
    """Start the installed module without importing from the working directory."""
    return [
        sys.executable,
        "-I",
        "-m",
        "gimle_client.services",
        str(ready),
        str(lock),
        role,
        *flags,
    ]


def saved_worker(origin: str, role: str) -> str | None:
    """Let manual workers run even when the OS store is unavailable."""
    if origin.rstrip("/") not in SITES or role not in ROLES:
        return None
    try:
        return credential(origin, role=role)
    except ValueError:
        print(
            f"Cannot read the saved {role} login. Use a manual key or {ROLES[role]}.",
            file=sys.stderr,
        )
        return None


def launch(lock: int, args: argparse.Namespace, origin: str) -> int:
    """Transfer the selected key over stdin and wait for local initialization."""
    flags = [
        "--" + name.replace("_", "-")
        for name in ("research", "auto_plan", "claude_research", "claude_proofs")
        if getattr(args, name)
    ]
    if flags and args.role != "odin":
        raise ValueError("Agent options require start odin.")
    flags.extend("--project=" + entry for entry in args.project)
    key = os.getenv(ROLES[args.role])
    if not key and origin.rstrip("/") in SITES:
        key = saved_worker(origin, args.role)
        if not key:
            print(
                f"To enable {args.role} in the browser run gimle login, or use a manual key."
            )
    key = key or prompt(f"{args.role} key for {origin}: ")
    if not key or len(key) > 512 or not key.isascii() or not key.isprintable():
        raise ValueError("Enter a valid key from Setup.")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIMLE_")}
    env["GIMLE_API_URL"] = origin
    if os.pread(lock, 1, 0) == b"S":
        raise ValueError("Startup cancelled.")
    reader, writer = os.pipe()
    try:
        try:
            child = subprocess.Popen(
                child_command(writer, lock, args.role, flags),
                pass_fds=(writer, lock),
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
                env=env,
            )
        finally:
            os.close(writer)
        assert child.stdin
        with child.stdin:
            child.stdin.write(key.encode() + b"\n")
        if not select.select([reader], [], [], 20)[0] or os.read(reader, 1) != b"1":
            if child.poll() is None:
                child.kill()
                child.wait()
            raise ValueError(
                "Startup failed. Check gimle doctor and try the foreground command with --prompt-key."
            )
    finally:
        os.close(reader)
    print(f"{args.role}: started locally. Check Setup to confirm the connection.")
    return 0


def manage(args: argparse.Namespace, origin: str) -> int:
    """Use a lifetime lock and a drain marker instead of signalling stored PIDs."""
    if args.command in ("login", "logout"):
        if args.command == "login" and args.vscode:
            return editor_login(origin)
        credential(
            origin,
            "manual" if args.command == "login" and args.api_key else args.command,
        )
        print(
            "Signed in. Run gimle whoami to check the account."
            if args.command == "login"
            else "Saved credentials removed. Environment keys and running workers are unchanged."
        )
        return 0
    root = Path.home() / ".gimle-workers"
    root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ValueError("Use a private ~/.gimle-workers directory (mode 700).")
    scope = hashlib.sha256(origin.rstrip("/").encode()).hexdigest()
    for role in ROLES if args.command == "status" else [args.role]:
        path = root / f"{scope}-{role}"
        with open(path, "a+b", opener=_private_file) as stream:
            fd = stream.fileno()
            with open(root / "control", "a+b", opener=_private_file) as control:
                fcntl.flock(control, fcntl.LOCK_EX)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    if args.command == "start":
                        raise ValueError(f"{role}: already running or starting.")
                    if args.command == "stop" and not os.pread(fd, 1, 0):
                        os.write(fd, b"S")
                    state = "stopping" if os.pread(fd, 1, 0) == b"S" else "running"
                else:
                    if args.command == "start":
                        os.ftruncate(fd, 0)
                        state = "start"
                    else:
                        state = "stopped"
                        if os.pread(fd, 1, 0) == b"K" and args.command == "status":
                            state += f" (last run failed, key rejected. For login services, run gimle disable {role}, create a key in Setup, then run gimle enable {role}.)"
                        elif os.pread(fd, 1, 0) == b"F" and args.command == "status":
                            state += " (last run failed, check credentials and run in the foreground for details)"
                        fcntl.flock(fd, fcntl.LOCK_UN)
            if state == "start":
                return launch(fd, args, origin)
            print(f"{role}: {state}")
    return 0


def _private_file(name: str, flags: int) -> int:
    """Never follow links in the local control directory."""
    return os.open(name, flags | os.O_NOFOLLOW, 0o600)


def run() -> int:
    """Hold the inherited lock until the worker finishes its last assignment."""
    from . import odin_runner, worker

    ready, lock = map(int, sys.argv[1:3])
    role = sys.argv[3]
    for fd in (ready, lock):
        os.set_inheritable(fd, False)
    key = sys.stdin.readline().strip()
    sys.stdin.close()

    def notify() -> None:
        os.write(ready, b"1")
        os.close(ready)

    def stopping() -> bool:
        return bool(os.pread(lock, 1, 0))

    command = ["gimle-odin", "--codex"] if role == "odin" else ["gimle-worker", "run"]
    sys.argv = command + sys.argv[4:]
    main = odin_runner.main if role == "odin" else worker.client_main
    result = 1
    try:
        result = main(background_key=key, ready=notify, stopping=stopping)
        return result
    finally:
        if result:
            os.write(lock, b"K" if result == os.EX_NOPERM else b"F")


if __name__ == "__main__":
    raise SystemExit(run())
