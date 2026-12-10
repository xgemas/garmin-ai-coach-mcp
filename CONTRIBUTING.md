# Contributing

Open an issue describing the problem or proposed change before substantial work.
Do not include real activities, health records, API keys, or personal account details
in issues, pull requests, fixtures, or logs. Reproduce problems with synthetic data.

The maintainer has not granted a reuse licence. Public visibility is not an
open-source licence. Discuss licensing with the maintainer before submitting a
substantial contribution; no contribution agreement is established by this file.

After installing `.[dev]`, run:

```bash
python -m pytest -q
python -m ruff check src tests scripts
python -m ruff format --check src tests scripts
```

Keep MCP tools read-only. Add regression tests for changes to import validation,
missingness, units, metric calculations, credential handling, or synchronization.
