"""CommOs cryptographic module.

Owns all key material and protocol state. Other modules treat this as an
opaque service and never inspect raw bytes.
"""

from app.crypto.identity import GeneratedIdentity, generate_identity

__all__ = ["GeneratedIdentity", "generate_identity"]
