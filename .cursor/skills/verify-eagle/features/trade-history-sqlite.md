# Trade history in SQLite

The engine records orders and trades in a local SQLite database. The schema is owned by the backend lane. This note is about finding and reading that file, not about inventing tables.

## Sub-features

- A SQLite file written by the engine (expected under `data/` or another runtime path, with a `.db` suffix).
- Tables for the orders and trades the backend defines.
- Read-only inspection of table names after a sim or backtest run.
- The file stays out of git (`*.db` and `data/` are ignored).

## How to get to it (user POV)

1. Run the engine in sim or backtest long enough for it to record something (`python -m eagle`).
2. Find the database the process created. Do not point a tool at a database you created by hand and call it the engine history.
3. Inspect it without writing:

```bash
sqlite3 path/to/history.db ".tables"
```

4. Open the dashboard and confirm the recent rows match what you can see in SQLite, once both surfaces exist.

## Driving it with verify.sh

```bash
.cursor/skills/verify-eagle/verify.sh
```

What the harness does:

- If `eagle/` is missing, it prints `not present on this ref` and does not create a `.db` file.
- If `eagle/` is present but no `*.db` file exists outside `.venv` and `.git`, it prints `not present on this ref`. Absence of history after a run that never traded is not a failure and not a pass.
- If a database exists, it runs `sqlite3 <file> .tables` only. It does not insert rows, update schema, or print row values (those can contain account identifiers).

## Gotchas

- Do not commit the database. `*.db`, `data/`, and `logs/` are gitignored.
- Do not seed a fixture database in the repo to turn this step into `PASS`.
- Table names belong to the backend. A harness that asserts a guessed schema will break the backend lane for no behavior change.
- `sqlite3` must be on `PATH` to list tables. If a database exists and the client does not, the harness fails that step instead of skipping it quietly.
