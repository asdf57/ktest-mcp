# AGENTS.md

These are the rules of the owner for work on ktest-mcp. Obey all of them. If a rule and a request do
not agree, ask the owner.

ktest-mcp follows the rules in the AGENTS.md of ktest (https://github.com/asdf57/ktest). The sections
below are copies of the rules that apply here, with one added rule.

## 1. Scope

- ktest-mcp is a consumer of ktest-api, as ktest is. It is not a part of ktest-api.
- ktest-mcp uses only the public API of ktest-api: `import ktest_api` and `from ktest_api import X`.
  Do not import a module or a name with a leading underscore. `tests/test_imports.py` fails if
  `src/ktest_mcp` does.
- If ktest-mcp needs a name that ktest-api does not export, change ktest-api first.
- Keep ktest-mcp lean. Add a tool only when an agent needs it now.
- If a part looks like it does something but has no real effect, remove it.
- Follow the style of Go: no hidden control flow, simple constructs, code that states its intent.

## 2. Code quality

- All Python code must pass ty (types), ruff check and pylint (lint), and ruff format (format), with
  a line length of 120. Do not use other tools for these jobs (yapf, black, flake8).
- pylint does only the checks that ruff and ty do not have, for example cyclic-import, duplicate-code
  and attribute-defined-outside-init. The list is in `pyproject.toml`.
- ruff check sorts the imports (I001). Fix the order with `ruff check --fix --select I001`.
- Run `make test` after each change. It runs these tools and the unit tests with coverage. It
  must exit with 0.
- Write the unit tests for pytest. pytest runs them in parallel (pytest-xdist), so a unit test must
  not depend on another unit test or on the order.
- Do not import the test code of ktest-api. Put the fakes of a test in `tests/`.
- Fix a ruff or pylint finding. Do not disable a check broadly. A `# noqa: CODE` on one line must
  tell the reason.
- Read raw data (Kubernetes objects, command output, inventory vars) with `.get()`, not with `[]`
  chains. Check the result.
- Do not define a function inside a function. Put it at module level, and pass the values that it
  needs as arguments. A one-line lambda is permitted.
- Look for code smells in each change: repeated code, and shell commands that ktest-api already does.

## 3. Writing style

Use simple technical English (ASD-STE100 style) for the README, the docs in docs/, docstrings, code comments, log lines,
commit messages and replies.

- Write short sentences: instructions 20 words or fewer, descriptions 25 words or fewer.
- Use the active voice and the simple present tense.
- Write one instruction in each sentence.
- Use one word for one meaning, and the same word for the same thing.
- Write the articles ("the", "a").
- Do not use idioms, humor or filler words.

## 4. Git

- Commit each finished change, then push it to `origin` without asking.
- Do not add a Claude co-author line or other attribution to commits or pull requests.
- Do not commit private files: guard scripts, lab data, credentials.
- Get approval from the owner before you make a release tag.

## 5. Working method

- Ask the owner when a decision is theirs. Make the other decisions yourself, and tell the owner
  what you decided.
- Report results exactly. If a test fails, give the output. If you skip a step, say so.
