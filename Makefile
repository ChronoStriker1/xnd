.PHONY: check test

check: test
	python3 tools/verify_sources.py

test:
	python3 -m unittest discover -s tests
