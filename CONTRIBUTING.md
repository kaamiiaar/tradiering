# Contributing

Thanks for looking. Issues and pull requests are welcome.

## Run the tests

```bash
uv venv .venv -p 3.12 && uv pip install -p .venv -r requirements.txt
.venv/bin/python -m unittest discover -s tests -t .
```

All tests are offline: no keys, network or LiveKit server. Please keep it that way, and add a test with any behaviour change.

## Changes that are welcome

- Bug fixes, with a test that fails before the fix.
- New example calls (`example_bank/*.md`, format at the top of `example_bank.py`) and starter examples for more trades.
- Support for more speech, voice or text-model providers behind the existing env settings.
- Clearer docs, especially setup for real phone numbers outside Australia.

For a bigger change (a new call flow, a new prompt system), open an issue first so we can agree on the shape.

Never commit keys, real call recordings or real callers' details.
