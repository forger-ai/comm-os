# Diagrams

Companion to `architecture.md`. Anything that renders in a Markdown
viewer with Mermaid support (GitHub, Obsidian, VS Code with the
Mermaid extension, etc.).

## Component view

```mermaid
flowchart LR
  subgraph DEV[Device]
    F[Frontend<br/>Vite + React + MUI]
    B[Backend<br/>FastAPI + SQLite]
    F -- localhost HTTP + SSE --> B
  end

  subgraph RLY[Relay]
    R[FastAPI + SQLite + blobs dir]
  end

  B -- HTTPS signed REST --> R
  B <-- WSS push --> R
```

## Send a 1:1 message (alice → bob, both single-device)

```mermaid
sequenceDiagram
    autonumber
    participant FA as Alice Frontend
    participant BA as Alice Backend
    participant RL as Relay
    participant BB as Bob Backend
    participant FB as Bob Frontend

    FA->>BA: POST /api/conversations/bob_t/messages {body, attachment_ids, reply_to}
    BA->>BA: resolve outgoing attachments<br/>compute client_id, reply snapshot
    BA->>BA: encrypt 1:1 envelope with Double Ratchet
    BA->>RL: POST /messages {from=alice@1, to=bob@1, envelope}<br/>signed (X-CommOs-*)
    RL->>RL: enqueue StoredPendingMessage
    RL-->>BB: WS push {type: "new_pending"}
    BB->>RL: GET /messages/pending/bob_t
    RL-->>BB: [envelope]
    BB->>BB: decrypt, dispatch by kind, persist Message row
    BB->>BB: publish_messages_changed("1to1", "alice_t")
    BB-->>FB: SSE {type:"messages_changed", scope:"1to1", contact_username:"alice_t"}
    FB->>BB: GET /api/conversations/alice_t/messages
    BB-->>FB: refreshed history
```

## Add a contact (alice adds bob_t for the first time)

```mermaid
sequenceDiagram
    autonumber
    participant FA as Alice Frontend
    participant BA as Alice Backend
    participant RL as Relay

    FA->>BA: POST /api/contacts {username: "bob_t"}
    BA->>RL: GET /bundles/bob_t
    RL-->>BA: [FetchedBundle(device 1, ...)]
    BA->>BA: verify signed_prekey signature with bob's signing key
    BA->>BA: persist Contact row<br/>(username=bob_t, device_id=1, identity_public_key=...)
    BA-->>FA: ContactPublic
```

The first time alice sends to bob, `_send_initial_payload` runs an
X3DH active handshake using bob's signed pre-key + a consumed
one-time pre-key from the bundle. From then on, both ends operate on
the established Double Ratchet session.

## Link a second device (alice on machine D2 wants to join an existing identity)

```mermaid
sequenceDiagram
    autonumber
    participant FD as D2 Frontend
    participant BD as D2 Backend
    participant RL as Relay

    Note over FD: User pastes 24-word recovery phrase + picks device_id=2
    FD->>BD: POST /api/identity/link {username, display_name, phrase, device_id: 2}
    BD->>BD: seed_from_phrase → derive_identity_from_seed<br/>(same IK/SIG keys as D1)
    BD->>BD: mint fresh signed_prekey + 100 OPKs (random per device)
    BD->>BD: persist Identity(device_id=2, ...)
    Note over BD: At any send / Settings → Publicar:
    BD->>RL: POST /register {username, device_id:2, bundle...}<br/>signed with shared signing key
    RL->>RL: enforce: signing_pubkey matches any sibling under "alice_t"<br/>(cross-device gate)
    RL-->>BD: 204
```

The first time D1 sends *anything*, sibling discovery sees D2 exists
(via `fetch_bundles`), creates a `Contact` row for "alice_t device 2",
and starts a self-sync session.

## History sync (D1 ships D1's history to D2)

```mermaid
sequenceDiagram
    autonumber
    participant U as Alice (D1) user
    participant BA as D1 Backend
    participant RL as Relay
    participant BB as D2 Backend (sibling)

    U->>BA: Settings → Sincronizar a mis equipos
    BA->>BA: build_encrypted_archive(db, identity)<br/>seed-encrypted ZIP
    BA->>RL: POST /blob (ciphertext)
    RL-->>BA: {blob_id, size}
    BA->>BA: ensure sibling Contact rows<br/>(fetch_bundles("alice_t") → filter own device_id)
    loop For each sibling
        BA->>RL: POST /messages {from=D1, to=D2, envelope: history_sync_offer{blob_id,size}}
    end
    RL-->>BB: WS push new_pending
    BB->>RL: GET /messages/pending/alice_t  (with device_id=2)
    RL-->>BB: [envelope]
    BB->>BB: decrypt, dispatch kind=history_sync_offer
    BB->>BB: check HistorySyncImport(blob_id) dedup
    BB->>RL: GET /blob/{blob_id}  (signed)
    RL-->>BB: ciphertext
    BB->>BB: decrypt with shared seed → ZIP → idempotent merge
    BB->>BB: insert HistorySyncImport(blob_id)
```

The receiver decrypts with its **own** copy of the seed (derived from
the same recovery phrase the user typed at link time) — there is no
extra key exchange. The relay sees only opaque bytes.
