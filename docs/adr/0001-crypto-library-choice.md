# ADR 0001 — Crypto library choice for CommOs

- Status: Accepted
- Date: 2026-05-07
- Scope: Backend cryptographic implementation for Fase 1 (DM 1:1) and Fase 2 (workspaces and channels).

## Context

CommOs encrypts every message and file end-to-end before it leaves the user's device. The backend is Python 3.12 + FastAPI running inside a Forger app. We need a concrete library choice for:

- Identity key generation (Curve25519).
- X3DH key agreement to bootstrap a session with a contact.
- Double Ratchet for ongoing message confidentiality and forward secrecy.
- Eventually, group messaging via Sender Keys or MLS for Fase 2.

The library has to package cleanly inside a Forger app ZIP, run on macOS arm64 and x64 (current `supported_platforms`), and avoid pulling a separate native build that the catalog cannot publish.

## Decision

Use a pure-Python stack on top of `libsodium`:

- `pynacl` for low-level primitives (Curve25519, Ed25519, AES-GCM via XSalsa20+Poly1305 alternatives, HKDF).
- `python-x3dh` (Syndace) for the X3DH handshake.
- `python-doubleratchet` (Syndace) for the ongoing session.

For Fase 2 group crypto, defer the decision until Fase 1 is operational. Sender Keys can be built on top of the same primitives; if Syndace's libraries do not cover the group case cleanly, evaluate either extending them or moving to a Rust sidecar with `libsignal` at that point.

## Rationale

- **No native build at install time.** `pynacl` ships precompiled wheels for darwin arm64 and x64. The Syndace libraries are pure Python on top. The Forger ZIP stays portable; `uv sync` resolves cleanly without a Rust toolchain.
- **Correctness of primitives.** `libsodium` is widely audited. Misuse risks are limited to how we sequence the protocol, not the math.
- **Protocol coverage out of the box.** `python-x3dh` and `python-doubleratchet` implement the protocol Signal published. Implementing Double Ratchet from scratch on top of `pynacl` was the alternative; it carries real risk of subtle correctness bugs.
- **Forger fits.** All crypto stays in the Python backend process. Keys live in the local SQLite database. The frontend never touches key material — it only reads plaintext after the backend decrypts.

## Alternatives considered

### A. Custom Double Ratchet on top of `pynacl`

Risk: cryptographic correctness. Implementing the ratchet correctly under all out-of-order, lost-message, and key-rotation scenarios is the kind of work that breaks silently in ways unit tests miss. Rejected unless Syndace's libraries fail integration.

### B. Rust sidecar with `libsignal`

Most battle-tested option. Rejected for v0.1.x because:

- Adds a separate native binary the Forger ZIP needs to ship per platform, complicating the release flow.
- Requires IPC between Python and the sidecar, increasing failure modes.
- Slower to iterate during Fase 1.

Kept as the documented fallback if Fase 1 integration testing reveals blockers in the Python libraries, or if Fase 2 group crypto cannot be expressed cleanly on top of them.

### C. MLS via `mls-rs` or `openmls`

Modern, better than Sender Keys for large groups, but:

- Same packaging concern as B (Rust binary).
- Overkill for the current pyme team size target (5-30 people per workspace).
- Reconsider only if we ever target workspaces above ~100 members.

## Consequences

- The backend gains a hard dependency on `pynacl`, `python-x3dh`, `python-doubleratchet`.
- The first integration test in Fase 1 must round-trip an X3DH + Double Ratchet exchange between two installations against a stub relay. If that test fails or is unstable, this ADR is revisited and option B becomes the path.
- The crypto module (`backend/src/app/crypto/`) is the only place that touches key material. Other modules treat it as an opaque service.

## Validation gate

Before declaring Fase 1 done, run an integration test that:

1. Generates two identities (alice, bob).
2. Publishes both pre-key bundles to a stub relay.
3. Has alice fetch bob's bundle and run X3DH.
4. Has alice send 10 messages to bob, with bob coming online to receive after each.
5. Has bob send 10 messages back, again with alice coming online out of order.
6. Verifies all messages decrypt to the original plaintext.

If any step fails reproducibly, the team revisits this ADR.

---

## Addendum — 2026-05-07: integration approach refined

Closer inspection of the installed `python-x3dh` (`x3dh.State` / `x3dh.BaseState`) and `python-doubleratchet` (`DoubleRatchet`, `DiffieHellmanRatchet`) reveals both libraries are designed around abstract base classes that own protocol state internally. Adoption requires subclassing, providing crypto-provider hooks, implementing `_publish_bundle`, and migrating identity / pre-key persistence behind the library's serialized state.

The CommOs backend already ships its own `Identity`, `PreKey`, `SignedPreKey`, `Contact`, and `Session` SQLModel tables (v0.1.1 and v0.1.2). Migrating those behind the library's state machine would invalidate three commits of clean schema work for limited cryptographic gain — the X3DH math is small and well-specified.

This addendum refines the original decision:

- **X3DH:** implement manually on top of `pynacl` primitives (`crypto_scalarmult` for X25519 DH) and `cryptography`'s `HKDF`. The `python-x3dh` library is **not** invoked at runtime. Our schema continues to own pre-key lifecycle (generation, rotation, OPK consumption).
- **Double Ratchet:** keep `python-doubleratchet`, which accepts an externally derived 32-byte `shared_secret` via `encrypt_initial_message` / `decrypt_initial_message`. We provide concrete subclasses for `KDF`, `AEAD`, `DiffieHellmanRatchet`, and `DoubleRatchet`. The ratchet state is serialized to an opaque BLOB stored in our `Session` table. (To be implemented in a follow-up commit.)
- **Validation gate** unchanged: round-trip 10x10 messages between two installations must succeed before declaring Fase 1 done.

### Consequences of the addendum

- `python-x3dh` is installed but unused at runtime. Revisit and drop after Fase 1 closes if it stays unused.
- The crypto correctness surface in our codebase grows by a small, focused module (`app.crypto.x3dh`) backed by unit tests for active/passive symmetry and AEAD authenticity. The Double Ratchet and chain-key state still come from a maintained library.
- If the validation gate fails, the documented fallback remains a Rust sidecar with `libsignal`.

