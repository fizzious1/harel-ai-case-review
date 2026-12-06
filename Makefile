.DEFAULT_GOAL := help

PYTHON ?= python3
VENV_PY := .venv/bin/python
PRIMARY ?= luna
VERIFIER ?= sol
BUDGET ?= 3
PACKETS_DIR ?= generated
ENV_FILE ?= .env
OPEN ?= 1
PRINT_REPORT := "$(VENV_PY)" scripts/report_pdf.py $(if $(filter 1,$(OPEN)),--open-html,)

.PHONY: help install lint test packets run e2e check-live-keys

help:
	@echo "make install  Install the Python packages and Chromium for PDF reports"
	@echo "make test     Run the offline test suite"
	@echo "make lint     Check Python lint and formatting"
	@echo "make packets  Generate or verify the 100 fictional cases in PACKETS_DIR (default: generated)"
	@echo "make run      Replay Harel's supplied request and open its interactive HTML report (no model calls)"
	@echo "make e2e      Check API keys, run tests, review Harel's case live and open its HTML report"
	@echo "Options: PRIMARY=luna VERIFIER=sol BUDGET=3 ENV_FILE=.env OPEN=0"

# Gate shared prerequisites too, including when make runs targets in parallel.
ifneq ($(filter e2e,$(MAKECMDGOALS)),)
install: | check-live-keys
endif

check-live-keys:
	@PYTHONPATH=src "$(PYTHON)" -m harel_review.check_keys "$(PRIMARY)" "$(VERIFIER)" --env-file "$(ENV_FILE)"

install:
	@test -x "$(VENV_PY)" || "$(PYTHON)" -m venv .venv
	@if test ! -f .venv/.review-installed || test pyproject.toml -nt .venv/.review-installed || \
			! "$(VENV_PY)" -c 'import harel_review, pypdf, playwright.sync_api' >/dev/null 2>&1; then \
		"$(VENV_PY)" -m pip install -e '.[pdf]' && touch .venv/.review-installed; \
	fi
	@"$(VENV_PY)" -m playwright install --only-shell chromium

test: install
	@"$(VENV_PY)" scripts/run_tests.py

lint: install
	@if test ! -x .venv/bin/ruff || test ! -f .venv/.review-dev-installed || \
			test pyproject.toml -nt .venv/.review-dev-installed; then \
		"$(VENV_PY)" -m pip install -e '.[dev]' && touch .venv/.review-dev-installed; \
	fi
	@.venv/bin/ruff check .
	@.venv/bin/ruff format --check .

packets: install
	@if test -f "$(PACKETS_DIR)/key.json"; then \
		"$(VENV_PY)" -m benchmark.generate --verify "$(PACKETS_DIR)"; \
	else \
		"$(VENV_PY)" -m benchmark.generate "$(PACKETS_DIR)"; \
	fi

run: install
	"$(VENV_PY)" -m example.replay
	$(PRINT_REPORT) "Harel-case.html"

e2e: check-live-keys test
	@mkdir -p run
	@set -e; output=$$(mktemp -d "run/live-XXXXXXXX"); \
		echo "Live run directory: $$output"; \
		"$(VENV_PY)" -m harel_review --case example/input --output "$$output" \
			--env-file "$(ENV_FILE)" --primary-model "$(PRIMARY)" --verifier-model "$(VERIFIER)" --budget "$(BUDGET)"; \
		$(PRINT_REPORT) "$$output/dual/report.html"
