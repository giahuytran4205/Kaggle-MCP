# Testing

Install the test dependencies and run the offline suite.

```sh
python -m pip install -e '.[test]'
python -m pytest -q
```

The suite checks MCP stdio, account isolation, OAuth refresh, session and job
state, notebook Quick Save requests, competition attachment verification,
accelerator fallback handling, and transfer integrity.

## Dashboard

Run these commands in `ui/` with Node.js and pnpm installed.

```bash
pnpm install --frozen-lockfile
pnpm exec playwright install chromium
pnpm test
```

To use an existing Chrome browser, skip the Chromium install and set
`CHROME_PATH` to the executable when running `pnpm test`. The test rebuilds
the frontend and uses mocked API responses, including a log stream and a
Bash echo. It checks pointer and keyboard resizing, stream retention,
autoscroll, filters, focus restoration, reduced motion, mobile navigation,
account actions, language persistence, GPU quota, and sanitized cell output.

## Live checks

Use a dedicated Kaggle test notebook. The scripts allocate CPU sessions and
stop the sessions they create.

```sh
python scripts/smoke/jupyter.py owner/test-notebook
python scripts/smoke/mcp_stdio.py owner/test-notebook
```

Hardware eligibility and Internet settings on Kaggle vary by account and
competition. Verify them in the intended account using `strict_accelerator`
and `require_competitions`.

## Build the installer

```sh
python -m pip install build 'hatchling>=1.26'
python scripts/release/build.py
```

The build writes a Windows/Linux installer ZIP and its SHA-256 checksum into
`dist/`. Use `--out-dir` to choose another destination.
