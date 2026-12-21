# ktest-mcp: `make test` runs ty (types), ruff check and pylint (lint), ruff format (format), and the unit
# tests with coverage. pytest runs the tests in parallel (pytest-xdist): a test must not depend on another.
PYTHON := uv run --python 3.12 python
TY := uv run --python 3.12 ty
PY_SRC := src tests
PY_PATH := src:tests

.PHONY: test typecheck lint fmt redteam

test: typecheck lint
	$(PYTHON) -m coverage erase
	$(PYTHON) -m coverage run -m pytest -q -n auto
	$(PYTHON) -m coverage combine -q
	$(PYTHON) -m coverage report

typecheck:
	$(TY) check

# ruff check, pylint, and ruff format in check mode. pylint does only the checks that ruff and ty do not have
# (pyproject.toml). `make fmt` formats the code.
lint:
	$(PYTHON) -m ruff check $(PY_SRC)
	PYTHONPATH=$(PY_PATH) $(PYTHON) -m pylint $(PY_SRC)
	$(PYTHON) -m ruff format --check $(PY_SRC)

fmt:
	$(PYTHON) -m ruff format $(PY_SRC)

# The red-team attacks against a real cluster, through the server of the profile read (not in `make test`).
# Set KTEST_REDTEAM_INVENTORY and KTEST_REDTEAM_KUBECONFIG first. See "Red-team tests" in docs/hardening.md.
redteam:
	$(PYTHON) -m pytest -v -p no:cacheprovider tests/integration/test_redteam_live.py
