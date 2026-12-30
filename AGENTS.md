# Working in this checkout

`uv sync --locked` creates the environment. [CONTRIBUTING.md](CONTRIBUTING.md) has the checks to run before a change is submitted.

- Quote every wildcard passed to a command: `grep -rn redact '--include=*.py' .` or `git ls-files 'tests/*docker*'`. zsh stops with "no matches found" when an unquoted one matches no file.
- Search tracked source with `git grep -n PATTERN -- '*.py'`. It skips `.venv` and build output, which recursive grep reads. Use grep or find when untracked files matter.
- Import the project with `.venv/bin/python`, not `python3`. Adding `src` to `sys.path` does not install the dependencies.
- macOS has no `timeout` command. For a deadline use `subprocess.run(..., timeout=10)` in Python.
- List test files with `git ls-files 'tests/*'` before naming one. Do not guess a path.
