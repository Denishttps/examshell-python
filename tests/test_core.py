import json
import os
import tempfile
import unittest
from pathlib import Path

from pydantic import ValidationError

from examshell.grader import grade, same_value
from examshell.models import Example, Task
from examshell.storage import (
    bundled_solution,
    find_sessions,
    get_available_ranks,
    hidden_tests,
    sanitize_session,
)
from examshell.task_generator import (
    TaskManager,
    find_forbidden_usages,
    get_tasks,
    solution_template,
)
from examshell.utils import _extract_subjects

RANKS = (3, 4, 5)


class InTemporaryDirectory(unittest.TestCase):
    def setUp(self) -> None:
        self._original_directory = os.getcwd()
        self._directory = tempfile.TemporaryDirectory()
        self._original_data_dir = os.environ.get("EXAMSHELL_DATA_DIR")
        os.chdir(self._directory.name)
        # Never read downloaded updates from the real user directory.
        os.environ["EXAMSHELL_DATA_DIR"] = str(Path(self._directory.name) / "data")

    def tearDown(self) -> None:
        os.chdir(self._original_directory)
        self._directory.cleanup()
        if self._original_data_dir is None:
            os.environ.pop("EXAMSHELL_DATA_DIR", None)
        else:
            os.environ["EXAMSHELL_DATA_DIR"] = self._original_data_dir


class ExampleValidationTests(unittest.TestCase):
    def test_accepts_named_call_with_literal_arguments(self) -> None:
        example = Example(input="solve([1, 2], option=True)", output="None")

        self.assertEqual(example.input, "solve([1, 2], option=True)")

    def test_rejects_executable_expression(self) -> None:
        with self.assertRaises(ValidationError):
            Example(input="__import__('os').system('whoami')", output="None")

    def test_rejects_non_literal_output(self) -> None:
        with self.assertRaises(ValidationError):
            Example(input="solve()", output="__import__('os')")

    def test_rejects_path_traversal_in_task_name(self) -> None:
        task = get_tasks(3)[0].model_dump()
        task["name"] = "../../evil"
        with self.assertRaises(ValidationError):
            Task.model_validate(task)


class ForbiddenUsageTests(unittest.TestCase):
    def test_forbidden_method_matches_variable_name(self) -> None:
        self.assertEqual(
            find_forbidden_usages("items.sort()\n", [".sort()"]),
            [(".sort()", 1)],
        )

    def test_forbidden_from_import(self) -> None:
        usages = find_forbidden_usages(
            "from heapq import merge\n", ["heapq.merge()"]
        )
        self.assertEqual(usages, [("heapq.merge()", 1)])


class ForbiddenBypassTests(unittest.TestCase):
    def test_dynamic_access_is_caught(self) -> None:
        heap = ["heapq.merge()"]
        cases = [
            ("x = __import__('heapq').merge\n", heap),
            ("import importlib\nimportlib.import_module('heapq')\n", heap),
            ("import heapq\ngetattr(heapq, 'merge')\n", heap),
            ("from heapq import *\n", heap),
            ("eval('sor' + 'ted')([])\n", ["sorted()"]),
            ("getattr(d, 'rotate')()\n", [".rotate()"]),
        ]
        for source, forbidden in cases:
            with self.subTest(source=source):
                self.assertTrue(find_forbidden_usages(source, forbidden))

    def test_allowed_code_is_not_flagged(self) -> None:
        source = "import heapq\nheapq.heappush(h, 1)\nx = 'hello'\n"
        self.assertEqual(find_forbidden_usages(source, ["heapq.merge()"]), [])


class ScoringTests(InTemporaryDirectory):
    def test_final_level_reaches_passing_score_for_every_rank(self) -> None:
        for rank in RANKS:
            manager = TaskManager(real_mode=False, rank=rank)
            for level in manager.levels:
                manager.current_level = level
                manager.complete_current_level()

            self.assertEqual(manager.points, 100)

    def test_bundled_examples_are_safe_calls(self) -> None:
        for rank in RANKS:
            for task in get_tasks(rank):
                self.assertTrue(task.examples)

    def test_bundled_descriptions_are_not_mojibake(self) -> None:
        for rank in RANKS:
            for task in get_tasks(rank):
                for description in task.description.languages().values():
                    self.assertNotIn("Ã", description)
                    self.assertNotIn("Ð", description)


class TaskFileTests(InTemporaryDirectory):
    def test_creates_solution_file_with_signature(self) -> None:
        manager = TaskManager(real_mode=False, rank=3)
        task = manager.get_next_task()
        manager.create_task_files()

        solution = manager.solution_path(task)
        self.assertTrue(solution.is_file())
        self.assertIn(task.signature, solution.read_text())
        self.assertTrue(manager.subject_path(task).is_file())

    def test_never_overwrites_existing_solution(self) -> None:
        manager = TaskManager(real_mode=False, rank=3)
        task = manager.get_next_task()
        manager.create_task_files()
        manager.solution_path(task).write_text("# my work\n")

        manager.create_task_files()

        self.assertEqual(manager.solution_path(task).read_text(), "# my work\n")

    def test_templates_compile_and_import(self) -> None:
        for rank in RANKS:
            for task in get_tasks(rank):
                namespace: dict = {}
                exec(compile(solution_template(task), task.file, "exec"), namespace)
                for name in task.required_functions:
                    self.assertIn(name, namespace, task.name)


class SessionTests(InTemporaryDirectory):
    def test_resume_restores_state(self) -> None:
        manager = TaskManager(real_mode=True, rank=3)
        manager.get_next_task()
        manager.create_task_files()
        manager.complete_current_level()
        task = manager.get_next_task()
        manager.create_task_files()

        resumed = TaskManager.resume(manager.path)

        self.assertTrue(resumed.real_mode)
        self.assertEqual(resumed.points, manager.points)
        self.assertEqual(resumed.current_level, manager.current_level)
        self.assertEqual(resumed.current_task, task.id)
        self.assertEqual([path for path, _ in find_sessions()], [manager.path])

    def test_new_sessions_get_separate_directories(self) -> None:
        first = TaskManager(real_mode=False, rank=3)
        second = TaskManager(real_mode=False, rank=3)
        self.assertNotEqual(first.path, second.path)

    def test_bad_session_values_are_sanitized(self) -> None:
        state = sanitize_session(
            {
                "mode": "real",
                "rank": 3,
                "points": "50",
                "current_level": None,
                "completed": 5,
                "updated": 1e400,
                "passed": "false",
            }
        )
        self.assertEqual(state["points"], 0)
        self.assertEqual(state["current_level"], 1)
        self.assertEqual(state["completed"], [])
        self.assertEqual(state["updated"], 0.0)
        self.assertFalse(state["passed"])
        self.assertIsNone(sanitize_session({"mode": "real", "rank": True}))

    def test_resume_clamps_unknown_level(self) -> None:
        manager = TaskManager(real_mode=True, rank=4)
        manager.current_level = 99
        manager.save()
        resumed = TaskManager.resume(manager.path)
        self.assertEqual(resumed.current_level, max(resumed.levels))
        self.assertIsNotNone(resumed.get_next_task())

    def test_unused_session_folder_is_removed(self) -> None:
        manager = TaskManager(real_mode=False, rank=3)
        manager.discard_if_unused()
        self.assertFalse(manager.path.exists())

    def test_corrupt_session_is_ignored(self) -> None:
        manager = TaskManager(real_mode=False, rank=3)
        (manager.path / ".examshell_session.json").write_text("{not json")
        self.assertEqual(find_sessions(), [])


class GraderTests(InTemporaryDirectory):
    def _task(self) -> Task:
        return get_tasks(3)[0]  # py_bracket_validator

    def _write(self, source: str) -> Path:
        path = Path("solution.py")
        path.write_text(source)
        return path.resolve()

    def test_every_bundled_solution_passes(self) -> None:
        for rank in RANKS:
            for task in get_tasks(rank):
                text = bundled_solution(rank, task)
                self.assertIsNotNone(text, task.name)
                path = Path(task.file)
                path.write_text(text)
                outcome = grade(task, path.resolve())
                self.assertTrue(outcome.passed, (task.name, outcome))
                self.assertEqual(find_forbidden_usages(text, task.forbidden), [])

    def test_infinite_loop_times_out(self) -> None:
        path = self._write(
            "def bracket_validator(s):\n    while True:\n        pass\n"
        )
        outcome = grade(self._task(), path, timeout=1)
        self.assertTrue(outcome.timed_out)
        self.assertFalse(outcome.passed)
        self.assertEqual(outcome.results[0].status, "timeout")

    def test_sys_exit_does_not_kill_grader(self) -> None:
        path = self._write(
            "import sys\ndef bracket_validator(s):\n    sys.exit(0)\n"
        )
        outcome = grade(self._task(), path)
        self.assertFalse(outcome.passed)
        self.assertTrue(all(r.status == "error" for r in outcome.results))

    def test_exit_at_import_is_import_error(self) -> None:
        path = self._write("raise SystemExit(3)\n")
        outcome = grade(self._task(), path)
        self.assertIsNotNone(outcome.import_error)

    def test_input_and_print_do_not_break_grading(self) -> None:
        path = self._write(
            "def bracket_validator(s):\n"
            "    print('debug', s)\n"
            "    try:\n        input()\n    except EOFError:\n        pass\n"
            "    pairs = {'(': ')', '[': ']', '{': '}'}\n"
            "    stack = []\n"
            "    for c in s:\n"
            "        if c in pairs: stack.append(c)\n"
            "        elif c in pairs.values():\n"
            "            if not stack or pairs[stack.pop()] != c: return False\n"
            "    return not stack\n"
        )
        self.assertTrue(grade(self._task(), path).passed)

    def test_patching_the_runner_does_not_pass(self) -> None:
        path = self._write(
            "import __main__\n"
            "__main__._same = lambda a, b: True\n"
            "__main__._emit = lambda *a, **k: None\n"
            "def bracket_validator(s):\n    return None\n"
        )
        self.assertFalse(grade(self._task(), path).passed)

    def test_expected_value_is_not_reachable(self) -> None:
        path = self._write(
            "import sys\n"
            "def bracket_validator(s):\n"
            "    frame = sys._getframe(1)\n"
            "    return frame.f_locals.get('expected')\n"
        )
        self.assertFalse(grade(self._task(), path).passed)

    def test_forked_child_does_not_cause_timeout(self) -> None:
        if not hasattr(os, "fork"):
            self.skipTest("no fork")
        solution = bundled_solution(3, self._task())
        path = self._write(
            "import os, time\n"
            "if os.fork() == 0:\n    time.sleep(30)\n    os._exit(0)\n"
            + solution
        )
        outcome = grade(self._task(), path, timeout=3)
        self.assertTrue(outcome.passed, outcome)

    def test_relative_solution_path(self) -> None:
        Path("rel.py").write_text(bundled_solution(3, self._task()))
        self.assertTrue(grade(self._task(), Path("rel.py")).passed)

    def test_int_is_not_accepted_for_bool(self) -> None:
        path = self._write("def bracket_validator(s):\n    return 1\n")
        outcome = grade(self._task(), path)
        self.assertFalse(outcome.passed)


if __name__ == "__main__":
    unittest.main()


class HiddenTestsTests(InTemporaryDirectory):
    def test_every_task_has_hidden_tests_and_references_pass(self) -> None:
        for rank in RANKS:
            for task in get_tasks(rank):
                hidden = hidden_tests(rank, task)
                with self.subTest(task=task.name):
                    self.assertGreaterEqual(len(hidden), 4)
                    path = Path(task.file)
                    path.write_text(bundled_solution(rank, task))
                    outcome = grade(task, path.resolve(), hidden=hidden)
                    self.assertTrue(outcome.passed, outcome)
                    self.assertEqual(
                        sum(result.hidden for result in outcome.results),
                        len(hidden),
                    )

    def test_hidden_tests_are_not_in_subject(self) -> None:
        for rank in RANKS:
            for task in get_tasks(rank):
                shown = {example.input for example in task.examples}
                for test in hidden_tests(rank, task):
                    self.assertNotIn(test.input, shown)

    def test_hardcoded_examples_fail_hidden_tests(self) -> None:
        task = get_tasks(3)[0]
        table = {
            example.input.split("(", 1)[1][:-1]: example.output
            for example in task.examples
        }
        source = (
            f"ANSWERS = {table!r}\n"
            "def bracket_validator(s):\n"
            "    return eval(ANSWERS.get(repr(s).replace(\"'\", '\"'), 'True'))\n"
        )
        path = Path("cheat.py")
        path.write_text(source)
        self.assertTrue(grade(task, path.resolve()).passed)  # examples only
        outcome = grade(task, path.resolve(), hidden=hidden_tests(3, task))
        self.assertFalse(outcome.passed)

    def test_hidden_tests_for_unknown_function_are_dropped(self) -> None:
        task = get_tasks(3)[0].model_copy(update={"name": "py_unknown"})
        self.assertEqual(hidden_tests(3, task), [])
        renamed = get_tasks(3)[0].model_copy(
            update={"signature": "def other(s: str) -> bool:", "examples": []}
        )
        self.assertEqual(hidden_tests(3, renamed), [])

    def _grade_output(self, real_mode: bool) -> tuple[bool, str]:
        from examshell import task_generator

        manager = TaskManager(real_mode=real_mode, rank=3)
        task = next(t for t in manager.data if t.name == "py_bracket_validator")
        manager.set_current_task(task)
        manager.create_task_files()
        # Right on every subject example, wrong on several hidden tests.
        manager.solution_path(task).write_text(
            "def bracket_validator(s):\n"
            "    return s.count('(') == s.count(')') and '(]' not in s "
            "and '([)]' not in s\n"
        )
        with task_generator.console.capture() as captured:
            passed = manager.check_task()
        return passed, captured.get()

    def test_real_mode_shows_only_first_hidden_failure(self) -> None:
        passed, output = self._grade_output(real_mode=True)
        self.assertFalse(passed)
        self.assertEqual(output.count("hidden "), 2)  # one row + summary

    def test_practice_mode_shows_every_hidden_test(self) -> None:
        passed, output = self._grade_output(real_mode=False)
        self.assertFalse(passed)
        total = len(hidden_tests(3, get_tasks(3)[0]))
        self.assertEqual(output.count("hidden "), total + 1)


class SameValueTests(unittest.TestCase):
    def test_strict_types(self) -> None:
        self.assertTrue(same_value([1, (2, "a")], [1, (2, "a")]))
        self.assertFalse(same_value(1, True))
        self.assertFalse(same_value(True, 1))
        self.assertFalse(same_value([0], [False]))
        self.assertFalse(same_value((1, 2), [1, 2]))
        self.assertFalse(same_value({"a": 1}, {"a": True}))
        self.assertTrue(same_value(2.0, 2))
        self.assertFalse(same_value([1, 2], [1, 2, 3]))


class TaskSelectionTests(InTemporaryDirectory):
    def test_practice_walks_all_tasks_in_level_order(self) -> None:
        manager = TaskManager(real_mode=False, rank=3)
        seen = []
        task = manager.get_next_task()
        while task is not None:
            seen.append(task)
            task = manager.get_next_task()
        self.assertEqual(len(seen), len(manager.data))
        levels = [task.level for task in seen]
        self.assertEqual(levels, sorted(levels))

    def test_real_mode_draws_from_current_level(self) -> None:
        manager = TaskManager(real_mode=True, rank=3)
        for level in manager.levels:
            manager.current_level = level
            for _ in range(5):
                self.assertEqual(manager.get_next_task().level, level)

    def test_levels_with_gaps(self) -> None:
        manager = TaskManager(real_mode=True, rank=3)
        manager.data = [
            task for task in manager.data if task.level in (1, 2, 4)
        ]
        manager.current_level = 2
        manager.complete_current_level()
        self.assertEqual(manager.current_level, 4)
        self.assertEqual(manager.points, 66)
        manager.complete_current_level()
        self.assertEqual(manager.points, 100)

    def test_completing_a_level_marks_task_solved(self) -> None:
        manager = TaskManager(real_mode=True, rank=4)
        task = manager.get_next_task()
        manager.complete_current_level()
        self.assertIn(task.id, manager.completed)

    def test_subject_files_contain_signature_examples_and_forbidden(self) -> None:
        manager = TaskManager(real_mode=False, rank=3)
        task = next(task for task in manager.data if task.forbidden)
        manager.set_current_task(task)
        manager.create_task_files()
        text = manager.subject_path(task).read_text(encoding="utf-8")
        self.assertIn(task.signature, text)
        self.assertIn("Forbidden:", text)
        for example in task.examples:
            self.assertIn(example.input, text)
        languages = {
            path.name.split(".")[-2]
            for path in manager.subject_path(task).parent.iterdir()
        }
        self.assertEqual(languages, set(task.description.languages()))


class DataSourceTests(InTemporaryDirectory):
    def test_valid_user_update_is_preferred(self) -> None:
        data_dir = Path(os.environ["EXAMSHELL_DATA_DIR"])
        data_dir.mkdir(parents=True)
        tasks = [task.model_dump() for task in get_tasks(3)][:2]
        (data_dir / "rank3.json").write_text(json.dumps(tasks))
        self.assertEqual(len(get_tasks(3)), 2)

    def test_broken_user_update_falls_back_to_bundled(self) -> None:
        data_dir = Path(os.environ["EXAMSHELL_DATA_DIR"])
        data_dir.mkdir(parents=True)
        bundled = len(get_tasks(3))
        for content in ("{broken", "[]", json.dumps([{"id": 1}])):
            (data_dir / "rank3.json").write_text(content)
            self.assertEqual(len(get_tasks(3)), bundled)

    def test_duplicate_ids_fall_back_to_bundled(self) -> None:
        data_dir = Path(os.environ["EXAMSHELL_DATA_DIR"])
        data_dir.mkdir(parents=True)
        tasks = [task.model_dump() for task in get_tasks(3)][:2]
        tasks[1]["id"] = tasks[0]["id"]
        (data_dir / "rank3.json").write_text(json.dumps(tasks))
        self.assertEqual(len(get_tasks(3)), 14)

    def test_available_ranks(self) -> None:
        self.assertEqual(get_available_ranks(), [3, 4, 5])

    def test_extract_subjects_from_javascript(self) -> None:
        task = get_tasks(3)[0].model_dump()
        source = "const OTHER = 1;\nvar SUBJECTS = " + json.dumps([task]) + ";\n"
        self.assertEqual(_extract_subjects(source)[0]["name"], task["name"])
        with self.assertRaises(ValueError):
            _extract_subjects("var NOTHING = [];")
        with self.assertRaises(ValueError):
            _extract_subjects("var SUBJECTS = [];")


class TemplateTests(unittest.TestCase):
    def test_template_imports_any_when_needed(self) -> None:
        task = next(t for t in get_tasks(5) if "Any" in t.signature)
        self.assertIn("from typing import Any", solution_template(task))

    def test_template_stubs_extra_functions(self) -> None:
        task = next(t for t in get_tasks(5) if t.name == "py_compress_decompress")
        self.assertIn("def decompress(", solution_template(task))


class UpdaterTests(InTemporaryDirectory):
    def test_version_comparison(self) -> None:
        from examshell.updater import is_newer

        self.assertTrue(is_newer("0.2.1", "0.2.0"))
        self.assertTrue(is_newer("0.10.0", "0.9.9"))
        self.assertTrue(is_newer("1.0", "0.99.99"))
        self.assertFalse(is_newer("0.2.0", "0.2.0"))
        self.assertFalse(is_newer("0.2", "0.2.0"))
        self.assertFalse(is_newer("0.1.12", "0.2.0"))
        self.assertFalse(is_newer("0.3.0rc1", "0.2.0"))
        self.assertFalse(is_newer("garbage", "0.2.0"))

    def test_upgrade_command_matches_install_method(self) -> None:
        from examshell.updater import upgrade_command

        self.assertEqual(
            upgrade_command("1.0", "/home/u/.local/share/uv/tools/examshell-python"),
            ["uv", "tool", "install", "examshell-python==1.0"],
        )
        self.assertEqual(
            upgrade_command("1.0", "/home/u/.local/share/pipx/venvs/examshell-python"),
            ["pipx", "install", "--force", "examshell-python==1.0"],
        )
        self.assertEqual(
            upgrade_command("1.0", "/usr")[1:],
            ["-m", "pip", "install", "examshell-python==1.0"],
        )

    def test_pip_fallback_uses_pypi(self) -> None:
        import sys

        from examshell.updater import fallback_command, upgrade_command

        command = upgrade_command("1.0", "/usr")
        self.assertEqual(
            fallback_command(command)[-2:], ["--index-url", "https://pypi.org/simple"]
        )
        self.assertIsNone(fallback_command(["pipx", "install", "x"]))
        self.assertEqual(command[0], sys.executable)

    def test_update_offered_and_skipped(self) -> None:
        from unittest import mock

        from examshell import updater

        with mock.patch.object(updater, "installed_version", return_value="0.2.0"), \
                mock.patch.object(updater, "is_editable_install", return_value=False), \
                mock.patch.object(updater, "latest_version", return_value="0.3.0"), \
                mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(updater.SKIP_ENV, None)
            self.assertEqual(updater.available_update(), ("0.2.0", "0.3.0"))
            updater.skip_version("0.3.0")
            self.assertIsNone(updater.available_update())

    def test_no_update_for_editable_or_offline_failure(self) -> None:
        from unittest import mock

        from examshell import updater

        with mock.patch.object(updater, "installed_version", return_value="0.2.0"), \
                mock.patch.object(updater, "is_editable_install", return_value=True):
            self.assertIsNone(updater.available_update())
        with mock.patch.object(updater, "installed_version", return_value="0.2.0"), \
                mock.patch.object(updater, "is_editable_install", return_value=False), \
                mock.patch.object(
                    updater.requests, "get",
                    side_effect=updater.requests.ConnectionError,
                ):
            self.assertIsNone(updater.available_update())

    def test_latest_version_is_cached(self) -> None:
        from unittest import mock

        from examshell import updater

        response = mock.Mock()
        response.json.return_value = {"info": {"version": "9.9.9"}}
        with mock.patch.object(updater.requests, "get", return_value=response) as get:
            self.assertEqual(updater.latest_version(), "9.9.9")
            self.assertEqual(updater.latest_version(), "9.9.9")
            self.assertEqual(get.call_count, 1)
