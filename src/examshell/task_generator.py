import ast
import random
import time
from pathlib import Path

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from .grader import grade
from .models import Task
from .storage import (
    SESSION_FILE,
    get_available_ranks,
    get_tasks,
    hidden_tests,
    load_session,
    new_session_dir,
    save_session,
)

__all__ = [
    "TaskManager",
    "find_forbidden_usages",
    "get_available_ranks",
    "get_tasks",
    "solution_template",
]

console = Console()
SESSION_VERSION = 1

# Ways to reach a function by a computed name; refused when a task has a
# forbidden list, since they would make the list trivial to bypass.
DYNAMIC_ACCESS = {
    "eval",
    "exec",
    "compile",
    "__import__",
    "builtins.eval",
    "builtins.exec",
    "builtins.compile",
    "builtins.__import__",
    "importlib.import_module",
    "importlib.__import__",
}


def find_forbidden_usages(
    source: str, forbidden: list[str]
) -> list[tuple[str, int]]:
    if not forbidden:
        return []

    tree = ast.parse(source)
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                local_name = alias.asname or alias.name.split(".")[0]
                aliases[local_name] = alias.name if alias.asname else local_name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                local_name = alias.asname or alias.name
                aliases[local_name] = f"{node.module}.{alias.name}"

    normalized = [(name, name.removesuffix("()")) for name in forbidden]

    def qualified_name(node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            base = qualified_name(node.value)
            return f"{base}.{node.attr}" if base else node.attr
        return None

    def forbidden_name(name: str) -> str | None:
        for original, target in normalized:
            if target.startswith("."):
                if name.endswith(target):
                    return original
            elif name == target or (
                "." not in target and name == f"builtins.{target}"
            ):
                return original
        return None

    # "heapq.merge()" -> module "heapq" (for star imports), word "merge"
    forbidden_modules: dict[str, str] = {}
    forbidden_words: dict[str, str] = {}
    for original, target in normalized:
        parts = target.lstrip(".").split(".")
        forbidden_words.setdefault(parts[-1], original)
        if not target.startswith(".") and len(parts) > 1:
            forbidden_modules.setdefault(".".join(parts[:-1]), original)

    usages = []
    seen = set()

    def add(match: str, line: int) -> None:
        if (match, line) not in seen:
            usages.append((match, line))
            seen.add((match, line))

    for node in ast.walk(tree):
        if isinstance(node, (ast.Name, ast.Attribute)):
            name = qualified_name(node)
            match = forbidden_name(name) if name else None
            if match:
                add(match, node.lineno)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            # `from heapq import merge` is a forbidden usage on its own line.
            module = node.module if isinstance(node, ast.ImportFrom) else None
            for alias in node.names:
                if alias.name == "*" and module in forbidden_modules:
                    add(forbidden_modules[module], node.lineno)
                    continue
                name = f"{module}.{alias.name}" if module else alias.name
                match = forbidden_name(name)
                if match:
                    add(match, node.lineno)
        elif isinstance(node, ast.Call):
            # eval("sor" + "ted"), __import__("heapq"), importlib.import_module
            name = qualified_name(node.func)
            if name in DYNAMIC_ACCESS:
                add(f"{name}() (not allowed with forbidden functions)", node.lineno)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            # getattr(heapq, "merge"), getattr(d, "rotate")
            if node.value in forbidden_words:
                add(forbidden_words[node.value], node.lineno)
    usages.sort(key=lambda usage: usage[1])
    return usages


def solution_template(task: Task) -> str:
    """Starter file: the required signature with an empty body."""
    lines = []
    if "Any" in task.signature:
        lines += ["from typing import Any", "", ""]
    signature = task.signature.strip()
    if not signature.endswith(":"):
        signature += ":"
    lines += [signature, "    pass", ""]

    defined = signature.split("(", 1)[0].removeprefix("def ").strip()
    others = [name for name in task.required_functions if name != defined]
    for name in others:
        lines += ["", f"def {name}():  # TODO: complete the signature", "    pass", ""]
    return "\n".join(lines)


class TaskManager:
    def __init__(
        self,
        real_mode: bool = True,
        rank: int = 3,
        path: Path | None = None,
    ):
        self.rank = rank
        self.data = sorted(get_tasks(rank), key=lambda task: (task.level, task.id))
        self.real_mode = real_mode
        self.points = 0
        self.current_level = min((task.level for task in self.data), default=1)
        self.current_task: int | None = None
        self.completed: set[int] = set()
        self.finished = False
        self.passed = False
        self.created = time.time()
        self.path = path if path is not None else new_session_dir()
        (self.path / "subjects").mkdir(parents=True, exist_ok=True)
        (self.path / "rendu").mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ sessions

    @property
    def mode(self) -> str:
        return "real" if self.real_mode else "practice"

    def to_state(self) -> dict:
        return {
            "version": SESSION_VERSION,
            "mode": self.mode,
            "rank": self.rank,
            "points": self.points,
            "current_level": self.current_level,
            "current_task": self.current_task,
            "completed": sorted(self.completed),
            "finished": self.finished,
            "passed": self.passed,
            "created": self.created,
            "updated": time.time(),
        }

    def save(self) -> bool:
        """Save progress; a disk problem is reported, never fatal."""
        try:
            save_session(self.path, self.to_state())
            return True
        except OSError as exc:
            console.print(
                f"[red]Could not save the session:[/red] {escape(str(exc))}"
            )
            return False

    def has_saved_state(self) -> bool:
        return (self.path / SESSION_FILE).is_file()

    def discard_if_unused(self) -> None:
        """Remove the session folder if nothing was ever written to it."""
        if self.has_saved_state():
            return
        for folder in (self.path / "subjects", self.path / "rendu", self.path):
            try:
                folder.rmdir()  # only succeeds when empty
            except OSError:
                return

    @classmethod
    def resume(cls, path: Path) -> "TaskManager":
        state = load_session(path)
        if state is None:
            raise ValueError(f"No saved session in {path}")
        manager = cls(
            real_mode=state["mode"] == "real", rank=state["rank"], path=path
        )
        manager.points = state["points"]
        levels = manager.levels
        level = state["current_level"]
        if level not in levels:
            later = [known for known in levels if known >= level]
            level = later[0] if later else (levels[-1] if levels else 1)
        manager.current_level = level
        manager.completed = {
            task_id
            for task_id in state.get("completed", [])
            if manager.get_task_by_id(task_id) is not None
        }
        manager.created = state["created"] or manager.created
        manager.finished = False
        manager.passed = state["passed"]
        task = manager.get_task_by_id(state["current_task"])
        if task is not None and (
            not manager.real_mode or task.level == manager.current_level
        ):
            manager.current_task = task.id
        return manager

    # --------------------------------------------------------------- tasks

    def get_next_task(self) -> Task | None:
        if self.real_mode:
            return self._get_task_by_real_mode()
        return self._get_next_task()

    def get_data_by_level(self, level) -> list[Task]:
        return [task for task in self.data if task.level == level]

    def get_task_by_id(self, id) -> Task | None:
        for task in self.data:
            if task.id == id:
                return task
        return None

    @property
    def task(self) -> Task | None:
        return self.get_task_by_id(self.current_task)

    def set_current_task(self, task: Task) -> None:
        self.current_task = task.id

    def _get_task_by_real_mode(self) -> Task | None:
        data = self.get_data_by_level(self.current_level)
        if not data:
            return None
        task = random.choice(data)
        self.current_task = task.id
        return task

    def _get_next_task(self) -> Task | None:
        if not self.data:
            return None
        task = self.task
        if task is None:
            self.current_task = self.data[0].id
            return self.data[0]

        next_task_index = self.data.index(task) + 1
        if next_task_index < len(self.data):
            next_task = self.data[next_task_index]
            self.current_task = next_task.id
            return next_task
        return None

    @property
    def levels(self) -> list[int]:
        return sorted({task.level for task in self.data})

    @property
    def level_count(self) -> int:
        return len(self.levels)

    def complete_current_level(self) -> None:
        completed_levels = sum(
            level <= self.current_level for level in self.levels
        )
        self.points = 100 * completed_levels // max(self.level_count, 1)
        if self.current_task is not None:
            self.completed.add(self.current_task)
        later = [level for level in self.levels if level > self.current_level]
        # Levels may have gaps (1, 2, 4): move to the next real one.
        self.current_level = later[0] if later else self.current_level + 1

    # --------------------------------------------------------------- files

    def subject_path(self, task: Task) -> Path:
        return self.path / "subjects" / task.name / f"{task.name}.en.txt"

    def solution_path(self, task: Task) -> Path:
        return self.path / "rendu" / task.name / task.file

    def create_task_files(self, save: bool = True) -> None:
        task = self.task
        if task is None:
            raise ValueError("No current task selected")

        path_subject = self.path / "subjects" / task.name
        path_subject.mkdir(parents=True, exist_ok=True)

        solution = self.solution_path(task)
        solution.parent.mkdir(parents=True, exist_ok=True)
        if not solution.exists():
            # Never overwrite work the student has already written.
            solution.write_text(solution_template(task), encoding="utf-8")

        text_examples = "\n\n"
        for example in task.examples:
            text_examples += example.input + "\n"
            text_examples += example.output + "\n\n"

        forbidden = ""
        if task.forbidden:
            forbidden = "\nForbidden: " + ", ".join(task.forbidden) + "\n"

        for lang, text in task.description.languages().items():
            file_path = path_subject / f"{task.name}.{lang}.txt"
            file_path.write_text(
                text
                + "\n\n"
                + task.signature
                + "\n"
                + forbidden
                + text_examples.rstrip("\n")
                + "\n",
                encoding="utf-8",
            )
        if save:
            self.save()

    # ------------------------------------------------------------- grading

    def check_task(self) -> bool:
        task = self.task
        if task is None:
            console.print("[red]No current task.[/red]")
            return False

        file_path = self.solution_path(task)
        console.rule(f"[bold cyan]Checking: {task.name}[/bold cyan]")

        if not file_path.is_file():
            console.print(
                Panel(
                    f"[red]File not found:[/red] {escape(str(file_path))}",
                    title="[bold red]Error[/bold red]",
                    border_style="red",
                )
            )
            return False

        try:
            source = file_path.read_text(encoding="utf-8")
            forbidden_usages = find_forbidden_usages(source, task.forbidden)
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError) as exc:
            console.print(
                Panel(
                    f"[red]Failed to read or parse solution:[/red]\n"
                    f"{escape(str(exc))}",
                    title="[bold red]Solution error[/bold red]",
                    border_style="red",
                )
            )
            return False

        if forbidden_usages:
            details = "\n".join(
                f"{escape(name)} at line {line}"
                for name, line in forbidden_usages
            )
            console.print(
                Panel(
                    "[bold red]Check failed: forbidden function used.[/bold red]\n"
                    + details,
                    title="[bold red]Forbidden usage[/bold red]",
                    border_style="red",
                )
            )
            return False

        with console.status("[bold]Running tests...[/bold]"):
            outcome = grade(
                task, file_path, hidden=hidden_tests(self.rank, task)
            )

        if outcome.import_error is not None:
            console.print(
                Panel(
                    f"[red]Failed to import module:[/red]\n"
                    f"{escape(outcome.import_error)}",
                    title="[bold red]Import error[/bold red]",
                    border_style="red",
                )
            )
            return False

        table = Table(show_header=True, header_style="bold magenta")
        table.add_column("Test", justify="right")
        table.add_column("Input", overflow="fold")
        table.add_column("Expected", overflow="fold")
        table.add_column("Got", overflow="fold")
        table.add_column("Status", justify="center")

        labels = {
            "ok": ("green", "OK"),
            "fail": ("red", "FAIL"),
            "error": ("red", "ERROR"),
            "timeout": ("red", "TIMEOUT"),
            "skipped": ("dim", "SKIPPED"),
        }

        def add_row(label: str, result) -> None:
            color, status = labels.get(result.status, ("red", "ERROR"))
            table.add_row(
                label,
                escape(result.input),
                escape(result.expected),
                f"[{color}]{escape(result.got)}[/{color}]",
                f"[bold {color}]{status}[/bold {color}]",
            )

        shown = [result for result in outcome.results if not result.hidden]
        hidden = [result for result in outcome.results if result.hidden]
        for idx, result in enumerate(shown, start=1):
            add_row(str(idx), result)

        if self.real_mode:
            # Like the real exam: only the first failing hidden test is shown.
            first_failure = next(
                (
                    (idx, result)
                    for idx, result in enumerate(hidden, start=1)
                    if result.status != "ok"
                ),
                None,
            )
            if first_failure is not None:
                add_row(f"hidden {first_failure[0]}", first_failure[1])
        else:
            for idx, result in enumerate(hidden, start=1):
                add_row(f"[dim]hidden {idx}[/dim]", result)
        console.print(table)

        def count(results) -> str:
            ok = sum(result.status == "ok" for result in results)
            return f"{ok}/{len(results)}"

        summary = f"examples {count(shown)}"
        if hidden:
            summary += f", hidden tests {count(hidden)}"
        if outcome.passed:
            console.print(
                Panel(
                    f"[bold green]All tests passed![/bold green] ({summary})",
                    border_style="green",
                )
            )
        else:
            reason = " Time limit exceeded." if outcome.timed_out else ""
            console.print(
                Panel(
                    f"[bold red]Some tests failed.[/bold red] ({summary})"
                    + reason,
                    border_style="red",
                )
            )
        return outcome.passed
