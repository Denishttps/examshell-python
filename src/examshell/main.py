import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from rich import box
from rich.align import Align
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.progress import BarColumn, Progress, TextColumn
from rich.prompt import Prompt
from rich.syntax import Syntax
from rich.table import Table

from . import __version__
from .models import Task
from .solutions import get_solution
from .storage import find_sessions, user_data_dir
from .task_generator import TaskManager, get_available_ranks, get_tasks
from . import updater
from .utils import download_subjects

console = Console()
RANK_URLS = {
    3: "https://rank03.42exam.net/js/data.js",
    4: "https://rank04.42exam.net/js/data.js",
    5: "https://rank05.42exam.net/js/data.js",
}

# How a session loop ended.
FINISHED = "finished"  # user typed `finish`; the session can be resumed
PASSED = "passed"  # real exam passed; nothing left to resume
INTERRUPTED = "interrupted"  # Ctrl+C / Ctrl+D; saved, the program exits


# ------------------------------------------------------------------ updates


def update_rank_files() -> None:
    data_dir = user_data_dir()
    console.print("[dim]Checking for exam rank updates...[/dim]")

    def update(item: tuple[int, str]) -> tuple[int, bool]:
        rank, url = item
        try:
            download_subjects(url, str(data_dir / f"rank{rank}.json"))
            return rank, True
        except Exception:
            return rank, False

    with ThreadPoolExecutor(max_workers=len(RANK_URLS)) as pool:
        results = sorted(pool.map(update, RANK_URLS.items()))

    for rank, ok in results:
        if ok:
            console.print(f"[green]Rank {rank:02d} updated.[/green]")
        else:
            console.print(
                f"[yellow]Could not update rank {rank:02d}; "
                "using local data if available.[/yellow]"
            )


def offer_update() -> None:
    found = updater.available_update()
    if found is None:
        return
    current, latest = found
    command = updater.upgrade_command(latest)
    shown = " ".join(
        "python" if part == sys.executable else part for part in command
    )
    console.print(
        Panel.fit(
            f"[bold green]A new version is available:[/bold green] "
            f"{escape(current)} → [bold]{escape(latest)}[/bold]\n"
            f"[dim]{escape(shown)}[/dim]\n\n"
            "[bold]Update now[/bold] [dim](y)[/dim]   "
            "[bold]Later[/bold] [dim](n)[/dim]   "
            "[bold]Skip this version[/bold] [dim](s)[/dim]",
            title="[bold]Update[/bold]",
            border_style="green",
        )
    )
    answer = ask("Your answer", ["y", "n", "s"], "y")
    if answer == "s":
        updater.skip_version(latest)
        return
    if answer == "n":
        return
    ran = updater.run_upgrade(command)
    now = updater.version_after_upgrade()
    fallback = updater.fallback_command(command)
    if now != latest and fallback is not None:
        console.print(
            "[yellow]Your package index does not have it yet; "
            "trying pypi.org directly...[/yellow]"
        )
        ran = updater.run_upgrade(fallback)
        now = updater.version_after_upgrade()
    if ran and now == latest:
        console.print(f"[green]Updated to {escape(latest)}. Restarting...[/green]")
        updater.restart()
    if now and now != latest and now != current:
        # e.g. a package mirror that does not have the new release yet
        console.print(
            f"[yellow]Version {escape(now)} was installed instead of "
            f"{escape(latest)}.[/yellow] Restart examshell42 to use it."
        )
        raise SystemExit(0)
    console.print(
        f"[red]The update to {escape(latest)} failed[/red] "
        "(your package index may not have it yet). You can run it yourself:\n"
        f"  {escape(shown)}"
    )
    Prompt.ask("[dim]Press Enter to continue[/dim]", default="")


# -------------------------------------------------------------------- menus


def ask(prompt: str, choices: list[str], default: str | None = None) -> str:
    """Case-insensitive choice prompt."""
    lowered = {choice.lower(): choice for choice in choices}
    while True:
        kwargs = {"default": default} if default is not None else {}
        answer = Prompt.ask(prompt, **kwargs).strip().lower()
        if answer in lowered:
            return lowered[answer]
        console.print(
            "[red]Please choose one of:[/red] " + ", ".join(choices)
        )


def confirm(prompt: str) -> bool:
    answer = ask(prompt + " [dim](y/n)[/dim]", ["y", "yes", "n", "no"], "n")
    return answer in ("y", "yes")


def choose_mode() -> str | None:
    console.clear()
    console.print(
        Panel.fit(
            "[bold cyan]Real mode[/bold cyan] [dim](1)[/dim]\n"
            "[bold yellow]Practice mode[/bold yellow] [dim](2)[/dim]\n"
            "[bold green]Best solutions[/bold green] [dim](3)[/dim]\n"
            "[dim]Back (b)[/dim]",
            title="[bold]Choose your Exam mode[/bold]",
            border_style="cyan",
        )
    )
    mode = ask("Your answer", ["1", "2", "3", "b"])
    if mode == "b":
        return None
    return {"1": "real", "2": "practice", "3": "solutions"}[mode]


def choose_rank() -> int | None:
    ranks = get_available_ranks()
    if not ranks:
        console.print(
            Panel(
                "[bold red]No exam ranks are available.[/bold red]",
                border_style="red",
            )
        )
        raise SystemExit(1)

    if len(ranks) == 1:
        return ranks[0]

    console.clear()
    console.print(
        Panel.fit(
            "\n".join(
                f"[bold cyan]Rank {rank:02d}[/bold cyan] [dim]({rank})[/dim]"
                for rank in ranks
            )
            + "\n[dim]Back (b)[/dim]",
            title="[bold]Choose your Exam rank[/bold]",
            border_style="cyan",
        )
    )
    answer = ask("Your answer", [str(rank) for rank in ranks] + ["b"])
    return None if answer == "b" else int(answer)


def describe_session(path: Path, state: dict) -> str:
    mode = "Real" if state.get("mode") == "real" else "Practice"
    updated = time.strftime(
        "%Y-%m-%d %H:%M", time.localtime(state.get("updated", 0))
    )
    details = f"{mode}, rank {state.get('rank', 0):02d}"
    if state.get("mode") == "real":
        details += f", {state.get('points', 0)}/100"
    else:
        details += f", {len(state.get('completed', []))} solved"
    return f"{escape(path.name)} [dim]({details}, {updated})[/dim]"


def resumable_sessions() -> list[tuple[Path, dict]]:
    return [
        (path, state)
        for path, state in find_sessions()
        if not state.get("passed")
    ]


def pick_saved_session(sessions: list[tuple[Path, dict]]) -> Path | None:
    console.clear()
    table = Table(title="Saved sessions", header_style="bold magenta")
    table.add_column("#", justify="right")
    table.add_column("Session")
    for index, (path, state) in enumerate(sessions, start=1):
        table.add_row(str(index), describe_session(path, state))
    console.print(table)
    numbers = [str(i) for i in range(1, len(sessions) + 1)]
    answer = ask("Pick a session number (b to go back)", numbers + ["b"])
    if answer == "b":
        return None
    return sessions[int(answer) - 1][0]


def session_menu(
    last: TaskManager | None, outcome: str | None, always_ask: bool = False
) -> str | Path:
    """Returns 'new', 'quit' or the directory of the session to resume."""
    sessions = resumable_sessions()
    can_return = last is not None and outcome == FINISHED
    others = [
        (path, state)
        for path, state in sessions
        if last is None or path.resolve() != last.path.resolve()
    ]

    if last is None and not sessions and not always_ask:
        return "new"

    lines = []
    choices = []
    if can_return:
        lines.append(
            "[bold cyan]Return to this session[/bold cyan] [dim](r)[/dim] "
            + describe_session(last.path, last.to_state())
        )
        choices.append("r")
    elif last is None and sessions:
        lines.append(
            "[bold cyan]Resume last session[/bold cyan] [dim](r)[/dim] "
            + describe_session(*sessions[0])
        )
        choices.append("r")
    if others and (can_return or last is not None or len(sessions) > 1):
        lines.append(
            "[bold cyan]Open another saved session[/bold cyan] [dim](l)[/dim]"
        )
        choices.append("l")
    lines.append("[bold yellow]New session[/bold yellow] [dim](n)[/dim]")
    lines.append("[dim]Quit (q)[/dim]")
    choices += ["n", "q"]

    console.print(
        Panel.fit(
            "\n".join(lines),
            title="[bold]What next?[/bold]",
            border_style="cyan",
        )
    )
    answer = ask("Your answer", choices)
    if answer == "r":
        return last.path if can_return else sessions[0][0]
    if answer == "l":
        picked = pick_saved_session(others)
        return (
            picked
            if picked is not None
            else session_menu(last, outcome, always_ask)
        )
    return {"n": "new", "q": "quit"}[answer]


# ------------------------------------------------------------------ screens


def points_bar(points: int, total: int = 100) -> Progress:
    progress = Progress(
        TextColumn("[bold]Progress[/bold]"),
        BarColumn(bar_width=40),
        TextColumn(f"[bold green]{points}[/bold green]/{total}"),
    )
    progress.add_task("points", total=total, completed=points)
    return progress


def display_path(path: Path) -> str:
    """Short, copy-pasteable path: relative to the working directory."""
    try:
        return str(path.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(path)


def task_info(manager: TaskManager, task: Task, level: int) -> Table:
    info = Table.grid(padding=(0, 1))
    info.add_column(style="bold", no_wrap=True)
    info.add_column(overflow="fold")
    info.add_row("Level:", f"{level} [dim]({escape(task.difficulty)})[/dim]")
    info.add_row(
        "Subject:", f"[italic]{escape(display_path(manager.subject_path(task)))}[/italic]"
    )
    info.add_row(
        "Upload to:",
        f"[italic]{escape(display_path(manager.solution_path(task)))}[/italic]",
    )
    if task.forbidden:
        info.add_row(
            "Forbidden:", f"[red]{escape(', '.join(task.forbidden))}[/red]"
        )
    return info


def commands_table(rows: list[tuple[str, str]], style: str) -> Table:
    commands = Table(
        title="Commands",
        box=box.SIMPLE,
        show_header=False,
        title_style="bold magenta",
    )
    commands.add_column(style=f"bold {style}")
    commands.add_column(style="dim")
    for row in rows:
        commands.add_row(*row)
    return commands


REAL_COMMANDS = [
    ("grademe", "check the answer"),
    ("subject", "show the task description"),
    ("status", "show this message again"),
    ("finish", "leave the exam (it is saved, you can come back)"),
]

PRACTICE_COMMANDS = [
    ("grademe", "check the answer"),
    ("subject", "show the task description"),
    ("solution", "show a reference solution"),
    ("list", "show all available tasks"),
    ("choose [N]", "pick a task by number"),
    ("next / skip", "move to the next task in order"),
    ("prev", "move to the previous task"),
    ("status", "show this message again"),
    ("finish", "leave practice (it is saved, you can come back)"),
]


def real_mode_screen(manager: TaskManager, task: Task) -> None:
    console.print(
        Panel.fit(
            "[bold]Welcome to the exam[/bold]",
            border_style="cyan",
            box=box.HEAVY,
        )
    )
    console.rule(f"[bold cyan]{escape(task.name)}[/bold cyan]", style="cyan")
    console.print(points_bar(manager.points))
    console.print(task_info(manager, task, manager.current_level))
    console.print(commands_table(REAL_COMMANDS, "green"))


def practice_mode_screen(manager: TaskManager, task: Task) -> None:
    console.print(
        Panel.fit(
            "[bold]Welcome to practice mode[/bold]",
            border_style="yellow",
            box=box.HEAVY,
        )
    )
    done = " [green]✓ solved[/green]" if task.id in manager.completed else ""
    console.rule(
        f"[bold yellow]{escape(task.name)}[/bold yellow]{done}", style="yellow"
    )
    console.print(
        f"[dim]Solved {len(manager.completed)} of {len(manager.data)} tasks[/dim]"
    )
    console.print(task_info(manager, task, task.level))
    console.print(commands_table(PRACTICE_COMMANDS, "yellow"))


def show_subject(task: Task) -> None:
    examples = "\n".join(
        f"{escape(example.input)}\n[green]{escape(example.output)}[/green]"
        for example in task.examples
    )
    body = (
        escape(task.description.en)
        + f"\n\n[bold]{escape(task.signature)}[/bold]"
    )
    if task.forbidden:
        body += f"\n[red]Forbidden: {escape(', '.join(task.forbidden))}[/red]"
    body += "\n\n" + examples
    console.print(
        Panel(body, title=f"[bold]{escape(task.name)}[/bold]", border_style="blue")
    )


def task_list_table(manager: TaskManager) -> Table:
    table = Table(title="Available tasks", header_style="bold magenta")
    table.add_column("#", justify="right")
    table.add_column("Name")
    table.add_column("Level", justify="center")
    table.add_column("Difficulty", justify="center")
    table.add_column("Solved", justify="center")

    for idx, task in enumerate(manager.data, start=1):
        current = " [bold yellow]◀[/bold yellow]" if task.id == manager.current_task else ""
        table.add_row(
            str(idx),
            escape(task.name) + current,
            str(task.level),
            escape(task.difficulty),
            "[green]✓[/green]" if task.id in manager.completed else "",
        )
    return table


# ---------------------------------------------------------------- real mode


def exam_passed_screen(manager: TaskManager) -> None:
    console.print(points_bar(manager.points))
    console.print(
        Panel.fit(
            Align.center(
                "[bold green]You passed the exam, congratulations![/bold green]\n"
                f"[bold]{manager.points}/100[/bold]"
            ),
            border_style="green",
            box=box.DOUBLE,
        )
    )


def grademe(manager: TaskManager, task: Task) -> Task | None:
    """Grade the current real-mode task; None means the exam is over."""
    if not manager.check_task():
        console.print(
            Panel(
                "[bold red]Failed.[/bold red] You can retry",
                border_style="red",
            )
        )
        return task

    manager.complete_current_level()
    if manager.points >= 100:
        manager.passed = True
        manager.finished = True
        manager.save()
        exam_passed_screen(manager)
        return None

    next_task = manager.get_next_task()
    if next_task is None:
        manager.passed = True
        manager.finished = True
        manager.save()
        console.print(
            Panel.fit(
                Align.center(
                    "[bold yellow]No more tasks left.[/bold yellow]\n"
                    f"[bold]Final score: {manager.points}/100[/bold]"
                ),
                border_style="yellow",
                box=box.DOUBLE,
            )
        )
        return None

    manager.create_task_files()
    return next_task


def real_mode(manager: TaskManager) -> str:
    task = manager.task or manager.get_next_task()
    if task is None:
        console.clear()
        console.print(
            Panel(
                "[bold red]No tasks available to start the exam.[/bold red]",
                border_style="red",
            )
        )
        return FINISHED

    manager.create_task_files()
    console.clear()
    real_mode_screen(manager, task)

    while True:
        try:
            user_input = Prompt.ask("[bold cyan]exam42[/bold cyan]").strip()
        except (KeyboardInterrupt, EOFError):
            manager.save()
            return INTERRUPTED
        command = user_input.lower()

        match command:
            case "":
                continue
            case "status" | "help":
                console.clear()
                real_mode_screen(manager, task)
            case "subject":
                console.clear()
                real_mode_screen(manager, task)
                show_subject(task)
            case "grademe":
                console.clear()
                real_mode_screen(manager, task)
                next_task = grademe(manager, task)
                if next_task is None:
                    return PASSED
                if next_task is not task:
                    task = next_task
                    console.clear()
                    real_mode_screen(manager, task)
                    console.print(
                        Panel(
                            "[bold green]Task passed[/bold green] "
                            f"({manager.points}/100). Here is your next task.",
                            border_style="green",
                        )
                    )
            case "solution" | "solutions":
                console.clear()
                real_mode_screen(manager, task)
                console.print(
                    Panel(
                        "[bold red]Solutions are not available in real mode.[/bold red]\n"
                        "Use practice mode to see reference solutions.",
                        border_style="red",
                    )
                )
            case "finish" | "exit" | "quit":
                manager.finished = True
                saved = manager.save()
                console.clear()
                console.print(
                    f"[yellow]Exam left at {manager.points}/100. "
                    + (
                        "It is saved — you can return to it.[/yellow]"
                        if saved
                        else "[red]Progress could not be saved.[/red][/yellow]"
                    )
                )
                return FINISHED
            case _:
                console.clear()
                real_mode_screen(manager, task)
                console.print(
                    f"[red]Unknown command:[/red] {escape(repr(user_input))}"
                )


# ------------------------------------------------------------ practice mode


def choose_task(manager: TaskManager, choice: str | None = None) -> Task | None:
    numbers = [str(i) for i in range(1, len(manager.data) + 1)]
    if choice is None:
        console.print(task_list_table(manager))
        choice = ask("Pick a task number (b to go back)", numbers + ["b"])
        if choice == "b":
            return None
    elif choice not in numbers:
        return None

    task = manager.data[int(choice) - 1]
    manager.set_current_task(task)
    return task


def show_solution(manager: TaskManager, task: Task) -> None:
    if task.id not in manager.completed and not confirm(
        "[yellow]You haven't solved this task yet. "
        "Show the reference solution anyway?[/yellow]"
    ):
        return

    with console.status("[bold]Loading solution...[/bold]"):
        text = get_solution(manager.rank, task)
    if text is None:
        console.print(
            Panel(
                "[yellow]No reference solution is available for this task.[/yellow]",
                border_style="yellow",
            )
        )
        return

    copy = manager.path / "solutions" / task.name / task.file
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_text(text, encoding="utf-8")
    console.print(
        Panel(
            Syntax(text.rstrip("\n"), "python", line_numbers=True),
            title=f"[bold green]Reference solution: {escape(task.file)}[/bold green]",
            subtitle=f"[dim]saved to {escape(display_path(copy))}[/dim]",
            border_style="green",
        )
    )


def practice_mode(manager: TaskManager) -> str:
    console.clear()
    task = manager.task
    if task is None:
        console.print(
            Panel.fit(
                "[bold]Welcome to practice mode[/bold]",
                border_style="yellow",
                box=box.HEAVY,
            )
        )
        console.print("[dim]Pick a task to start with.[/dim]")
        try:
            task = choose_task(manager)
        except (KeyboardInterrupt, EOFError):
            return INTERRUPTED
        if task is None:
            task = manager.get_next_task()
        if task is None:
            console.print("[red]No tasks available.[/red]")
            return FINISHED

    manager.create_task_files()
    console.clear()
    practice_mode_screen(manager, task)

    def redraw() -> None:
        console.clear()
        practice_mode_screen(manager, task)

    while True:
        try:
            user_input = Prompt.ask("[bold yellow]practice42[/bold yellow]").strip()
            command, _, argument = user_input.lower().partition(" ")
            argument = argument.strip()

            match command:
                case "":
                    continue
                case "status" | "help":
                    redraw()
                case "subject":
                    redraw()
                    show_subject(task)
                case "list":
                    redraw()
                    console.print(task_list_table(manager))
                case "choose":
                    redraw()
                    picked = choose_task(manager, argument or None)
                    if picked is None:
                        if argument:
                            console.print(
                                f"[red]No task number {escape(argument)}.[/red]"
                            )
                        continue
                    task = picked
                    manager.create_task_files()
                    redraw()
                case "next" | "skip" | "prev":
                    index = manager.data.index(task)
                    target = index + (-1 if command == "prev" else 1)
                    if 0 <= target < len(manager.data):
                        task = manager.data[target]
                        manager.set_current_task(task)
                        manager.create_task_files()
                        redraw()
                    else:
                        redraw()
                        edge = "first" if command == "prev" else "last"
                        console.print(
                            Panel(
                                f"[yellow]This is the {edge} task.[/yellow]",
                                border_style="yellow",
                            )
                        )
                case "grademe":
                    redraw()
                    if manager.check_task():
                        manager.completed.add(task.id)
                        manager.save()
                        console.print(
                            Panel(
                                "[bold green]Correct! Well done.[/bold green] "
                                "Type [bold]next[/bold] for the next task or "
                                "[bold]solution[/bold] to compare with the "
                                "reference.",
                                border_style="green",
                            )
                        )
                    else:
                        console.print(
                            Panel(
                                "[bold red]Failed.[/bold red] You can retry "
                                "(or type [bold]solution[/bold] for a hint).",
                                border_style="red",
                            )
                        )
                case "solution" | "solutions" | "answer":
                    redraw()
                    show_solution(manager, task)
                case "finish" | "exit" | "quit":
                    manager.finished = True
                    saved = manager.save()
                    console.clear()
                    console.print(
                        "[yellow]Practice left. It is saved — "
                        "you can return to it.[/yellow]"
                        if saved
                        else "[red]Practice left, but progress could not "
                        "be saved.[/red]"
                    )
                    return FINISHED
                case _:
                    redraw()
                    console.print(
                        f"[red]Unknown command:[/red] {escape(repr(user_input))}"
                    )
        except (KeyboardInterrupt, EOFError):
            manager.save()
            return INTERRUPTED


# ----------------------------------------------------------- solutions mode


def solutions_mode(rank: int) -> None:
    root = Path.cwd() / "exam42_solutions" / f"rank{rank:02d}"
    root.mkdir(parents=True, exist_ok=True)
    manager_tasks = sorted(get_tasks(rank), key=lambda task: (task.level, task.id))

    table = Table(title=f"Best solutions for rank {rank:02d}")
    table.add_column("Task")
    table.add_column("Status")

    found = 0
    with console.status("[bold]Collecting solutions...[/bold]"):
        for task in manager_tasks:
            path = root / task.name / task.file
            if path.is_file():
                found += 1
                table.add_row(escape(task.name), "[dim]Already present[/dim]")
                continue
            text = get_solution(rank, task)
            if text is None:
                table.add_row(escape(task.name), "[yellow]Not available[/yellow]")
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            found += 1
            table.add_row(escape(task.name), "[green]Saved[/green]")

    console.clear()
    console.print(table)
    console.print(
        f"[green]{found} of {len(manager_tasks)} solutions available.[/green]"
    )
    console.print(f"[dim]Solutions folder: {escape(str(root))}[/dim]")
    Prompt.ask("[bold green]Press Enter to go back[/bold green]", default="")


# ---------------------------------------------------------------------- cli


def start_new_session() -> TaskManager | None:
    """Ask for rank and mode; None means the user went back."""
    while True:
        rank = choose_rank()
        if rank is None:
            return None
        mode = choose_mode()
        if mode is None:
            if len(get_available_ranks()) == 1:
                return None
            continue
        if mode == "solutions":
            try:
                solutions_mode(rank)
            except OSError as exc:
                console.print(
                    f"[red]Cannot write solutions:[/red] {escape(str(exc))}"
                )
                Prompt.ask("[dim]Press Enter to go back[/dim]", default="")
            continue
        return TaskManager(real_mode=mode == "real", rank=rank)


def run_session(manager: TaskManager) -> str:
    if manager.real_mode:
        return real_mode(manager)
    return practice_mode(manager)


def main_loop() -> None:
    last: TaskManager | None = None
    outcome: str | None = None
    went_back = False
    notice: str | None = None
    while True:
        if last is None:
            console.clear()
        else:
            console.print()
        if notice:
            console.print(notice)
            notice = None
        choice = session_menu(last, outcome, always_ask=went_back)
        went_back = False
        if choice == "quit":
            console.print("[dim]Bye![/dim]")
            return

        manager: TaskManager | None = None
        try:
            if choice == "new":
                manager = start_new_session()
                if manager is None:
                    went_back = True
                    last, outcome = None, None
                    continue
            else:
                manager = TaskManager.resume(choice)
            outcome = run_session(manager)
        except (ValueError, OSError) as exc:
            # Unwritable folder, a file where a folder should be, bad data...
            action = "start" if choice == "new" else "resume"
            notice = (
                f"[red]Cannot {action} the session:[/red] {escape(str(exc))}"
            )
            if manager is not None:
                manager.discard_if_unused()
            last, outcome, went_back = None, None, True
            continue

        last = manager
        if outcome == INTERRUPTED:
            if manager.has_saved_state():
                console.print(
                    f"\n[yellow]Session saved in "
                    f"{escape(display_path(manager.path))}. "
                    "Run examshell42 again to resume it.[/yellow]"
                )
            else:
                manager.discard_if_unused()
                console.print("\n[dim]Bye![/dim]")
            return


def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="examshell42",
        description="Interactive 42-style exam practice shell.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="do not check the exam sites for task updates",
    )
    parser.add_argument(
        "--no-update-check",
        action="store_true",
        help="do not check PyPI for a newer examshell version",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    args = parser.parse_args(argv)

    # Undecodable bytes typed or piped in must not crash a prompt.
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError, OSError):
            pass

    try:
        if not args.offline and not args.no_update_check:
            offer_update()
        if not args.offline:
            update_rank_files()
        main_loop()
    except (KeyboardInterrupt, EOFError):
        console.print("\n[dim]Bye![/dim]")


if __name__ == "__main__":
    cli()
