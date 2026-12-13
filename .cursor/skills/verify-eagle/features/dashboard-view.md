# Dashboard view

Web surface. `eagle.dashboard` is a Dash app that shows the LCE-ratio view for the same config and trade history as the engine.

## Sub-features

- Plotly chart of the hydroxide versus carbonate LCE ratio.
- Indication of sim, backtest, or live mode.
- Latest engine state the dashboard can read (positions or recent trades) once that data exists.
- A local HTTP URL, usually `http://127.0.0.1:8050`, printed by the Dash process.

## How to get to it (user POV)

1. Install the project the same way as the engine (`pip install -e ".[dev]"`).
2. Start the dashboard from the repository root: `python -m eagle.dashboard`.
3. Open the URL printed in the terminal. Do not assume a port if the process printed a different one.
4. Confirm the page renders the ratio view and that the mode matches `config.yaml`. With no credentials configured, the mode is sim or backtest, not live.

## Driving it with verify.sh

```bash
.cursor/skills/verify-eagle/verify.sh
```

What the harness does:

- If `eagle/dashboard/` and `eagle/dashboard.py` are both missing, it prints `not present on this ref` for the dashboard start and for the screenshot. It does not write a placeholder image.
- If the dashboard tree is present, it starts `python -m eagle.dashboard` in its own process group and waits until that process's log prints an `http://127.0.0.1` or `http://localhost` URL that returns HTTP 200.
- It then installs Playwright only if that URL is ready, launches headless Chromium, and saves a full-page PNG under `/tmp/eagle-verify/<timestamp>/dashboard.png`.
- A server that happens to be on port 8050 but was not started by this harness is not treated as the dashboard.
- After the screenshot, the same URL is driven again: one tab per pair in the config the process loaded, that tab's trades and position, and that tab's CSV download. See [multi-pair.md](multi-pair.md).

## Gotchas

- On the scaffold ref the dashboard is not in the tree. Quote the `not present on this ref` line. Do not add `eagle/dashboard` just to capture a screenshot.
- `pytest.importorskip("eagle.dashboard")` skips only the dashboard import test, and only until that module exists. After it imports, `dashboard.__name__` must be `eagle.dashboard`. A skip is not a green dashboard. The engine help test skips on its own via `eagle.__main__`.
- Playwright is not a project dependency. The harness installs it only when it is about to photograph a live page.
- Cleanup stops the dashboard pid this run recorded. It does not free a port by killing unrelated processes.
- The screenshot stays in `/tmp`. Do not commit it.
