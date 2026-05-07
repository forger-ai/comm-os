from __future__ import annotations

import secrets

import pytest

from app.crypto import (
    PHRASE_WORDS,
    SEED_BYTES,
    derive_identity_from_seed,
    generate_identity,
    phrase_from_seed,
    seed_from_phrase,
)


def test_seed_round_trip_through_phrase():
    seed = secrets.token_bytes(SEED_BYTES)
    phrase = phrase_from_seed(seed)
    assert len(phrase.split()) == PHRASE_WORDS
    assert seed_from_phrase(phrase) == seed


def test_phrase_is_normalized_on_decode():
    seed = secrets.token_bytes(SEED_BYTES)
    phrase = phrase_from_seed(seed)
    weird = "  " + phrase.upper().replace(" ", "\n  ") + "  "
    assert seed_from_phrase(weird) == seed


def test_invalid_phrase_word_count_raises():
    with pytest.raises(ValueError, match="must have 24 words"):
        seed_from_phrase("abandon abandon abandon")


def test_invalid_phrase_checksum_raises():
    bad = " ".join(["abandon"] * 23 + ["zoo"])
    with pytest.raises(ValueError, match="checksum"):
        seed_from_phrase(bad)


def test_seed_derivation_is_deterministic():
    seed = secrets.token_bytes(SEED_BYTES)
    a = derive_identity_from_seed(seed)
    b = derive_identity_from_seed(seed)
    assert a.identity_private_key == b.identity_private_key
    assert a.identity_public_key == b.identity_public_key
    assert a.signing_private_key == b.signing_private_key
    assert a.signing_public_key == b.signing_public_key
    assert a.registration_id == b.registration_id


def test_distinct_seeds_yield_distinct_keys():
    a = derive_identity_from_seed(secrets.token_bytes(SEED_BYTES))
    b = derive_identity_from_seed(secrets.token_bytes(SEED_BYTES))
    assert a.identity_public_key != b.identity_public_key
    assert a.signing_public_key != b.signing_public_key


def test_generate_identity_returns_seed_that_round_trips():
    fresh = generate_identity()
    assert len(fresh.seed) == SEED_BYTES
    derived = derive_identity_from_seed(fresh.seed)
    assert derived.identity_public_key == fresh.identity_public_key
    assert derived.signing_public_key == fresh.signing_public_key
    assert derived.registration_id == fresh.registration_id


def test_phrase_restore_yields_same_identity():
    fresh = generate_identity()
    phrase = phrase_from_seed(fresh.seed)
    seed_back = seed_from_phrase(phrase)
    restored = derive_identity_from_seed(seed_back)
    assert restored.identity_public_key == fresh.identity_public_key
    assert restored.signing_public_key == fresh.signing_public_key
    assert restored.registration_id == fresh.registration_id


def test_seed_length_validation():
    with pytest.raises(ValueError, match="32 bytes"):
        derive_identity_from_seed(b"\x00" * 31)
    with pytest.raises(ValueError, match="32 bytes"):
        phrase_from_seed(b"\x00" * 31)
