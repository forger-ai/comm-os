# CommOs

Local-first end-to-end encrypted messaging for pyme teams, packaged as a Forger app on the `vite-fastapi-sqlite` stack.

## Status

Bootstrap (v0.1.0). The app installs and runs but does not yet send messages. Implementation rolls out in phases:

- **Fase 1 — DM 1:1.** End-to-end direct messages with a thin relay.
- **Fase 2 — Workspaces and channels.** Group chat using Sender Keys.
- **Fase 3 — Files and search.** Encrypted attachments and local full-text search.

See `AGENTS.md` for the functional contract and current scope.

## Stack

- Python 3.12 + FastAPI + SQLModel + SQLite
- Vite + React + MUI
- `commons/` submodule from `vite-fastapi-sqlite-commons`

## Architecture

CommOs follows a thin-relay model:

- Messages and files are encrypted on-device before leaving.
- A separate `comm-os-relay` server (out of this repo) only stores ciphertext for delivery and cannot read content.
- Per-user data — keys, history, attachments — lives on the user's machine inside the Forger private workspace.

## Local Development

With Docker:

```bash
docker compose up --build
```

Without Docker:

```bash
cd backend && uv sync && uv run fastapi dev src/app/main.py
```

```bash
cd frontend && npm install && npm run dev
```

## Repos in the System

- `apps/comm-os` — this app (manifest, backend, frontend, skills).
- `comm-os-relay` — separate repository for the message relay server (not yet created).
- `stacks/vite-fastapi-sqlite-commons` — shared stack helpers, used as `commons/` submodule.

## License

MIT.
