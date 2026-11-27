# The game engine is not included in this release, so there is no build target yet.
PYTHON ?= python3

.PHONY: venv test
venv:
	$(PYTHON) -m venv .venv
	.venv/bin/pip install -r requirements.txt
test:
	PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -v
