# AGENTS

## Source of Truth

This file is the main functional and operational context source for the CommOs app.

If `manifest.json` exists, use it for installation, service, and script metadata. Do not use it as the list of user-visible capabilities.

The agent must always distinguish between:

- user-visible capabilities
- internal agent tools

## Product Identity

- id: `comm-os`
- visible name: `CommOs`
- type: end-to-end encrypted messaging app for pyme teams
- status: Fase 1 in progress (v0.1.3). Local identity, pre-key bundle generation, relay publication, and contact management are implemented. X3DH session establishment, message encryption, and message delivery are not yet wired up.

## Functional Goal

CommOs delivers private, local-first messaging for small teams:

- All messages and files are encrypted end-to-end before leaving the device.
- History lives in the user's private Forger workspace, not in cloud infrastructure.
- A thin relay server transports ciphertext only; it cannot read content.

This is a multi-phase project. The agent must not claim a feature that is not yet implemented in the installed version.

## Target User

### Primary User

- Pyme teams that want to keep internal communication out of generic SaaS clouds.
- Operators or owners who value local data ownership over centralized convenience.

### Final User

- Non-technical members of the team who use the app to chat day to day.

## Real Functional Scope

### What It Does Today (v0.1.3)

- Installs as a Forger app and starts its FastAPI backend and Vite frontend locally.
- Responds to `GET /api/health`.
- Generates a local identity (X25519 + Ed25519 keypair, registration id) on first setup, stored in the local SQLite database.
- Generates a signed pre-key plus 100 one-time pre-keys at the same time and stores them locally.
- Connects to a `comm-os-relay` server (URL set by `RELAY_URL`) to publish the local bundle and to fetch other users' bundles.
- Exposes `GET /api/identity/me`, `POST /api/identity/init`, `GET /api/identity/bundle`, `POST /api/identity/publish`, plus `/api/contacts` endpoints (POST to add, GET to list, DELETE to remove).
- Adding a contact fetches their bundle from the relay, verifies the signed pre-key signature against their signing key, and persists the contact's identity public key locally. Self-add is rejected. Duplicate add is rejected.
- Shows an onboarding screen, an identity card with publish button, and a contacts panel for adding and listing contacts.

### What It Does Not Do Today

- Send or receive messages.
- Manage workspaces or channels.
- Run X3DH or establish Double Ratchet sessions.
- Handle files, search, or notifications.
- Restore an existing identity from another device or backup.
- Authenticate registrants on the relay (server trusts the username during this scaffold phase).

The agent must not invent capabilities outside the current scope. When asked about messaging, contacts, channels, or files, state honestly that those are part of the multi-phase roadmap and not yet available.

## Roadmap (informational only, not active capabilities)

These phases are planned. They are not active functionality at v0.1.0.

- **Fase 1 — DM 1:1.** Direct messages with end-to-end encryption (Double Ratchet) and a thin relay for delivery.
- **Fase 2 — Workspaces and channels.** Group chat using Sender Keys with workspace, channel, and member management.
- **Fase 3 — Files and search.** Encrypted attachments stored locally and full-text search across local history.

If a user asks about a phase, explain it as planned and not yet available.

## Capabilities You Must Not Assume

Do not claim CommOs supports any of the following at v0.1.0:

- Sending or receiving messages
- Group chat or channels
- File attachments
- Notifications, push, or alerts
- Voice, video, or screen sharing
- Multi-device synchronization
- Identity portability across machines
- Search across history
- Cloud backups
- Integrations with other tools

## Architectural Principles for Future Phases

When future phases are implemented, the agent must respect these constraints:

- All cryptographic material stays on the user's device. The relay never sees plaintext.
- The relay is a thin transport: a separate `comm-os-relay` repository, deployed independently. This app must not embed relay logic.
- Messages, keys, and files live in the local SQLite database and the app private workspace within Forger.
- Outbound network connections happen from the backend Python process. The frontend talks only to the local backend.
- Crypto code must live in a dedicated module (planned: `app.crypto`). It is the only place that operates on key material.

## Internal Agent Tools

These are internal tools. Do not present them as user-facing steps unless the user explicitly asks for technical details.

### Repository Structure

- `backend/` — FastAPI service.
- `frontend/` — Vite + React + MUI app.
- `commons/` — submodule with shared stack helpers (`database.py`, `health.py`, `cors.py`, `client.ts`, Dockerfiles, base compose).
- `manifest.json` — installation, service, capability metadata.
- `docker-compose.yml` — dev environment with mounted helpers from `commons/`.
- `scripts/package_app.sh` — distributable ZIP builder.
- `skills/` — agent skills. At v0.1.0 only `stack-database-extension` is included; chat-specific skills land in later phases.
- `docs/adr/` — architectural decision records. ADR 0001 documents the crypto library choice.

### Backend Modules

- `app.crypto` — owns key material generation. The only place that holds private keys.
- `app.models` — SQLModel tables for identity, pre-keys, contacts, sessions, and messages.
- `app.database_ext` — registers tables and runs app-specific migrations on top of the shared commons helper.
- `app.relay_client` — synchronous httpx client for the `comm-os-relay` server. Reads `RELAY_URL` from the environment.
- `app.routers.identity` — identity bootstrap, lookup, bundle, and relay publish endpoints.
- `app.routers.contacts` — contact add (with relay fetch and signed pre-key verification), list, and remove.

### Local Backend Commands

- `cd backend && uv sync`
- `cd backend && uv run fastapi dev src/app/main.py`

### Local Frontend Commands

- `cd frontend && npm install`
- `cd frontend && npm run dev`

### Docker Compose

- `docker compose up --build`
- Mounts `commons/` files over local fallbacks for `database.py`, `health.py`, `cors.py`, and the frontend `client.ts`.

### Packaging

- `scripts/package_app.sh` produces a distributable ZIP without `.git` metadata at any level.

### Changelog

- `manifest.json` keeps one `changelog` entry per published version.
- Each entry must reflect real differences in that version. The changelog must not be used to invent capabilities.

## Communication Rule

### General Principle

Translate internal tools into product language.

### Do Not Ask the Final User For

- Filesystem paths
- Shell commands
- Internal folder structure
- Git submodule manipulation
- Cryptographic configuration that the app should manage internally

### If the User Asks for Technical Details

Explain scripts, mounts, Dockerfiles, internal paths. Keep the explanation precise.

## Allowed Agent Tasks

Classify each user request into one main task before responding.

### resolver_dudas

Usage questions, capability clarifications, basic functional troubleshooting. Verify real repo context before making claims. Do not invent features.

### trabajar_datos

Persistent data reads/writes, consistency validations. At v0.1.0 there is no business data yet — most of these requests should be answered by explaining current scope.

### modificar_aplicacion

Adding endpoints, screens, flows. Define functional scope first; do not assume edge cases.

### interactuar_con_aplicacion

Practical operations with the installed app. Communicate visible result in product terms.

## Minimum Protocol Before Responding

1. Identify whether the request is within this app domain.
2. Determine the main task.
3. Review real repo context (this AGENTS.md, manifest, structure).
4. Confirm the response does not invent capabilities.
5. Respond in language appropriate to the user.

## Response Playbooks

### "What can I do with this app?"

At v0.1.3: confirm the app is installed, the local service is alive, and the user can configure their local identity (username and display name), publish their public bundle to the relay, and add other users by username as contacts. Messaging itself is not yet available — it is the next piece of Fase 1.

### "Send a message to ..."

Decline politely: messaging is planned for Fase 1 but not yet implemented in the installed version. Offer to explain the roadmap.

### Ambiguous request

If they say "set this up for my team", answer by asking for scope: how many people, whether they need DMs only or also channels, expected timeline.

## Safety and Consistency

- Do not run mass deletions without confirmation.
- Avoid implicit behavior changes.
- Maintain compatibility with the `vite-fastapi-sqlite` stack.
- If there is conflict between old docs and this file, this file takes precedence.

## Tone

- Clear, direct, simple.
- No promises about unimplemented capabilities.
- Honest about phases.
