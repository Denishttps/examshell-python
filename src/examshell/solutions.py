"""Reference solutions: bundled with the package, remote as a fallback."""

import ast

import requests

from .models import Task
from .storage import bundled_solution

SOLUTIONS_BASE_URL = (
    "https://raw.githubusercontent.com/Denishttps/examshell-solutions/main"
)

_remote_cache: dict[tuple[int, str], str | None] = {}


def solution_url(rank: int, task: Task) -> str:
    return f"{SOLUTIONS_BASE_URL}/rank{rank}/{task.name}/{task.file}"


def fetch_remote_solution(rank: int, task: Task, timeout: float = 5) -> str | None:
    key = (rank, task.name)
    if key in _remote_cache:
        return _remote_cache[key]
    text = None
    try:
        response = requests.get(solution_url(rank, task), timeout=timeout)
        if response.ok:
            ast.parse(response.text)
            text = response.text
    except (requests.RequestException, SyntaxError, ValueError):
        text = None
    _remote_cache[key] = text
    return text


def get_solution(rank: int, task: Task, allow_remote: bool = True) -> str | None:
    text = bundled_solution(rank, task)
    if text is None and allow_remote:
        text = fetch_remote_solution(rank, task)
    return text
