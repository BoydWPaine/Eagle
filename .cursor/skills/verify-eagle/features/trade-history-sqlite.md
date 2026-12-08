# Trade history in SQLite

The engine records orders and trades in a local SQLite database. The schema is owned by the backend lane. This note is about finding and reading that file, not about inventing tables.

## Sub-features

- A SQLite file written by the engine. The path is `storage.db_path` in `config.yaml`, or in `config.example.yaml` when the local file is absent. The engine example uses `eagle.sqlite3`. An offline run with no config file uses `data/eagle.sqlite3`.
- Tables for the orders and trades the backend defines.
- Read-only inspection of table names after a sim or backtest run.
- The file stays out of git (`*.db`, `*.sqlite3`, `eagle.sqlite3`, and `data/` are ignored).

## How to get to it (user POV)

1. Run the engine in sim or backtest long enough for it to record something (`python -m eagle`).
2. Open the database named by `storage.db_path` in `config.yaml`, or in `config.example.yaml` if you have not copied a local config. Do not point a tool at a different file and call it the engine history.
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

- If `config.yaml` or `config.example.yaml` exists, it reads `storage.db_path` with PyYAML (already a project dependency) and checks that path. `config.yaml` wins when both exist. A relative path is resolved from the repository root. It does not print other config values.
- If that configured file is missing, it prints `not present on this ref` and does not search the tree for a different database. The configured path is the one this ref claims to use.
- If the config file is present but `storage.db_path` cannot be read, the path is not a file, `sqlite3` is missing, or `sqlite3` cannot list tables, the step fails.
- If neither config file exists, it searches for `*.db` and `*.sqlite3`, including `data/eagle.sqlite3`, and skips `.git`, `.venv`, and `*.egg-info`. No hit prints `not present on this ref`. It does not create a database.
- When a database file is found by either path, it runs `sqlite3 <file> .tables` only. It does not insert rows, update schema, or print row values (those can contain account identifiers).

## Gotchas

- Do not commit the database. `*.db`, `data/`, and `logs/` are gitignored.
- Do not seed a fixture database in the repo to turn this step into `PASS`.
- Table names belong to the backend. A harness that asserts a guessed schema will break the backend lane for no behavior change.
- `sqlite3` must be on `PATH` to list tables. If a database exists and the client does not, the harness fails that step instead of skipping it quietly.
