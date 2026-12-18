"""Runs a student's solution in a separate process.

Usage: python _runner.py <solution.py>   (example calls as JSON on stdin)

Only the repr of each return value is reported; comparing it with the
expected value happens in the parent process, out of the student's reach.

Kept standard-library only and free of package imports, because it runs as a
plain script in an isolated interpreter. Each result is printed on its own
line, prefixed with MARKER, as soon as it is known, so a parent that kills us
on timeout still sees which examples finished.
"""

import ast
import contextlib
import importlib.util
import io
import json
import os
import sys

MARKER = "@@EXAMSHELL-RESULT@@"


def _short_repr(value: object, limit: int = 1_000_000) -> str:
    try:
        text = repr(value)
    except Exception as exc:  # a broken __repr__ must not crash grading
        text = f"<unrepresentable: {type(exc).__name__}>"
    return text if len(text) <= limit else text[:limit] + "..."


def _emit(stream, payload: dict) -> None:
    stream.write(MARKER + json.dumps(payload) + "\n")
    stream.flush()


def main() -> int:
    out = sys.stdout
    solution_path = sys.argv[1]
    examples = json.loads(sys.stdin.read())
    sys.stdin = io.StringIO("")  # input() in student code gets EOF at once

    sys.path.insert(0, os.path.dirname(os.path.abspath(solution_path)))
    sys.setrecursionlimit(10000)
    captured = io.StringIO()

    module_name = os.path.splitext(os.path.basename(solution_path))[0]
    try:
        with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(
            captured
        ):
            spec = importlib.util.spec_from_file_location(
                module_name, solution_path
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
    except BaseException as exc:
        _emit(out, {"import_error": f"{type(exc).__name__}: {exc}"})
        return 0

    for index, example in enumerate(examples):
        # The expected value never enters this process: the parent compares.
        payload = {"index": index}
        try:
            expression = ast.parse(example, mode="eval").body
            name = expression.func.id
            function = getattr(module, name, None)
            if not callable(function):
                raise NameError(f"function {name!r} is not defined")
            arguments = [ast.literal_eval(arg) for arg in expression.args]
            keyword_arguments = {
                keyword.arg: ast.literal_eval(keyword.value)
                for keyword in expression.keywords
            }
            with contextlib.redirect_stdout(
                captured
            ), contextlib.redirect_stderr(captured):
                result = function(*arguments, **keyword_arguments)
            payload.update(status="returned", got=_short_repr(result))
        except BaseException as exc:  # SystemExit, KeyboardInterrupt too
            payload.update(status="error", got=f"{type(exc).__name__}: {exc}")
        _emit(out, payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
