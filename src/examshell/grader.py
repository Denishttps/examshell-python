"""Grades a solution file against a task's examples in a subprocess.

The student's code runs in a child process that only reports the repr of
each return value. Comparison with the expected value happens here, so
patching the runner from inside the solution cannot turn a wrong answer into
a pass. (The examples are public, so hard-coding them is still possible;
that is a limit of example-based grading, not of the sandbox.)
"""

import ast
import json
import os
import signal
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .models import Example, Task

RUNNER = Path(__file__).with_name("_runner.py")
MARKER = "@@EXAMSHELL-RESULT@@"
DEFAULT_TIMEOUT = 10.0
DISPLAY_LIMIT = 2000


@dataclass
class ExampleResult:
    input: str
    expected: str
    got: str
    status: str  # ok | fail | error | timeout | skipped
    hidden: bool = False


@dataclass
class GradeResult:
    results: list[ExampleResult] = field(default_factory=list)
    import_error: str | None = None
    timed_out: bool = False

    @property
    def passed(self) -> bool:
        return (
            self.import_error is None
            and not self.timed_out
            and bool(self.results)
            and all(result.status == "ok" for result in self.results)
        )


def _shorten(text: str) -> str:
    return text if len(text) <= DISPLAY_LIMIT else text[:DISPLAY_LIMIT] + "..."


def same_value(result: object, expected: object) -> bool:
    """Equality that does not accept 1 for True (or a list for a tuple)."""
    if isinstance(expected, bool) or isinstance(result, bool):
        return type(result) is type(expected) and result == expected
    if isinstance(expected, (list, tuple)):
        return (
            type(result) is type(expected)
            and len(result) == len(expected)
            and all(same_value(a, b) for a, b in zip(result, expected))
        )
    if isinstance(expected, dict):
        return (
            isinstance(result, dict)
            and result.keys() == expected.keys()
            and all(same_value(result[key], expected[key]) for key in expected)
        )
    return result == expected


def _parse(stdout: str | None) -> list[dict]:
    messages = []
    for line in (stdout or "").split("\n"):
        position = line.find(MARKER)
        if position < 0:
            continue
        try:
            message = json.loads(line[position + len(MARKER):])
        except ValueError:
            continue
        if isinstance(message, dict):
            messages.append(message)
    return messages


def _kill_group(process: subprocess.Popen) -> None:
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)
            return
        except OSError:
            pass
    try:
        process.kill()
    except OSError:
        pass


def _run(solution: Path, calls: list[str], timeout: float):
    """Returns (stdout, stderr, timed_out)."""
    popen_kwargs = {}
    if os.name == "posix":
        # Own process group: a fork()ed grandchild is killed with us.
        popen_kwargs["start_new_session"] = True
    process = subprocess.Popen(
        [sys.executable, "-I", "-B", str(RUNNER), str(solution)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(solution.parent),
        **popen_kwargs,
    )
    try:
        stdout, stderr = process.communicate(json.dumps(calls), timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        _kill_group(process)
        stdout, stderr = process.communicate()
        timed_out = True
    else:
        _kill_group(process)  # leftovers of a fork() that already finished
    return stdout, stderr, timed_out


def _compare(got_repr: str, expected_text: str) -> str:
    try:
        expected = ast.literal_eval(expected_text)
    except (ValueError, SyntaxError):
        return "error"
    try:
        result = ast.literal_eval(got_repr)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        return "fail"  # not a plain value: cannot equal a literal
    try:
        return "ok" if same_value(result, expected) else "fail"
    except RecursionError:
        return "fail"


def grade(
    task: Task,
    solution: Path,
    timeout: float = DEFAULT_TIMEOUT,
    hidden: list[Example] | None = None,
) -> GradeResult:
    """Run the subject's examples, then the hidden tests, in one process."""
    solution = Path(solution).resolve()
    cases = [(example, False) for example in task.examples]
    cases += [(example, True) for example in hidden or []]
    calls = [example.input for example, _ in cases]
    stdout, stderr, timed_out = _run(solution, calls, timeout)
    stderr = (stderr or "").strip()

    messages = _parse(stdout)
    outcome = GradeResult()

    for message in messages:
        if "import_error" in message:
            outcome.import_error = str(message["import_error"])
            outcome.timed_out = timed_out
            return outcome

    by_index: dict[int, dict] = {}
    for message in messages:
        index = message.get("index")
        if isinstance(index, int):
            by_index[index] = message  # the runner's own line comes last

    all_answered = all(index in by_index for index in range(len(calls)))
    outcome.timed_out = timed_out and not all_answered

    hung_reported = False
    for index, (example, is_hidden) in enumerate(cases):
        message = by_index.get(index)
        if message is not None:
            got = str(message.get("got", ""))
            if message.get("status") == "returned":
                status = _compare(got, example.output)
            else:
                status = "error"
            outcome.results.append(
                ExampleResult(
                    example.input, example.output, _shorten(got), status, is_hidden
                )
            )
        elif timed_out and not hung_reported:
            hung_reported = True
            outcome.results.append(
                ExampleResult(
                    example.input,
                    example.output,
                    f"no answer within {timeout:g}s (infinite loop?)",
                    "timeout",
                    is_hidden,
                )
            )
        else:
            outcome.results.append(
                ExampleResult(
                    example.input,
                    example.output,
                    "not run" if timed_out else "grader crashed",
                    "skipped" if timed_out else "error",
                    is_hidden,
                )
            )

    if not messages and not timed_out:
        detail = stderr.splitlines()[-1] if stderr else ""
        outcome.import_error = "the solution process exited unexpectedly" + (
            f": {detail}" if detail else ""
        )
    return outcome
