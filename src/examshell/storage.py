"""Where examshell keeps task data and session state."""

import json
import os
import re
from importlib import resources
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from .models import Example, Task

SESSION_FILE = ".examshell_session.json"
SESSION_DIR_PREFIX = "exam42"
_RANK_FILE = re.compile(r"^rank(\d+)\.json$")
_tasks_adapter = TypeAdapter(list[Task])


def user_data_dir() -> Path:
    """Writable directory for downloaded task updates.

    The installed package directory is often read-only (system or tool
    installs), so updates are kept per user instead.
    """
    override = os.environ.get("EXAMSHELL_DATA_DIR")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "examshell"


def _bundled_files() -> dict[int, object]:
    files = {}
    for entry in resources.files("examshell.data").iterdir():
        match = _RANK_FILE.match(entry.name)
        if match:
            files[int(match.group(1))] = entry
    return files


def _user_files() -> dict[int, Path]:
    directory = user_data_dir()
    if not directory.is_dir():
        return {}
    files = {}
    for entry in directory.iterdir():
        match = _RANK_FILE.match(entry.name)
        if match and entry.is_file():
            files[int(match.group(1))] = entry
    return files


def _load(entry) -> list[Task]:
    with entry.open("r", encoding="utf-8") as file:
        tasks = _tasks_adapter.validate_python(json.load(file))
    ids = [task.id for task in tasks]
    names = [task.name for task in tasks]
    if len(set(ids)) != len(ids) or len(set(names)) != len(names):
        raise ValueError("duplicate task ids or names")
    return tasks


def get_tasks(rank: int) -> list[Task]:
    """Tasks for a rank: the downloaded update if valid, else bundled data."""
    user_file = _user_files().get(rank)
    if user_file is not None:
        try:
            tasks = _load(user_file)
            if tasks:
                return tasks
        except (OSError, ValueError, ValidationError, RecursionError):
            pass
    bundled = _bundled_files().get(rank)
    if bundled is None:
        raise FileNotFoundError(f"No task data for rank {rank:02d}")
    return _load(bundled)


def get_available_ranks() -> list[int]:
    ranks = set(_bundled_files()) | set(_user_files())
    available = []
    for rank in sorted(ranks):
        try:
            if get_tasks(rank):
                available.append(rank)
        except (OSError, ValueError, ValidationError):
            continue
    return available


def bundled_solution(rank: int, task: Task) -> str | None:
    entry = (
        resources.files("examshell.data")
        .joinpath("solutions")
        .joinpath(f"rank{rank}")
        .joinpath(task.file)
    )
    try:
        return entry.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError):
        return None


def hidden_tests(rank: int, task: Task) -> list[Example]:
    """Extra test cases that are not shown in the subject.

    Cases are matched by task name and dropped if they call a function the
    task does not ask for, so a renamed upstream task never gets bogus tests.
    """
    entry = (
        resources.files("examshell.data")
        .joinpath("tests")
        .joinpath(f"rank{rank}.json")
    )
    try:
        with entry.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict) or not isinstance(data.get(task.name), list):
        return []

    allowed = set(task.required_functions)
    allowed.add(task.signature.split("(", 1)[0].removeprefix("def ").strip())
    shown = {example.input for example in task.examples}
    tests = []
    for raw in data[task.name]:
        try:
            example = Example.model_validate(raw)
        except ValidationError:
            continue
        if example.function_name in allowed and example.input not in shown:
            tests.append(example)
    return tests


# --------------------------------------------------------------- sessions


def new_session_dir(base: Path | None = None) -> Path:
    base = base or Path.cwd()
    candidate = base / SESSION_DIR_PREFIX
    index = 1
    while candidate.exists():
        candidate = base / f"{SESSION_DIR_PREFIX}-{index}"
        index += 1
    candidate.mkdir(parents=True)
    return candidate


def save_session(path: Path, state: dict) -> None:
    session_file = path / SESSION_FILE
    temporary = session_file.with_name(session_file.name + ".tmp")
    temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
    temporary.replace(session_file)


def _int(value, default: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def _timestamp(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    if not 0 <= value < 32503680000:  # year 3000; also rejects inf / nan
        return 0.0
    return float(value)


def sanitize_session(state) -> dict | None:
    """A session state with every field of the right type, or None."""
    if not isinstance(state, dict):
        return None
    mode = state.get("mode")
    rank = state.get("rank")
    if mode not in ("real", "practice"):
        return None
    if isinstance(rank, bool) or not isinstance(rank, int):
        return None
    completed = state.get("completed")
    if not isinstance(completed, list):
        completed = []
    current_task = state.get("current_task")
    return {
        "version": _int(state.get("version"), 1),
        "mode": mode,
        "rank": rank,
        "points": min(max(_int(state.get("points")), 0), 100),
        "current_level": _int(state.get("current_level"), 1),
        "current_task": (
            current_task
            if isinstance(current_task, int) and not isinstance(current_task, bool)
            else None
        ),
        "completed": sorted(
            {
                item
                for item in completed
                if isinstance(item, int) and not isinstance(item, bool)
            }
        ),
        "finished": state.get("finished") is True,
        "passed": state.get("passed") is True,
        "created": _timestamp(state.get("created")),
        "updated": _timestamp(state.get("updated")),
    }


def load_session(path: Path) -> dict | None:
    try:
        text = (path / SESSION_FILE).read_text(encoding="utf-8")
        state = json.loads(text)
    except (OSError, ValueError, RecursionError):
        return None
    return sanitize_session(state)


def find_sessions(base: Path | None = None) -> list[tuple[Path, dict]]:
    """Saved sessions in the working directory, most recent first."""
    base = base or Path.cwd()
    sessions = []
    for entry in base.glob(f"{SESSION_DIR_PREFIX}*"):
        if not entry.is_dir():
            continue
        state = load_session(entry)
        if state is not None:
            sessions.append((entry, state))
    sessions.sort(key=lambda item: item[1].get("updated", 0), reverse=True)
    return sessions
