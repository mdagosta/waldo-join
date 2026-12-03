.PHONY: test

# The relay needs PyYAML; the helper and the tests are standard library only.
test:
	uv run --no-project --with pyyaml==6.0.2 python -m unittest discover -s tests -v
