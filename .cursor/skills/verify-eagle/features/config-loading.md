# Config loading

The engine and the dashboard read repository-root `config.yaml`, copied from the tracked `config.example.yaml`. Live credentials may also come from `.env`. Sim and backtest do not need those secrets.

## Sub-features

- Tracked template: `config.example.yaml` (must not be gitignored).
- Local file: `config.yaml` (must not be committed).
- Pydantic v2 validation of that file once the backend models exist.
- Mode switch: `sim` / `backtest` with no account, `live` only with TqSdk and broker credentials.
- `.env` overrides for secrets. `.env` is gitignored.

## How to get to it (user POV)

1. From the repository root, copy the template when it exists:

```bash
cp config.example.yaml config.yaml
```

2. Set the mode to sim or backtest for a credential-free run. Put TqSdk and broker secrets only in `config.yaml` or `.env`, and only when you intend to trade live.
3. Start `python -m eagle` or `python -m eagle.dashboard`. Both should see the same mode.
4. Confirm `git status` does not list `config.yaml` or `.env`.

## Driving it with verify.sh

```bash
.cursor/skills/verify-eagle/verify.sh
```

What the harness does:

- Checks that git does not track `config.yaml` or `.env`. A tracked secret file is a failure.
- Checks that `config.example.yaml` is not matched by `.gitignore`.
- If the template is missing, prints `not present on this ref` for every step that opens `config.example.yaml` (the YAML parse and the config-loading check). It does not write a stand-in template.
- If the template exists, parses it with PyYAML and prints top-level keys only. Values are never printed, because a careless example can still contain a password. A file that is present and does not parse is a failure.
- Does not copy `config.yaml` into the evidence directory.
- When the engine config loader is on this ref, `load_config` must accept `config.example.yaml` with the four pairs in file order, and must reject four temp configs: duplicate pair name, `open_high` equal to `open_low`, non-positive lots, and a missing `contract_pairs` key. See [multi-pair.md](multi-pair.md).

## Gotchas

- `config.yaml` matches the ignore rule. `config.example.yaml` must remain committable. The ignore file keeps an explicit `!config.example.yaml` exception.
- The scaffold ref does not contain `config.example.yaml` yet. That is the backend lane's file. Report it as not present on this ref.
- Do not load `.env` into the shell and then echo it. Doctor and Drive do not print environment values.
- The harness does not open a live trading connection. The session-gating check runs `--mode live --ignore-sessions` and requires the refusal before connect. The harness strips `TQ_*` and `TQSDK*` from the engine process even if the parent shell has them.
- Pydantic in this repo is v2 (`pydantic>=2`). Validation helpers that call the v1 `parse_obj` API are the wrong generation; the smoke test uses `model_validate` and `model_dump`.
