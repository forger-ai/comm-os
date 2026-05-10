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
- status: Fase 1 complete + Fase 2 complete + Fase 3 complete + Multi-device complete end-to-end + end-to-end push delivery + edit/delete/reactions + identity verification + reply/quote + local backup/restore + history sync between own devices (v0.6.4). 1:1 and channel conversations work end-to-end with sender-key rotation on member removal. Local full-text search across 1:1 and channel history is backed by a SQLite FTS5 index. Encrypted file attachments are wired into both 1:1 and channel envelopes, with a paperclip + drag-and-drop compose, inline image previews, and download UI on the frontend. Multi-device sync is reachable through the UI: a `Vincular este equipo` onboarding mode pastes the recovery phrase from the primary device and registers as a sibling; the identity card shows which device this install is. 1:1 and channel sends both fan out to peer devices and to the user's own siblings. The push pipeline runs end-to-end: the local backend keeps a signed WebSocket to the relay (instant relay→backend delivery) and the frontend subscribes to a Server-Sent Events stream from the backend (instant backend→frontend re-render). Authors can edit and delete their own 1:1 and channel messages; any user can post emoji reactions or reply/quote to a specific message; mutate envelopes fan out to every peer device and every own sibling so all machines stay in sync. Out-of-band identity verification is available through a "Verificar identidad" dialog that exposes a deterministic safety number per peer; verified contacts get a green shield in the list and the conversation header. The identity card exposes an encrypted local backup: `Exportar respaldo` downloads a `.commos-backup` file (seed-encrypted), `Importar respaldo` merges one back into the local DB idempotently, and `Sincronizar a mis otros equipos` pushes the same encrypted archive to every sibling device via the relay's blob store + a `history_sync_offer` 1:1 envelope (idempotent on the receive side via a `HistorySyncImport` dedup table).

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

### What It Does Today (v0.6.4)

- Installs as a Forger app and starts its FastAPI backend and Vite frontend locally.
- Responds to `GET /api/health`.
- Generates a local identity (X25519 + Ed25519 keypair, registration id) on first setup, stored in the local SQLite database.
- Generates a signed pre-key plus 100 one-time pre-keys at the same time and stores them locally.
- Connects to a `comm-os-relay` server (URL set by `RELAY_URL`) to publish the local bundle, fetch other users' bundles, and exchange opaque message envelopes.
- Exposes identity endpoints (`/api/identity/me`, `/api/identity/init`, `/api/identity/bundle`, `/api/identity/publish`).
- Exposes contact endpoints (`POST /api/contacts`, `GET /api/contacts`, `DELETE /api/contacts/{username}`). Adding a contact fetches their bundle from the relay and verifies the signed pre-key signature.
- Exposes conversation endpoints:
  - `POST /api/conversations/{username}/messages` — first message runs X3DH active and starts a Double Ratchet session; subsequent messages reuse the session and ratchet forward.
  - `GET /api/conversations/{username}/messages` — local plaintext history with direction, timestamps, and status.
  - `POST /api/conversations/pull` — drains pending envelopes from the relay, decrypts (initial messages bootstrap a session via X3DH passive), persists plaintext history, and consumes the matching one-time pre-key locally.
- Auto-creates a Contact when a first message arrives from a sender that the user had not added yet.
- Frontend onboards an identity, publishes the bundle, manages contacts, and opens a conversation view per contact with chat bubbles, a compose box, and 4-second polling against `/api/conversations/pull`.

### What It Does Not Do Today

- Manage workspaces or channels (Fase 2).
- Handle files or full-text search (Fase 3).
- Deliver push notifications when the app window is closed (deferred to a Forger desktop platform change).
- Restore pre-keys, contacts, sessions, or message history from a backup. The recovery phrase only restores identity itself; everything else starts fresh.
- Persist anything in the relay between restarts (the relay still uses an in-memory store).
- Rotate or recover an identity from a different machine.
- Push notifications when the app window is closed (waits on a Forger desktop platform change).

The agent must not invent capabilities outside the current scope. When asked about messaging, contacts, channels, or files, state honestly that those are part of the multi-phase roadmap and not yet available.

## Roadmap (informational only, not active capabilities)

These phases are planned. They are not active functionality at v0.1.0.

- **Fase 1 — DM 1:1.** Direct messages with end-to-end encryption (Double Ratchet) and a thin relay for delivery. **Implemented in v0.1.6.**
- **Fase 2 — Workspaces and channels.** Group chat using Sender Keys with workspace, channel, and member management. Workspace and channel CRUD landed in v0.2.0; group encryption and channel messaging are still in progress.
- **Fase 3 — Files and search.** Encrypted attachments stored locally and full-text search across local history. **Implemented in v0.3.2.**

Fase 3 is now complete: encrypted attachments are wired into both 1:1 and channel envelopes, with a paperclip + per-attachment download UI on the frontend.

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

- `app.crypto` — owns key material and protocol math. Submodules: `identity` (master seed + derived long-term keys), `prekeys` (signed pre-key + one-time pre-keys), `recovery` (24-word BIP39 phrase ↔ seed), `x3dh` (key agreement on top of pynacl), `session` (Double Ratchet wrapper around python-doubleratchet, exported as `Ratchet`), `sender_keys` (group symmetric ratchet for channels, signed by Ed25519 per ADR 0002).
- `app.models` — SQLModel tables for identity, pre-keys, contacts, sessions, and messages.
- `app.database_ext` — registers tables and runs idempotent local migrations.
- `app.relay_client` — synchronous httpx client for the `comm-os-relay` server. Reads `RELAY_URL` from the environment. Surfaces `publish_bundle`, `fetch_bundle`, `post_message`, `pull_pending` plus typed errors. Mutating calls are signed with the local Ed25519 identity key (`RelayCredentials`) using the four `X-CommOs-*` headers; the server enforces username binding, replay protection, and 5-minute clock skew.
- `app.routers.identity` — identity bootstrap, lookup, bundle, and relay publish endpoints.
- `app.routers.contacts` — contact add (with relay fetch and signed pre-key verification), list, and remove.
- `app.routers.conversations` — orchestrates X3DH + Double Ratchet + relay for sending, pulling, and listing messages.
- `app.routers.workspaces` — workspace and channel CRUD plus member management. Validates that workspace members are either the local identity or a known contact, and channel members are a subset of workspace members.
- `app.routers.channel_messages` — channel send and history. The send endpoint mints or loads the local sender-key state, fans out an SKDM to every channel member that has not yet received the current distribution, encrypts the body with the channel's sender key, and ships the ciphertext 1:1 to every peer.
- `app.routers.search` — local full-text search backed by a SQLite FTS5 virtual table that triggers keep in sync with `message` (1:1) and `channelmessage` rows. Returns hits with workspace/channel or contact context plus an FTS5 snippet with `<mark>` highlights.
- `app.routers.attachments` — encrypted attachment uploads and downloads. POST /attachments encrypts a multipart file with a fresh AES-256-GCM key (via `app.crypto.blobs`), uploads the ciphertext to the relay's blob store, and stores the metadata + per-file key in an `Attachment` row. GET /attachments/{id}/content streams the decrypted bytes, hitting the relay only when the local cache is gone.
- `app.routers.conversations` also dispatches incoming envelopes by kind: `user_message` becomes a 1:1 message row, `skdm` installs a peer channel key (and auto-creates the workspace/channel/membership rows on the receiver side), and `channel_message` decrypts with the matching peer key into a `ChannelMessage` row.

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

At v0.1.6: the app supports the full Fase 1 flow. The user can configure a local identity, publish the bundle to the relay, add contacts by username, and exchange end-to-end encrypted 1:1 messages. Messages are stored as plaintext only on the user's machine; the relay only sees opaque envelopes. Workspaces, channels, file attachments, and full-text search remain part of Fases 2 and 3 and are not yet available.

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
