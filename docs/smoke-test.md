# End-to-end smoke test playbook

This is the manual playbook used to validate the full stack outside of
pytest: a real `comm-os-relay` server plus two `comm-os` backends acting
as two distinct users (`alice_p`, `bob_p`). Every step here was run
against the v0.2.4 commit.

The pytest suite (106 cases) covers each component in isolation with
mocks. This playbook complements that by exercising the wire formats,
signed relay calls, and persistence end to end.

## Prerequisites

- `uv` on `$PATH`.
- The `comm-os-relay` and `apps/comm-os/backend` virtualenvs synced
  (`uv sync --extra dev` in each).
- Three free TCP ports: `8766` for the relay, `8770` for alice, `8771`
  for bob.

## Layout

```
relay  (port 8766, comm-os-relay/data/relay.sqlite)
alice  (port 8770, apps/comm-os/backend/data/alice.sqlite, RELAY_URL points at the relay)
bob    (port 8771, apps/comm-os/backend/data/bob.sqlite,   RELAY_URL points at the relay)
```

## 1. Start a clean stack

```bash
# Terminal 1 — relay
cd comm-os-relay
rm -f data/*.sqlite*
uv run fastapi dev src/relay/main.py --port 8766

# Terminal 2 — alice
cd apps/comm-os/backend
rm -f data/alice.sqlite*
DATABASE_URL=sqlite:///./data/alice.sqlite \
RELAY_URL=http://127.0.0.1:8766 \
uv run fastapi dev src/app/main.py --port 8770

# Terminal 3 — bob
cd apps/comm-os/backend
rm -f data/bob.sqlite*
DATABASE_URL=sqlite:///./data/bob.sqlite \
RELAY_URL=http://127.0.0.1:8766 \
uv run fastapi dev src/app/main.py --port 8771
```

Verify all three respond to health:

```
curl -sS http://127.0.0.1:8766/health
curl -sS http://127.0.0.1:8770/api/health
curl -sS http://127.0.0.1:8771/api/health
```

## 2. Identity bootstrap and bundle publication

```bash
curl -sS -X POST http://127.0.0.1:8770/api/identity/init \
  -H 'Content-Type: application/json' \
  -d '{"username":"alice_p","display_name":"Alice Pilot"}'

curl -sS -X POST http://127.0.0.1:8771/api/identity/init \
  -H 'Content-Type: application/json' \
  -d '{"username":"bob_p","display_name":"Bob Pilot"}'

curl -sS -X POST http://127.0.0.1:8770/api/identity/publish
curl -sS -X POST http://127.0.0.1:8771/api/identity/publish
```

Expect: each `init` returns `201` with the identity public keys and a
random 14-bit registration id; each `publish` returns `200` with
`one_time_prekey_count: 100`. The relay should report 100 OPKs and 0
pending messages for both usernames.

## 3. Mutual contacts

```bash
curl -sS -X POST http://127.0.0.1:8770/api/contacts \
  -H 'Content-Type: application/json' -d '{"username":"bob_p"}'

curl -sS -X POST http://127.0.0.1:8771/api/contacts \
  -H 'Content-Type: application/json' -d '{"username":"alice_p"}'
```

Both return `201`. Each side fetched the other's bundle from the relay
and verified the signed pre-key signature against the published
signing key, so each user's local OPK count drops by 1 at the relay.

## 4. 1:1 conversation

```bash
curl -sS -X POST http://127.0.0.1:8770/api/conversations/bob_p/messages \
  -H 'Content-Type: application/json' -d '{"body":"hola bob"}'

curl -sS -X POST http://127.0.0.1:8771/api/conversations/pull
curl -sS http://127.0.0.1:8771/api/conversations/alice_p/messages
```

Expect bob's pull to return `decrypted: 1, skipped: 0`. Bob's history
shows the incoming message. Reply from bob, alice pulls, alice's
history mirrors. A 5x5 ping-pong follow-up should leave both sides with
identical 12-message transcripts in opposite directions.

## 5. Workspace, channel, group message

```bash
WS_ID=$(curl -sS -X POST http://127.0.0.1:8770/api/workspaces \
  -H 'Content-Type: application/json' \
  -d '{"name":"Empresa SA"}' | jq -r .id)

curl -sS -X POST "http://127.0.0.1:8770/api/workspaces/$WS_ID/members" \
  -H 'Content-Type: application/json' -d '{"username":"bob_p"}'

CH_ID=$(curl -sS -X POST "http://127.0.0.1:8770/api/workspaces/$WS_ID/channels" \
  -H 'Content-Type: application/json' \
  -d '{"name":"general"}' | jq -r .id)

curl -sS -X POST "http://127.0.0.1:8770/api/channels/$CH_ID/members" \
  -H 'Content-Type: application/json' -d '{"username":"bob_p"}'

curl -sS -X POST "http://127.0.0.1:8770/api/channels/$CH_ID/messages" \
  -H 'Content-Type: application/json' -d '{"body":"hola canal"}'

curl -sS -X POST http://127.0.0.1:8771/api/conversations/pull
curl -sS http://127.0.0.1:8771/api/workspaces
curl -sS "http://127.0.0.1:8771/api/channels/$CH_ID/messages"
```

Expect alice's send to report `delivered_to: ["bob_p"]` and
`skdm_sent_to: ["bob_p"]`. Bob's pull returns `decrypted: 2` (the SKDM
plus the channel ciphertext). Bob's app auto-creates the workspace
"Empresa SA" with alice as owner, the channel "#general", and the
matching member rows. Bob's channel history shows the incoming
"hola canal".

A reply from bob in the same channel should mirror back to alice on her
next pull.

## 6. Sender key rotation on member removal

A second send from alice with bob still in `distributed_to` should
report `skdm_sent_to: []`:

```bash
curl -sS -X POST "http://127.0.0.1:8770/api/channels/$CH_ID/messages" \
  -H 'Content-Type: application/json' \
  -d '{"body":"segundo mensaje, sin SKDM nuevo"}'
```

Now alice removes bob and re-adds him. The removal triggers a fresh
sender state (new `distribution_id`, new chain key, `distributed_to`
reset). The next send must re-deliver an SKDM:

```bash
curl -sS -X DELETE "http://127.0.0.1:8770/api/workspaces/$WS_ID/members/bob_p"

curl -sS -X POST "http://127.0.0.1:8770/api/workspaces/$WS_ID/members" \
  -H 'Content-Type: application/json' -d '{"username":"bob_p"}'
curl -sS -X POST "http://127.0.0.1:8770/api/channels/$CH_ID/members" \
  -H 'Content-Type: application/json' -d '{"username":"bob_p"}'

curl -sS -X POST "http://127.0.0.1:8770/api/channels/$CH_ID/messages" \
  -H 'Content-Type: application/json' \
  -d '{"body":"despues de rotar la sender key"}'
```

The post-rotation send should report `skdm_sent_to: ["bob_p"]`. Bob's
pull returns `decrypted: 3` (the pre-rotation message that was queued,
the new SKDM, and the post-rotation channel ciphertext). His channel
history mirrors alice's exactly.

## 7. Pre-key refill

With `threshold: 20, target: 100` and 99 OPKs at the relay, the refill
endpoint skips with reason `above_threshold`. Forcing
`threshold: 150, target: 200` generates fresh OPKs and republishes:

```bash
curl -sS -X POST http://127.0.0.1:8770/api/identity/refill-prekeys \
  -H 'Content-Type: application/json' -d '{}'

curl -sS -X POST http://127.0.0.1:8770/api/identity/refill-prekeys \
  -H 'Content-Type: application/json' \
  -d '{"threshold":150,"target":200}'

curl -sS http://127.0.0.1:8766/bundle/alice_p/stats
```

The relay reports `200` OPKs after the forced refill.

Note: `/api/identity/refill-prekeys` calls the public `/bundle/.../stats`
endpoint on the relay, which is rate-limited to 30 reads / minute per
IP. Hammering bundle reads for any reason consumes the same bucket.

## 8. Recovery phrase round-trip (optional)

```bash
curl -sS http://127.0.0.1:8770/api/identity/recovery-phrase
```

Returns the 24-word BIP39 mnemonic. To validate end to end without
losing alice's state, the suggested protocol is:

1. Capture the phrase.
2. Stop alice, delete `data/alice.sqlite*`, restart alice.
3. `POST /api/identity/restore` with the captured phrase, a username,
   and a display name.
4. `GET /api/identity/me` should return the same identity public key
   and registration id as before the wipe.
5. `POST /api/identity/publish` succeeds because the relay's stored
   signing key for that username matches the freshly derived one.

This step is destructive to the alice DB; pytest covers the same path
in `tests/test_routers_identity.py::test_restore_yields_same_keys_on_fresh_db`.

## Tear-down

```bash
pkill -f "fastapi dev"

rm -f comm-os-relay/data/*.sqlite*
rm -f apps/comm-os/backend/data/*.sqlite*
```

## What this pilot exercised

- Real Ed25519 signatures on every relay call, verified by the relay.
- Real X3DH active and passive against fresh bundles fetched over HTTP.
- Real Double Ratchet 1:1 sessions across 12 user messages.
- Real Sender Keys group encryption with SKDM fan-out and group
  decryption end to end.
- Auto-create of workspace + channel + member rows on the receiver
  side from SKDM metadata.
- Rotation of `MyChannelKey` on member removal, validated by observing
  `skdm_sent_to` flip from `[]` back to `["bob_p"]` after the rotation.
- Pre-key refill skip path and force-refill path against the live
  relay.
- BIP39 recovery phrase exposed and round-tripped (when the optional
  destructive step is run).

## Known gaps still uncovered

- Rotation only fires on the local sender. If carla also sends in the
  same channel, her chain does not rotate when alice removes bob until
  she observes the membership change.
- No multi-device per-sender state replication.
- No persistent rate-limit bucket on the relay.
- Push when the app window is closed depends on a Forger desktop
  platform change.
