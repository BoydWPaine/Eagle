# Eagle verification features

Notes for the `verify-eagle` harness (`.cursor/skills/verify-eagle/verify.sh`).
Each feature file uses the same sections: what the surface contains, how a
person reaches it, how the harness drives it, and what commonly goes wrong.

| Feature | File | On a scaffold ref (no `eagle/` yet) |
| --- | --- | --- |
| Engine sim / backtest run | [engine-sim-run.md](engine-sim-run.md) | TqSim and TqBacktest are constructed with no credentials. `eagle/__main__.py` is absent, so `python -m eagle --help` and the engine start are not present on this ref. |
| Dashboard view | [dashboard-view.md](dashboard-view.md) | Screenshot and `import eagle.dashboard` are not present on this ref. |
| Trade history in SQLite | [trade-history-sqlite.md](trade-history-sqlite.md) | `eagle/__main__.py` or `config.example.yaml` is absent, so the step is not present on this ref. A fixture database is not a substitute. No database is created to fake this. |
| Session gating | [session-gating.md](session-gating.md) | `eagle/__main__.py`, `eagle/sessions.py`, or `config.example.yaml` is absent, so the idle run and the live refusal are not present on this ref. |
| Config loading | [config-loading.md](config-loading.md) | `config.example.yaml` is not in this checkout yet. Steps that open it are not present on this ref. `config.yaml` must stay untracked. |
| Multi-pair | [multi-pair.md](multi-pair.md) | `eagle/__main__.py`, the storage/engine/session modules, or `config.example.yaml` is absent, so the pair checks are not present on this ref. The dashboard tab checks are not present when `eagle/dashboard` is absent. |

The harness prints `not present on this ref` for a missing tree. That line is
not a pass. Do not add a stub package so the line disappears.
