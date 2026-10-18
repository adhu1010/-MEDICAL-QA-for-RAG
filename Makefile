PYTHON ?= python3
VENV_PYTHON := $(if $(wildcard .venv/bin/python),.venv/bin/python,$(PYTHON))
NPM ?= npm

.PHONY: install install-ml setup test build benchmark run run-backend run-frontend docker-build

install:
	$(PYTHON) -c "import sys; assert sys.version_info[:2] == (3, 11), 'Python 3.11 is required; see .python-version'"
	$(PYTHON) -m venv .venv
	.venv/bin/python -m pip install --requirement requirements.lock
	$(NPM) ci
	$(NPM) ci --prefix frontend

install-ml:
	$(VENV_PYTHON) -m pip install --requirement requirements-ml.txt

setup: install
	$(VENV_PYTHON) scripts/build_sparse_index.py

test:
	$(VENV_PYTHON) -m pytest
	$(NPM) run build --prefix frontend

build:
	$(NPM) run build --prefix frontend

benchmark:
	$(VENV_PYTHON) scripts/benchmark_api.py

run:
	./start-dev.sh

run-backend:
	$(VENV_PYTHON) -m uvicorn backend.main:app --host 0.0.0.0 --port 8000

run-frontend:
	$(NPM) run dev --prefix frontend

docker-build:
	docker compose build
