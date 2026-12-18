"""Checks PyPI for a newer examshell release and offers to install it."""

import json
import os
import re
import subprocess
import sys
import time
from importlib import metadata

import requests

from .storage import user_data_dir

PACKAGE = "examshell-python"
PYPI_URL = f"https://pypi.org/pypi/{PACKAGE}/json"
PYPI_SIMPLE_URL = "https://pypi.org/simple"
CHECK_INTERVAL = 6 * 60 * 60  # ask PyPI at most every 6 hours
SKIP_ENV = "EXAMSHELL_NO_UPDATE_CHECK"


def parse_version(text: str) -> tuple[int, ...] | None:
    """'0.2.10' -> (0, 2, 10); pre-releases and odd strings -> None."""
    if not re.fullmatch(r"\d+(\.\d+)*", text.strip()):
        return None
    return tuple(int(part) for part in text.strip().split("."))


def is_newer(candidate: str, current: str) -> bool:
    new, old = parse_version(candidate), parse_version(current)
    if new is None or old is None:
        return False
    width = max(len(new), len(old))
    return new + (0,) * (width - len(new)) > old + (0,) * (width - len(old))


def installed_version() -> str | None:
    try:
        return metadata.version(PACKAGE)
    except metadata.PackageNotFoundError:
        return None


def is_editable_install() -> bool:
    """A development checkout (`pip install -e .`, `uv sync`) is never updated."""
    try:
        direct_url = metadata.distribution(PACKAGE).read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        return True
    if not direct_url:
        return False
    try:
        info = json.loads(direct_url)
    except ValueError:
        return False
    return bool(info.get("dir_info", {}).get("editable"))


def upgrade_command(version: str, prefix: str | None = None) -> list[str]:
    """The command that installs `version`, by how examshell was installed.

    The version is pinned: a package mirror that lags behind PyPI then fails
    loudly instead of silently installing (or downgrading to) an older one.
    """
    prefix = (prefix or sys.prefix).replace("\\", "/")
    requirement = f"{PACKAGE}=={version}"
    if "/uv/tools/" in prefix:
        return ["uv", "tool", "install", requirement]
    if "/pipx/venvs/" in prefix:
        return ["pipx", "install", "--force", requirement]
    return [sys.executable, "-m", "pip", "install", requirement]


def fallback_command(command: list[str]) -> list[str] | None:
    """The same pip command against pypi.org itself.

    School or company mirrors often lag behind PyPI for hours, while the
    version check above talks to pypi.org directly.
    """
    if command[:4] != [sys.executable, "-m", "pip", "install"]:
        return None
    return [*command, "--index-url", PYPI_SIMPLE_URL]


def version_after_upgrade() -> str | None:
    """Version now on disk, read by a fresh interpreter (ours is stale)."""
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "import importlib.metadata as m; "
                f"print(m.version({PACKAGE!r}))",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def _state_file():
    return user_data_dir() / "update_check.json"


def _read_state() -> dict:
    try:
        state = json.loads(_state_file().read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(state: dict) -> None:
    try:
        path = _state_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state), encoding="utf-8")
    except OSError:
        pass


def latest_version(timeout: float = 3) -> str | None:
    """Newest release on PyPI, cached for CHECK_INTERVAL; None if unknown."""
    state = _read_state()
    checked = state.get("checked")
    cached = state.get("latest")
    if (
        isinstance(checked, (int, float))
        and isinstance(cached, str)
        and 0 <= time.time() - checked < CHECK_INTERVAL
    ):
        return cached
    try:
        response = requests.get(PYPI_URL, timeout=timeout)
        response.raise_for_status()
        latest = response.json()["info"]["version"]
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return None
    if not isinstance(latest, str):
        return None
    _write_state({**state, "checked": time.time(), "latest": latest})
    return latest


def available_update() -> tuple[str, str] | None:
    """(current, latest) when a newer release can be installed."""
    if os.environ.get(SKIP_ENV):
        return None
    current = installed_version()
    if current is None or is_editable_install():
        return None
    latest = latest_version()
    if latest is None or not is_newer(latest, current):
        return None
    if _read_state().get("skipped") == latest:
        return None
    return current, latest


def skip_version(version: str) -> None:
    _write_state({**_read_state(), "skipped": version})


def run_upgrade(command: list[str]) -> bool:
    try:
        return subprocess.run(command).returncode == 0
    except OSError:
        return False


def restart() -> None:
    """Start the freshly installed version with the same arguments."""
    env = {**os.environ, SKIP_ENV: "1"}
    arguments = [sys.executable, "-m", "examshell", *sys.argv[1:]]
    try:
        os.execve(sys.executable, arguments, env)
    except OSError:
        raise SystemExit(subprocess.run(arguments, env=env).returncode)
