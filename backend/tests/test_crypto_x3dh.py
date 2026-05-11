from __future__ import annotations

import pytest

from app.crypto import (
    derive_active,
    derive_passive,
    generate_identity,
    generate_one_time_prekeys,
    generate_signed_prekey,
)


def _build_bob_bundle():
    bob = generate_identity()
    spk = generate_signed_prekey(bob.signing_private_key, key_id=1)
    opks = generate_one_time_prekeys(1)
    return bob, spk, opks[0]


def test_active_passive_symmetry_with_opk():
    alice = generate_identity()
    bob, spk, opk = _build_bob_bundle()

    active = derive_active(
        own_identity_private=alice.identity_private_key,
        own_identity_public=alice.identity_public_key,
        contact_identity_public=bob.identity_public_key,
        contact_signed_prekey_public=spk.public_key,
        contact_one_time_prekey_public=opk.public_key,
        contact_one_time_prekey_id=opk.key_id,
    )

    bob_secret = derive_passive(
        own_identity_private=bob.identity_private_key,
        own_signed_prekey_private=spk.private_key,
        own_one_time_prekey_private=opk.private_key,
        contact_identity_public=alice.identity_public_key,
        contact_ephemeral_public=active.ephemeral_public_key,
    )

    assert active.shared_secret == bob_secret
    assert len(active.shared_secret) == 32
    assert active.used_one_time_prekey_id == opk.key_id


def test_active_passive_symmetry_without_opk():
    alice = generate_identity()
    bob, spk, _opk = _build_bob_bundle()

    active = derive_active(
        own_identity_private=alice.identity_private_key,
        own_identity_public=alice.identity_public_key,
        contact_identity_public=bob.identity_public_key,
        contact_signed_prekey_public=spk.public_key,
    )

    bob_secret = derive_passive(
        own_identity_private=bob.identity_private_key,
        own_signed_prekey_private=spk.private_key,
        own_one_time_prekey_private=None,
        contact_identity_public=alice.identity_public_key,
        contact_ephemeral_public=active.ephemeral_public_key,
    )

    assert active.shared_secret == bob_secret
    assert active.used_one_time_prekey_id is None


def test_distinct_identities_yield_distinct_secrets():
    bob, spk, opk = _build_bob_bundle()

    alice = generate_identity()
    eve = generate_identity()

    alice_active = derive_active(
        own_identity_private=alice.identity_private_key,
        own_identity_public=alice.identity_public_key,
        contact_identity_public=bob.identity_public_key,
        contact_signed_prekey_public=spk.public_key,
        contact_one_time_prekey_public=opk.public_key,
        contact_one_time_prekey_id=opk.key_id,
    )
    eve_active = derive_active(
        own_identity_private=eve.identity_private_key,
        own_identity_public=eve.identity_public_key,
        contact_identity_public=bob.identity_public_key,
        contact_signed_prekey_public=spk.public_key,
        contact_one_time_prekey_public=opk.public_key,
        contact_one_time_prekey_id=opk.key_id,
    )

    assert alice_active.shared_secret != eve_active.shared_secret


def test_associated_data_is_initiator_then_responder():
    alice = generate_identity()
    bob, spk, opk = _build_bob_bundle()

    active = derive_active(
        own_identity_private=alice.identity_private_key,
        own_identity_public=alice.identity_public_key,
        contact_identity_public=bob.identity_public_key,
        contact_signed_prekey_public=spk.public_key,
        contact_one_time_prekey_public=opk.public_key,
        contact_one_time_prekey_id=opk.key_id,
    )

    expected = alice.identity_public_key + bob.identity_public_key
    assert active.associated_data == expected


def test_inconsistent_opk_arguments_raise():
    alice = generate_identity()
    bob, spk, opk = _build_bob_bundle()

    with pytest.raises(ValueError):
        derive_active(
            own_identity_private=alice.identity_private_key,
            own_identity_public=alice.identity_public_key,
            contact_identity_public=bob.identity_public_key,
            contact_signed_prekey_public=spk.public_key,
            contact_one_time_prekey_public=opk.public_key,
            contact_one_time_prekey_id=None,
        )

    with pytest.raises(ValueError):
        derive_active(
            own_identity_private=alice.identity_private_key,
            own_identity_public=alice.identity_public_key,
            contact_identity_public=bob.identity_public_key,
            contact_signed_prekey_public=spk.public_key,
            contact_one_time_prekey_public=None,
            contact_one_time_prekey_id=opk.key_id,
        )
