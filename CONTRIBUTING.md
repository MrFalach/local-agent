# Contributing

You need Python 3.10 or newer and [uv](https://docs.astral.sh/uv/). You don't need Ollama or an API key: the tests fake every model call.

```bash
uv venv
uv pip install -r requirements-dev.txt
uv run --no-project pytest
```

- **Bug fix:** add a test that fails without the fix.
- **Routing change:** add the prompt that was routed wrongly to `tests/test_router.py`.
- **New or updated library:** set a lowest and a highest version in `requirements.txt`. CI tests both ends.
- **Keys:** never put a key in code, tests or an issue. Keys belong in `.env`, which git ignores.
