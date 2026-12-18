# examshell-python

Interactive terminal shell for practising 42-style Python exam tasks. Simulates the real exam environment — timed pressure, blind grading, sequential levels — or lets you work through exercises freely in practice mode.

## Features

- **Two modes** — Real (exam simulation) and Practice (free training)
- **Automatic grading** — `grademe` runs your solution against the subject's examples and hidden tests and shows a results table
- **Multi-language task descriptions** — each task is described in EN, DE, FR, ES, IT, RU, TR, ZH, AR
- **28 tasks in ranks 03–05** — from easy warm-ups to hard algorithmic challenges
- **Reference solutions** — viewable in practice mode only
- **Resumable sessions** — come back to an exam or practice session later
- **Clean terminal UI** — built with [Rich](https://github.com/Textualize/rich)

## Installation

Requires Python 3.10+.

```bash
pip install examshell-python
```

To update later:

```bash
pip install -U examshell-python        # or: pipx upgrade / uv tool upgrade examshell-python
```

examshell also checks PyPI at startup (at most every 6 hours) and, when a new
version is out, offers to update itself: **y** updates and restarts, **n**
asks again next time, **s** skips that version. It uses the right command for
pip, pipx or `uv tool` installs and never updates a development checkout.
Disable the check with `--no-update-check` (or `--offline`, or the
`EXAMSHELL_NO_UPDATE_CHECK=1` environment variable).

Or install from source:

```bash
git clone <repo-url>
cd examshell-python
pip install .
```

## Usage

```bash
examshell42            # check the exam sites for task updates, then start
examshell42 --offline  # no network: no task or version update checks
examshell42 --no-update-check  # only skip the version check
examshell42 --version
```

If saved sessions exist in the current directory, examshell first offers to
**resume the last session**, open another saved one, or start a new one.
Otherwise you choose an exam rank, then a mode:

```
╭─ Choose your Exam mode ─╮
│ Real mode       (1)     │
│ Practice mode   (2)     │
│ Best solutions  (3)     │
│ Back            (b)     │
╰─────────────────────────╯
```

At startup, examshell tries to refresh ranks 03, 04 and 05 from the exam sites
and stores valid task data in `~/.local/share/examshell/` (or
`$XDG_DATA_HOME/examshell`, or `$EXAMSHELL_DATA_DIR`). If an update fails, the
bundled task files are used and the application continues offline.

### Sessions

Every session lives in its own folder (`exam42/`, `exam42-1/`, ...) and its
progress is saved in `.examshell_session.json` after every step. When you
`finish` (or press Ctrl+C / Ctrl+D), you can later **return to that session** or
**start a new one** — both right away from the "What next?" menu and the next
time you run `examshell42` from the same directory. A passed exam is not offered
for resuming.

### Real mode

Simulates the actual exam. Tasks are drawn randomly per level. Progress is
distributed across the available levels; completing the final level reaches 100.
Reference solutions are **not** available in this mode.

| Command    | Description                           |
|------------|---------------------------------------|
| `grademe`  | Check your solution                   |
| `subject`  | Show the task description             |
| `status`   | Show current task info again          |
| `finish`   | Leave the exam (saved, can be resumed)|

### Practice mode

Work through all tasks in any order, retry freely, no score pressure.

| Command       | Description                                   |
|---------------|-----------------------------------------------|
| `grademe`     | Check your solution                           |
| `subject`     | Show the task description                     |
| `solution`    | Show the reference solution (asks first if the task is unsolved) and save a copy to `solutions/` |
| `list`        | Show all tasks, with solved ones marked       |
| `choose [N]`  | Pick a task by number                         |
| `next`/`skip` | Move to the next task                         |
| `prev`        | Move to the previous task                     |
| `status`      | Show current task info again                  |
| `finish`      | Leave practice (saved, can be resumed)        |

### Best solutions

Saves the reference solutions of a whole rank into
`exam42_solutions/rankNN/<task>/<file>` without overwriting existing files.
Solutions are bundled with the package; for tasks added later by an update they
are fetched from the public
[examshell-solutions](https://github.com/Denishttps/examshell-solutions)
repository.

## How it works

When a session starts, examshell creates a working directory with:

```
exam42/
├── .examshell_session.json      ← saved progress
├── subjects/
│   └── <task_name>/
│       ├── <task_name>.en.txt   ← description + signature + examples
│       ├── <task_name>.de.txt   (also fr, es, it, ru, tr, zh, ar)
│       └── ...
└── rendu/
    └── <task_name>/
        └── <task_name>.py       ← created for you with the function signature
```

Write your solution in `rendu/<task_name>/<task_name>.py` (the file is created
with the required signature; it is never overwritten), then run `grademe`.
Your code runs in a separate Python process with a 10 second time limit, so an
infinite loop, `sys.exit()` or `input()` cannot freeze or kill the shell. Each
example is called with literal arguments and the result is compared with the
expected value (`1` is not accepted where `True` is expected). Forbidden
functions listed in the subject are rejected before running.

Besides the examples from the subject, every task has **hidden tests**
(edge cases such as empty input, negative numbers or no possible answer),
so hard-coding the examples does not pass. Practice mode shows every hidden
test; real mode, like the exam, shows only the first one that fails.

## Tasks

| Rank | Levels | Tasks |
|------|--------|-------|
| 03   | 6      | 14 (`py_bracket_validator`, `py_cryptic_sorter`, ... `py_whisper_cipher`) |
| 04   | 4      | 7 (`py_array_rotation_detector`, ... `py_sliding_window_maximum`) |
| 05   | 3      | 7 (`py_compress_decompress`, ... `py_word_ladder`) |

## Dependencies

- [`pyjsparser`](https://pypi.org/project/pyjsparser/) ≥ 2.7.1 — parse downloaded task data
- [`pydantic`](https://docs.pydantic.dev/) ≥ 2.0 — task data models
- [`rich`](https://github.com/Textualize/rich) ≥ 13.0 — terminal UI
- [`requests`](https://requests.readthedocs.io/) ≥ 2.0 — download task data

## Project structure

```
src/examshell/
├── main.py           # CLI entry point, menus, real/practice/solutions modes
├── task_generator.py # TaskManager: task selection, files, scoring, sessions
├── grader.py         # runs a solution in a subprocess with a time limit
├── _runner.py        # the script executed in that subprocess
├── storage.py        # task data locations, session save/load
├── solutions.py      # reference solutions (bundled, remote fallback)
├── models.py         # Pydantic models (Task, Description, Example)
├── utils.py          # downloading task data from the exam sites
└── data/
    ├── rank3.json, rank4.json, rank5.json   # bundled task definitions
    ├── solutions/rankN/<task>.py            # bundled reference solutions
    └── tests/rankN.json                     # hidden tests per task
```

Run the tests with `python -m unittest`.

## License

MIT
