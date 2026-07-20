"""algovoi-keystone: verify agentic trust artifacts end to end.

Public API:
    # keystone chains
    from algovoi_keystone import verify_chain, ChainResult, KeystoneError
    # agent passports (client half: present + verify offline)
    from algovoi_keystone import verify_passport, PassportVerdict, load_credential
"""
from .passport import (
    DecodedPassport,
    PassportError,
    PassportVerdict,
    a2a_message_metadata,
    decode_passport,
    fetch_crl,
    kid_for_key,
    load_credential,
    resolve_keys_from_wellknown,
    verify_passport,
    x402_headers,
)
from .verify import (
    AssertionResult,
    ChainResult,
    KeystoneError,
    LinkResult,
    scope_contains,
    verify_chain,
)

__all__ = [
    # keystone chains
    "verify_chain", "ChainResult", "LinkResult", "AssertionResult",
    "scope_contains", "KeystoneError",
    # agent passports
    "verify_passport", "PassportVerdict", "DecodedPassport", "decode_passport",
    "PassportError", "kid_for_key", "load_credential", "x402_headers",
    "a2a_message_metadata", "resolve_keys_from_wellknown", "fetch_crl",
]
__version__ = "0.2.2"
