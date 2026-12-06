IMAGE    ?= caven-bond
REQUESTS ?= 100000
SEED     ?= 42

# Least privilege: the engine needs no network, no Linux capabilities, no privilege escalation.
HARDEN = --network none --cap-drop ALL --security-opt no-new-privileges

.PHONY: run build test verify local local-test lint bench clean

# One command: build the image, generate data, value 100k requests, verify, report.
run: build
	mkdir -p out
	docker run --rm $(HARDEN) --user $$(id -u):$$(id -g) -e MARKET_DATA_KEY \
		-v "$(CURDIR)/out:/app/out" $(IMAGE) run --requests $(REQUESTS) --seed $(SEED)

build:
	docker build -t $(IMAGE) .

# Re-hash out/ against the provenance in out/report.json (exit 1 if anything was edited)
verify:
	docker run --rm $(HARDEN) -v "$(CURDIR)/out:/app/out:ro" $(IMAGE) verify

test: build
	docker run --rm $(HARDEN) --entrypoint python $(IMAGE) -m pytest

# Without Docker (Python 3.12+):  pip install --no-deps -r requirements.txt
local:
	python -m src.main run --requests $(REQUESTS) --seed $(SEED)

local-test:
	python -m pytest

lint:
	ruff check src tests benchmarks && ruff format --check src tests benchmarks && mypy

bench:
	python benchmarks/run_benchmarks.py

clean:
	rm -rf out data/*.jsonl data/market .pytest_cache .hypothesis
