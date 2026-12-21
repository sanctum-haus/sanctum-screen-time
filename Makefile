.PHONY: test test-cov mutmut prepush install-dev check

PYTHON ?= $(if $(wildcard .venv-test/bin/python),.venv-test/bin/python,python3)

# Hermetic suite (no live Firewalla / :1984).
test:
	$(PYTHON) -m pytest -q

# Coverage gate on pure enforcement modules (fails under 90%).
test-cov:
	$(PYTHON) -m pytest -q \
		--cov=holds --cov=budgets \
		--cov-report=term-missing \
		--cov-fail-under=90 \
		tests/test_holds.py tests/test_budgets.py

# Mutation testing on holds.py + budgets.py (config in setup.cfg [mutmut]).
MIN_KILL_PCT ?= 65
mutmut:
	$(PYTHON) -m mutmut run 2>&1 | tee /tmp/mutmut-run.log
	$(PYTHON) scripts/mutmut_gate.py /tmp/mutmut-run.log $(MIN_KILL_PCT)

# Pre-push verification gate. Set MUTMUT=1 for full release mutation testing.
prepush: test test-cov
	@if [ "$${MUTMUT:-0}" = "1" ]; then $(MAKE) mutmut; fi

# Validate example configuration via the standalone CLI.
check:
	$(PYTHON) cli.py --config-dir /tmp/sanctum-screen-time-check --init --check && rm -rf /tmp/sanctum-screen-time-check

install-dev:
	python3 -m venv .venv-test
	.venv-test/bin/python -m pip install -r requirements-dev.txt
	.venv-test/bin/python -m pip install --no-deps -e .
