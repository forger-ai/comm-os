# CommOs — Architecture review document

This document is written for a senior engineer doing a one-shot read of
the system. It explains what CommOs is, how the three moving parts fit
together, the cryptographic model, and the trade-offs we made
deliberately. References to specific files are kept in-line so the
reviewer can drop into the code at any point.

CommOs is an **end-to-end encrypted messaging app for small teams**
(pymes), built as a self-hosted Forger app. There is no SaaS, no
third-party storage, no analytics, no telemetry. The user installs the
app on their machines and runs a small relay server (or borrows
someone's). Everything else is local.

---

## 1. Why this exists

The brief: give a small team a Slack/WhatsApp-like communication
surface (DMs, channels, files, search, reactions, replies, multi-device)
where the operator owns the data end-to-end. Nothing leaves the user's
device in plaintext. The relay only carries opaque ciphertext.

We are **not** trying to be Signal (we don't do voice/video, no
ephemeral group state machines like MLS). We **are** trying to give
small teams a parity-with-Slack feature set that an IT operator with
moderate skill can host on a $5/mo VPS.

---

## 2. System overview

Three components, all OSS, all under the same operator's control:

```
┌──────────────────────────────────┐                ┌──────────────────────┐
│              DEVICE              │                │       RELAY          │
│  ┌─────────────┐   ┌──────────┐  │     HTTPS      │  ┌────────────────┐  │
│  │  Frontend   │   │  Backend │  ├───────────────►│  │ FastAPI + SQLite │  │
│  │  (Vite/MUI) │◄──┤ (FastAPI)│  │   signed reqs  │  │ + filesystem    │  │
│  │             │   │          │  │                │  │  blobs dir      │  │
│  │  EventSource│◄──┤  SSE     │  │     WSS        │  │ + WebSocket     │  │
│  │             │   │  client  │◄─┼───────────────►│  │  push registry  │  │
│  └─────────────┘   └──────────┘  │ push channel   │  └────────────────┘  │
│       browser           Python   │                │      Python          │
│                                  │                │                      │
│  Local SQLite (plaintext         │                │ Stores ONLY ciphertext│
│  history, attached files cache)  │                │ + public-key bundles │
└──────────────────────────────────┘                └──────────────────────┘
```

**Device** (one per machine):
- A FastAPI backend on `localhost`. Owns the local SQLite database and
  all key material. Talks to the relay over HTTPS/WSS, signing every
  mutating request with the device's Ed25519 key.
- A Vite + React + MUI frontend that talks only to the local backend.
  The browser never knows the relay exists.

**Relay** (typically one per team, ≈ 50 MB RAM, on a small VPS):
- FastAPI service. Holds:
  - **Bundle store**: each user's public-key bundle, keyed on
    `(username, device_id)`.
  - **Message queue**: pending opaque envelopes addressed to a specific
    `(username, device_id)`. Drained on pull.
  - **Blob store**: opaque ciphertext blobs (encrypted attachments and
    encrypted backups). Filesystem under `data/blobs/<id>`.
  - **WebSocket push channel**: notifies online devices when a new
    envelope is enqueued for them, so they pull instantly instead of
    polling.
- Persistent state in `data/relay.sqlite`. Survives restart.

The relay deliberately knows the **minimum metadata required to
route**: who sent to whom, when, envelope sizes, blob ids. It cannot
read message content, attachments, or backups.

---

## 3. Cryptographic model

### 3.1 Primitives

We use well-studied primitives via `pynacl` (libsodium) and
`cryptography` (OpenSSL):

| Purpose                          | Primitive                          | Library      |
| -------------------------------- | ---------------------------------- | ------------ |
| Long-term identity               | X25519 (DH) + Ed25519 (sign)       | pynacl       |
| Pre-keys (X3DH)                  | X25519                             | pynacl       |
| Key agreement                    | X3DH (our own composition)         | pynacl       |
| 1:1 forward secrecy              | Double Ratchet                     | python-doubleratchet (wrapped) |
| Channel sender keys              | HMAC-SHA256 chain ratchet, AES-256-GCM, Ed25519 sigs | cryptography + pynacl |
| Attachment / backup AEAD         | AES-256-GCM                        | cryptography |
| Key derivation                   | HKDF-SHA256                        | cryptography |
| Identity recovery                | BIP39 24-word mnemonic ↔ 32B seed   | mnemonic     |
| Safety number (verification)     | SHA-256                            | hashlib      |

The identity, X25519 identity DH key, Ed25519 signing key, and
registration_id are **all derived from a single 32-byte seed via HKDF**
with domain-separated info strings. The seed is encoded as a 24-word
BIP39 phrase for backup/recovery. This is the design hinge that
enables multi-device (§ 5): every device of the same user shares the
seed and therefore the same long-term keys.

Code: `app/crypto/identity.py`, `app/crypto/recovery.py`.

### 3.2 1:1 sessions (Signal-style)

For DMs, every pair `(my_device, peer_device)` runs an X3DH handshake
on first contact and then a Double Ratchet for forward secrecy. We do
not use `python-x3dh` directly because it wants to own state; we built
a thin X3DH on top of `pynacl` (`app/crypto/x3dh.py`) and wrap
`python-doubleratchet` for the ongoing session
(`app/crypto/session.py`).

Bundle shape published to the relay:
- `identity_public_key` (X25519, 32 B, derived from seed)
- `signing_public_key` (Ed25519, 32 B, derived from seed)
- `signed_prekey` (X25519 + Ed25519 signature, fresh per install)
- `one_time_prekeys[]` (X25519, 100 fresh per install, consumed
  one-per-X3DH-handshake)

The signed pre-key signature is verified by the receiving device
before deriving X3DH (`app/routers/contacts.py:_verify_signed_prekey`).

X3DH composition follows the spec: `DH(IKa, SPKb) || DH(EKa, IKb) ||
DH(EKa, SPKb) || DH(EKa, OPKb)` → HKDF → 32-byte shared secret. Code:
`app/crypto/x3dh.py:derive_active` and `derive_passive`.

Double Ratchet is configured with HKDF-SHA256, AES-256-GCM, X25519 DH,
and a header encoding. The validation gate (10x10 round-trip across
sessions) lives in `tests/test_crypto_session.py`.

### 3.3 Channels (Sender Keys per ADR 0002)

For group chat we use **Sender Keys**, not MLS. Rationale documented in
`docs/adr/0002-group-crypto-sender-keys.md`. Per channel and per
sender:

- A 32-byte `chain_key` that ratchets HMAC-SHA256 → derive
  `(message_key, next_chain_key)`. Forward secrecy per message.
- A fresh signing keypair, used to sign every ciphertext.
- A random 16-byte `distribution_id`. When a sender rotates (e.g.,
  after a member is removed), they mint a new `(chain_key,
  signing_keypair, distribution_id)` and SKDM-broadcast it.

**SKDM** (Sender Key Distribution Message) is delivered to each peer
**through the existing 1:1 Double Ratchet session** — that's how we
avoid building a second secure transport. The receiver installs a
`PeerChannelKey(channel_id, sender_username, distribution_id, state)`
row.

Channel ciphertexts are AES-256-GCM with the message_key as key, a
fresh nonce per message, AAD that binds (channel_id, sender_username).
Code: `app/crypto/sender_keys.py`.

### 3.4 Attachments

Each file gets a fresh AES-256-GCM key generated locally. The plaintext
is encrypted, the ciphertext is POSTed to the relay's `/blob` endpoint,
and the relay-assigned `blob_id` plus the AEAD key (hex) ride inside
the encrypted message envelope to peers. Receivers download the
ciphertext from `/blob/{id}` and decrypt locally.

Code: `app/crypto/blobs.py`, `app/routers/attachments.py`.

### 3.5 Backups

A `.commos-backup` container is a versioned, seed-encrypted ZIP archive
of the user's plaintext local state (contacts, messages, channels,
reactions, attachments, verifications). Container format:

```
[ 8B magic "COMMOSBK" | 1B version=0x01 | 12B AES-GCM nonce | ciphertext+tag ]
```

Key derivation: `HKDF-SHA256(seed, info="commos-backup-key-v1") → 32B`.

The magic + version are bound into the AEAD AAD so swapping the header
for a future-version one won't trick the verifier.

Code: `app/crypto/backup.py`, `app/routers/backup.py`.

### 3.6 Identity verification (safety numbers)

Two users can verify out-of-band that the public keys their devices
have for each other are really the right ones (defense against a
hostile relay that swaps a bundle on first contact).

Safety number = `SHA-256(min(IK_a, IK_b) || max(IK_a, IK_b) ||
"commos-safety-v1")`, rendered as 16 groups of 4 hex chars. Symmetric
(same on both sides), domain-separated from other SHA-256 usages.

Verifying stores a snapshot of the fingerprint. If a peer's identity
key ever changes, the cached fingerprint won't match and the
verification reads as `null` again — the UI flips from green shield
back to outline.

Code: `app/crypto/safety.py`, `app/routers/contacts.py`.

### 3.7 Authenticated requests to the relay

Every mutating relay request carries four signed headers:

```
X-CommOs-Username     alice_t
X-CommOs-Device-Id    1
X-CommOs-Timestamp    1715300000
X-CommOs-Nonce        <16B hex>
X-CommOs-Signature    Ed25519(canonical_input)
```

`canonical_input = method + "\n" + path + "\n" + timestamp + "\n" +
nonce + "\n" + sha256_hex(body)`.

Server-side checks (`relay/src/relay/auth.py`):
- ±5 min clock-skew window
- Nonce replay cache, 10 min sliding window, SQLite-backed
- Signature verifies against the per-`(username, device_id)` pubkey
  stored at bundle registration
- The bound key is enforced consistent across devices of the same
  username (the cross-device security gate from § 5.1)

### 3.8 Threat model

What we defend against:
- **Passive network observer**: only sees TLS to the relay; envelopes
  are E2E-encrypted before TLS even gets them.
- **Hostile relay operator**: cannot read content or attachments. Can
  observe metadata (who sent to whom, when, sizes). Cannot impersonate
  a user (signing keys never leave devices). Cannot inject without
  detection because of the cross-device signing-key gate + safety
  numbers for the trust-on-first-use path.
- **Compromise of a single device's session state**: forward
  secrecy from the Double Ratchet means historical messages are
  unrecoverable past their ratchet step. New messages from peers are
  compromised until the user wipes and re-establishes.
- **Lost recovery phrase**: cannot recover account. By design.
- **Stolen recovery phrase**: full identity takeover. By design.

What we **do not** defend against:
- Endpoint compromise (key logger, OS-level malware on the user's
  machine). The local SQLite is plaintext at rest by default; an
  attacker with read access to it has the user's history.
- Traffic-analysis attacks that correlate sender + receiver via timing
  even though contents are sealed.
- Coercion of a verified peer ("Plata o plomo": the peer voluntarily
  shows their decrypted history).

---

## 4. Protocol layers

### 4.1 Wire format (REST + WS)

The relay exposes a small HTTP surface plus one WebSocket. All paths
are stable and versioned by app/relay version pinning, not URI prefix.

```
GET    /health                            unauthenticated
POST   /register                          signed; (re)publish my bundle
GET    /bundle/{u}[?device_id=N]          public, rate-limited
GET    /bundles/{u}                       public, rate-limited; lists all devices
GET    /bundle/{u}/stats[?device_id=N]    public, rate-limited
POST   /messages                          signed; enqueue an envelope
GET    /messages/pending/{u}              signed; drain my queue (per device)
POST   /blob                              signed; opaque blob upload, ≤ 50 MB
GET    /blob/{id}                         signed; download
WS     /ws                                signed handshake; push frames
```

The signed-WS handshake is identical to a signed REST request: same
five `X-CommOs-*` headers, canonical input is `GET /ws` with empty
body. On accept, the relay registers the socket in an in-memory
`(username, device_id) → set[ws]` map. Code:
`relay/src/relay/push.py` + the `@app.websocket("/ws")` handler in
`relay/src/relay/main.py`.

### 4.2 Envelope contents

The relay treats the `envelope` field of `POST /messages` as **opaque
JSON**. Inside, the device's wire format is the X3DH/Double-Ratchet
ciphertext (sometimes with an X3DH prefix for the initial message):

```jsonc
{
  "version": 1,
  "x3dh": {                               // only on the first envelope
    "identity_public_key": "...",
    "ephemeral_public_key": "...",
    "used_one_time_prekey_id": 1
  },
  "ratchet": {
    "ratchet_pub": "...",
    "previous_sending_chain_length": 0,
    "sending_chain_length": 0,
    "ciphertext_b64": "..."
  }
}
```

The ratchet plaintext, once decrypted, is a JSON wrapper carrying a
discriminator that we dispatch on:

```jsonc
{
  "kind": "user_message",                 // see § 4.3 for full kind list
  "client_id": "abc...",                  // cross-device handle
  "body": "hola",
  "attachments": [
    { "blob_id": "...", "aead_key_hex": "...", "filename": "...", "mime": "...", "size": 12 }
  ],
  "reply_to": {                           // optional, snapshot at send time
    "client_id": "...",
    "preview_body": "primera",
    "sender_username": "bob_t"
  }
}
```

For channel messages, the same envelope mechanism carries
`{kind: "channel_message", ciphertext: {distribution_id, iteration,
ciphertext_b64, signature}, channel_id}`, where the inner ciphertext is
a `GroupCiphertext` (Sender Keys layer).

### 4.3 Envelope `kind` registry

All kinds live in `app/routers/conversations.py` as module constants
(`KIND_*`) and are dispatched by `_dispatch_decrypted_payload`. Current
set:

| `kind`                  | Carries                                | Lands as                              |
| ----------------------- | -------------------------------------- | ------------------------------------- |
| `user_message`          | body, attachments, reply, client_id    | incoming `Message` row                |
| `self_sync_message`     | same, plus `to_username`               | outgoing `Message` on the receiving sibling |
| `skdm`                  | workspace/channel metadata + distribution | `PeerChannelKey` row + auto-created workspace/channel |
| `channel_message`       | inner channel `GroupCiphertext`        | `ChannelMessage` row (direction depends on whether sender == me) |
| `edit_user_message`     | `client_id`, new body                  | mutates an existing `Message` row     |
| `delete_user_message`   | `client_id`                            | soft-deletes the row, drops attachments |
| `edit_channel_message`  | `client_id`, new body                  | mutates a `ChannelMessage`            |
| `delete_channel_message`| `client_id`                            | soft-deletes the row                  |
| `reaction`              | target_kind, client_message_id, emoji, action | upserts/removes a `Reaction` row    |
| `history_sync_offer`    | `blob_id, size`                        | only honored from a sibling; pulls blob, applies backup |

Adding a new kind is local to the dispatcher and the receive
processor; the relay does not need to know.

### 4.4 Real-time delivery pipeline

```
Peer's relay enqueue
        │
        ▼
Relay /messages handler           ─── relay/src/relay/main.py
        │
        ├──► message_queue.enqueue(...)        (SQLite row)
        │
        └──► push_registry.notify(...)         ─── relay/src/relay/push.py
                    │
                    │  WS frame: {"type": "new_pending"}
                    ▼
Backend WS client (lifespan task) ─── app/relay_ws_client.py
        │
        ▼
drain_pending_envelopes()         ─── app/routers/conversations.py
        │
        ├──► decrypt + dispatch + persist plaintext rows
        │
        └──► publish_messages_changed(...)    ─── app/realtime.py
                    │
                    ▼
SSE endpoint /api/conversations/stream
                    │
                    │  text/event-stream: {"type": "messages_changed", ...}
                    ▼
Frontend EventSource              ─── frontend/src/api/realtime.ts
                    │
                    ▼
useRealtimeRefresh(refresh)       (visible view re-fetches local DB)
```

Latency budget end-to-end: tens of milliseconds when everything is
healthy. The frontend keeps a 30s poll as a fallback in case the SSE
or the WS drop (transient HMR reload, relay restart, whatever).

### 4.5 Multi-device addressing

`device_id` is a small integer (1–255) that disambiguates a user's
machines. It lives on:

- `Identity.device_id` (local)
- `RegisterBundle.device_id` (wire)
- `StoredBundle.(username, device_id)` (relay PK)
- `StoredPendingMessage.(to_username, to_device_id)` (relay)
- `Contact.(username, device_id)` (every receiving device materializes
  one `Contact` row per peer device)
- `Session.contact_id` (sessions are per peer device, naturally)

Send-side, every 1:1 message is fanned out to every peer device (the
contacts router enumerates them via `GET /bundles/{u}` at add-contact
time). Channel sends fan out to every peer device's queue plus every
own-sibling's queue.

---

## 5. Multi-device deep dive

### 5.1 The security gate

Naive design: each device gets its own seed → its own signing key.
Problem: when bob downloads `GET /bundles/alice` and sees devices 1, 2,
and 3, he has no way to tell whether device 3 is really alice's or
Eve's bundle planted at the relay.

Our solution (documented as **Design B** in code comments): every
device of a single user **shares the seed** → derives the **same**
long-term Ed25519 signing key. The relay enforces, on every
`/register`, that the new bundle's `signing_public_key` matches what
already exists for any of that username's devices
(`relay/src/relay/main.py:register`, the `siblings` loop).

Effect: only someone holding alice's seed (24-word phrase) can mint a
new device under her username. The seed is the "trust transfer" channel
— transferred out-of-band via the recovery phrase, exactly the same as
how a single-device user would restore on a new machine.

The trade-off: leak the phrase, lose everything. We accept this
because (a) the recovery-phrase model was already needed for backup
recovery, and (b) it sidesteps the entire "device pairing" protocol
problem that Signal solves with a custom challenge-response flow.

Forward secrecy is preserved **per session**: even though long-term
keys are shared across devices, each `(my_device, peer_device)` pair
runs its own ratchet, so compromising one device's session state does
not leak past or future messages from the other device's sessions.

### 5.2 Sibling discovery

When alice@d1 sends a message, the send path calls
`_ensure_own_sibling_contacts(db, identity)`
(`app/routers/conversations.py`), which:

1. Calls `relay.fetch_bundles(my_username)`.
2. Filters out our own device_id.
3. Inserts/refreshes a `Contact` row for each new sibling with
   `username = my_username, device_id = sibling_device_id`.

A `self_sync_message` envelope is then fanned out to each sibling
alongside the peer fan-out. Sibling-side, `_process_self_sync_message`
recognizes that the sender is one of our own devices and persists the
message as `direction="outgoing"` (so the user's other machine shows
the message as authored by them rather than as incoming from
themselves).

The same pattern extends to channel messages and to mutate envelopes
(edit / delete / reaction).

### 5.3 History sync

When you link a freshly-installed sibling, that sibling has no
historical messages, no contacts. Two ways to get them across:

- **Manual**: from device 1, `Settings → Exportar respaldo`, save a
  `.commos-backup` file, copy to device 2 via any side channel, on
  device 2 do `Settings → Importar respaldo` with the same phrase.
- **Auto** (v0.6.4): from device 1, `Settings → Sincronizar a mis
  equipos`. The backend builds the same encrypted archive, uploads it
  as a blob to the relay's blob store, and sends a `history_sync_offer`
  envelope to each sibling. The sibling's dispatcher
  (`_process_history_sync_offer`) downloads the blob, decrypts it with
  the shared seed (no extra key exchange — both ends derive the same
  backup key), and merges idempotently via the same path that powers
  manual import. A `HistorySyncImport` dedup table short-circuits
  repeated offers.

This is the design we picked over "device-to-device live sync over the
relay's mailbox". The reasoning:

- Reuses the encrypted-backup container we already needed for manual
  export.
- The seed is the only piece both devices share; using it directly as
  the decryption key is the simplest secure transport.
- The relay never sees plaintext (the blob is opaque).
- Idempotent on the receive side: replay or duplicate offers are
  no-ops.

---

## 6. Persistence model

### 6.1 Local backend DB

SQLite via SQLModel. Schema in `app/models.py`. Important tables:

| Table | Purpose | Notable invariants |
| ----- | ------- | ------------------ |
| `identity` | local user's keys + seed | exactly 1 row per install |
| `prekey` / `signedprekey` | local pre-key pool | rotated on refill |
| `contact` | peer device row | unique `(username, device_id)` |
| `session` | Double Ratchet state per peer device | unique on `contact_id` |
| `message` | 1:1 plaintext | FK to `contact`; `client_id` is the cross-device handle |
| `workspace` / `channel` / `*_member` | group structure | auto-created on incoming SKDM |
| `mychannelkey` | my outbound sender state | unique on `channel_id` |
| `peerchannelkey` | inbound sender state per peer | unique on `(channel_id, sender_username, distribution_id)` |
| `channelmessage` | channel plaintext | parallel `client_id` |
| `attachment` | per-file AEAD key + relay blob id + local cache path | FK to message or channelmessage |
| `reaction` | emoji reactions | unique on `(target_kind, client_message_id, reactor_username, emoji)` |
| `contactverification` | safety-number snapshots | unique on `username` |
| `historysyncimport` | dedup for sibling history offers | unique on `blob_id` |
| `message_search` | FTS5 virtual table + triggers | mirrors `message` + `channelmessage` |

Migrations are idempotent ALTER TABLEs in `app/database_ext.py`. We
don't use Alembic — the schema evolves slowly enough that hand-rolled
migrations are easier to read.

### 6.2 Relay DB

Also SQLite, also via SQLModel. Schema in
`relay/src/relay/db_models.py`:

| Table | Purpose |
| ----- | ------- |
| `storedbundle` | published bundles keyed `(username, device_id)` |
| `storedonetimeprekey` | per-device OPK pool, unique on `(username, device_id, key_id)` |
| `storedpendingmessage` | per-recipient FIFO queue |
| `replaynonce` | sliding-window nonce cache |
| `storedblob` | metadata for filesystem blobs (`data/blobs/<id>`) |

Idempotent migrations in `relay/src/relay/db.py`.

---

## 7. Operations

### 7.1 Deployment (relay)

The relay is one Python process + one SQLite file + a `blobs/`
directory. For prod we recommend:

- VPS with ≥ 1 vCPU, 512 MB RAM, 20 GB disk (10–50 user pyme).
- Caddy/nginx in front for TLS termination (Let's Encrypt).
- systemd unit running `uv run uvicorn relay.main:app --host 127.0.0.1
  --port 8766`.
- Backup `data/` daily.

### 7.2 Deployment (app)

The app is a Forger app — it installs into the user's Forger workspace,
which starts the backend on `localhost:8000` and serves the Vite-built
frontend. The frontend is a static SPA that talks only to
`http://localhost:8000`. There is no app-side public endpoint.

### 7.3 Real ops gaps before going public

Before exposing a relay on the open internet we'd add:

1. **Rate limit on `/messages` and `/blob`** (today only `/bundle*`
   has rate limit).
2. **GC** for stale blobs, consumed OPKs, replay nonces > 10 min.
3. **Per-user quotas** (blob storage, msg/min).
4. **Prometheus `/metrics`** endpoint.
5. **Dockerfile + docker-compose** for reproducible deploys.

The app itself doesn't need any of those — it's localhost-only.

### 7.4 Dev workflow

`scripts/dev-up.sh` boots the full stack locally (relay :8766 + backend
:8000 + frontend :5173). Pass `up d2` to also boot a second
backend+frontend (8001 / 5174) for multi-device testing on one machine.
Logs in `dev/*.log`.

---

## 8. Test posture

- Backend: 205 pytest cases (`backend/tests/`). Driven by FastAPI's
  `TestClient` with a mocked relay client (`conftest.py:MockRelay`).
  Covers crypto round-trips (X3DH, Double Ratchet, Sender Keys, AES
  blob, backup AEAD, safety numbers), every router (identity, contacts,
  conversations, channel_messages, workspaces, search, attachments,
  backup), every wire-format kind, all multi-device permutations
  (peer fan-out, sibling self-sync, channel fan-out, history-sync
  round-trip).
- Relay: 43 pytest cases (`relay/tests/`). Covers auth (signature,
  replay, clock skew, cross-device key gate), rate-limit, FIFO drain,
  OPK consumption, blob upload/download, WebSocket push.
- Frontend: type-checked + Vite production build. We don't run UI
  tests (the surface is thin enough that the backend tests catch the
  protocol bugs).

---

## 9. Trade-offs we made deliberately

A reviewer should be able to push back on any of these:

| Decision | Rationale | Risk we accept |
| -------- | --------- | -------------- |
| Sender Keys instead of MLS for channels | Pyme group sizes are tiny (< 50). MLS would dominate code complexity for a use case it's overkill for. ADR 0002 documents this. | Out-of-order key rotation across a flaky network is more fragile than MLS would be. |
| Seed-shared multi-device (Design B) | Avoids implementing a custom device-pairing protocol. The recovery phrase is the trust transfer. | A leaked phrase compromises all devices. Acceptable because it's already the recovery key. |
| Hand-rolled X3DH on `pynacl` instead of `python-x3dh` | `python-x3dh` wants to own all state. Threading our own state through SQLModel is cleaner if we do it ourselves. ADR 0001 documents this. | We trust our composition follows the spec; we have round-trip tests but no formal verification. |
| Polling (4s → 30s) as a fallback even with WS+SSE | Resilience against transient disconnects, dev hot-reload, relay restarts. | Bandwidth/CPU overhead is non-zero but trivial. |
| Backup snapshot is frozen at send time (replies show old body when edited) | Matches WhatsApp/Slack behavior; the receiver already "saw" the original. | If reviewer disagrees, easy to flip to "follow edits". |
| Soft-delete leaves the row + clears body | Maintains timestamp coherence in the thread. UI renders "Mensaje eliminado". | Storage cost minimal. |
| Trust-on-first-use for bundles + safety-number verification as the escape hatch | Same as Signal. | Users who skip the verification step are exposed to a MITM-on-add-contact attack window. |
| Browser EventSource for backend → frontend push | One standard transport; no extra dep. | EventSource is one-direction only; if we ever need server-initiated commands beyond "refresh", we'd need to add another channel. |

---

## 10. Pointers into the code

If your tech-lead wants to drop into specifics:

| Area | Start here |
| ---- | ---------- |
| Identity + seed derivation | `backend/src/app/crypto/identity.py`, `recovery.py` |
| X3DH composition | `backend/src/app/crypto/x3dh.py` |
| Double Ratchet wrapper | `backend/src/app/crypto/session.py` |
| Sender Keys (channels) | `backend/src/app/crypto/sender_keys.py` (ADR `docs/adr/0002-...`) |
| Attachment AEAD | `backend/src/app/crypto/blobs.py` |
| Backup container | `backend/src/app/crypto/backup.py` |
| Safety numbers | `backend/src/app/crypto/safety.py` |
| Send / receive 1:1 + channel + dispatcher | `backend/src/app/routers/conversations.py` |
| Channel send fan-out | `backend/src/app/routers/channel_messages.py` |
| Backup + history sync | `backend/src/app/routers/backup.py` |
| WS push consumer | `backend/src/app/relay_ws_client.py` |
| SSE bus | `backend/src/app/realtime.py` |
| Relay auth | `comm-os-relay/src/relay/auth.py` |
| Relay endpoints | `comm-os-relay/src/relay/main.py` |
| Relay push registry | `comm-os-relay/src/relay/push.py` |
| Frontend shell | `frontend/src/App.tsx` |
| Bubble component | `frontend/src/components/MessageBubble.tsx` |

---

## 11. Honest limits

Things the reviewer will probably ask about and which I want on the
table before they do:

- **No formal protocol audit.** The X3DH composition, the Sender Keys
  AEAD framing, and the multi-device security gate are all standard
  designs but they were not externally reviewed. There's `tests/` but
  there's no Tamarin or ProVerif.
- **Local SQLite is plaintext.** Endpoint compromise = full read of
  the user's history. We made a deliberate decision not to encrypt at
  rest on the device because key management at that layer is a tar pit
  (where do you store the disk-encryption key? On the same disk?).
  Disk encryption (FileVault / LUKS) is the user's responsibility.
- **No voice/video.** Out of scope. Pymes that need it pair CommOs with
  something else (Jitsi, Whereby).
- **Metadata is visible to the relay operator.** Standard for any
  relay-based design including Signal. Self-host the relay if you care
  about this.
- **No federation.** Two pymes on different relays can't message each
  other today. Federation is a sizable design ($ in coordination $).
- **No "delivered/read" indicators** yet. The infrastructure to add
  them (mutate envelopes) exists; the feature itself is not built.
- **No push notifications when the app window is closed.** Blocked on
  a Forger Desktop platform change. We deliberately don't shim a
  third-party push service.
- **The relay's blob storage grows unbounded.** GC is a known
  follow-up (§ 7.3).

---

## 12. Versions referenced in this document

- App (`apps/comm-os`): **v0.7.0**.
- Relay (`comm-os-relay`): **v0.8.0**.

If versions in `manifest.json` / `pyproject.toml` have moved on, please
check the per-version changelog in `manifest.json` for the deltas.
