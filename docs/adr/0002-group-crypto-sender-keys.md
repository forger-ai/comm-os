# ADR 0002 — Group crypto: Sender Keys

- Status: Accepted
- Date: 2026-05-08
- Scope: Backend group-message confidentiality and sender authentication for Fase 2 (workspaces and channels).

## Context

Fase 2 introduces multi-party messages: a single sender writes a message that several channel members must be able to read. The 1:1 Double Ratchet from Fase 1 does not scale here — sending to N members would require N separate encryptions and N separate ratchets per message. We need a group-key construction.

Two approaches are realistic:

- **Sender Keys (Signal-style).** Each sender maintains a sender chain per channel: a 32-byte chain key that ratchets per message and a separate Ed25519 signing key for authorship. The chain key + signing public key + a distribution id are encrypted 1:1 to every channel member at first send and after rotations (a Sender Key Distribution Message, SKDM). Receivers decrypt their copy of the SKDM via their existing 1:1 Double Ratchet session, then use the chain key to decrypt subsequent group messages from that sender.

- **MLS (Messaging Layer Security, RFC 9420).** Native group key agreement with continuous key rotation, well-defined membership operations, and stronger forward secrecy on group operations. Designed for groups that grow into the thousands.

CommOs targets pyme teams of 5-30 members per channel. Group sizes stay small, message rates are modest, and the project already has 1:1 Double Ratchet sessions ready to ship SKDMs.

## Decision

Use **Sender Keys** for Fase 2 group encryption.

- Each channel member who sends to a channel maintains a `SenderKeyState` with a 32-byte `chain_key`, an Ed25519 signing keypair, a 16-byte random `distribution_id`, and a current `iteration` counter.
- Per-message encryption derives `message_key = HMAC-SHA256(chain_key, 0x01)` and advances `chain_key' = HMAC-SHA256(chain_key, 0x02)`. Both produce 32 bytes; the message key is used as an AES-256-GCM key with a fresh 12-byte random nonce prepended to the ciphertext.
- Each ciphertext is signed (Ed25519) over `distribution_id || iteration_be64 || ciphertext`. Receivers verify the signature against the signing public key the sender sent in their SKDM, which prevents any holder of the chain key from forging messages they did not author.
- An SKDM is the public snapshot `{ distribution_id, iteration, chain_key, signing_public_key }`, encrypted in the existing 1:1 Double Ratchet session for delivery to a single recipient.

## Rationale

- **Reuses what we already have.** The 1:1 Double Ratchet sessions handle SKDM delivery without protocol changes.
- **Right-sized for pymes.** A 30-member channel sends 30 SKDMs on first message and one ciphertext per subsequent message. SKDMs are bounded; group messages are O(1) per send.
- **No new heavy dependency.** `pynacl` and `cryptography` already ship in the app. MLS would require a Rust-native binding (e.g., `mls-rs`, `openmls`) — same packaging concern that the original ADR 0001 uses to defer libsignal.
- **Composable with rotation.** Membership change is handled by retiring the old `distribution_id` and minting a new one; remaining members re-distribute via fresh SKDMs.

## Alternatives considered

### A. MLS via mls-rs / openmls

Better forward secrecy, native group operations, designed for large groups. Rejected for v0.2.x because:

- Adds a Rust-native binary we would have to ship per platform inside the Forger ZIP.
- Library APIs are still maturing in Python; bindings are thin and force protocol-state management we would have to wrap.
- Overkill for our pyme group sizes.

Kept as the documented migration path if CommOs ever targets channels above ~100 members or formal post-compromise guarantees become a hard requirement.

### B. Per-recipient 1:1 messages with no group key

Trivially correct: just send each channel message N times via existing Double Ratchet. Rejected because:

- O(N) work per send is fine for now but does not scale.
- Loses the "single ciphertext, fan-out by relay" property we will rely on once relay fan-out lands.

## Consequences

- A new `app.crypto.sender_keys` module holds all chain math; it is the only place that operates on chain keys, signing keys, and message keys for groups.
- Each send produces a `GroupCiphertext` and a list of SKDMs to ship 1:1 to channel members who do not yet have the current sender key.
- A receiver maintains a per-`(channel, sender, distribution_id)` `ReceiverState` with a chain key, a signing public key, a `next_iteration`, and a small bounded cache of skipped message keys for tolerance to mild reordering.

## Limits and known trade-offs

- **Forward secrecy is per-chain, not per-message.** A removed member who keeps their copy of the chain key can decrypt every channel message until the senders rotate. Mitigation: every membership removal triggers immediate rotation in every active sender's state.
- **No backward secrecy from joins.** A new member can read messages from the moment they receive the SKDM forward; messages predating their SKDM stay private to them. This matches Signal's group behavior.
- **Replay tolerance is bounded.** Out-of-order delivery is supported up to 256 iterations forward (for chain advancement) and 100 cached skipped keys backward. Beyond that a late message is dropped. These bounds are tunable.
- **No cross-device per-sender state.** If the local user has CommOs on two machines, each device maintains its own sender chain and its own `distribution_id`; receivers see them as two distinct senders. Multi-device sync is out of scope until the platform supports it.

## Validation gate

Before shipping group messaging in Fase 2:

1. Sender Keys round-trip: encrypt N=10 messages from alice, decrypt all 10 in order on bob and carol, plaintext matches.
2. Out-of-order within bounds: alice sends messages 0, 1, 2; bob receives them as 1, 0, 2; all decrypt correctly.
3. Signature gate: a tampered ciphertext or signature fails authentication, the chain does not advance.
4. Distinct senders do not interfere: alice and bob both send to the same channel; carol decrypts both streams correctly.
5. Serialize / restore: the receiver state survives a JSON round-trip without losing chain position.

If any step fails reproducibly, this ADR is revisited.
