"""Tests for the agent-passport client.

The mint helper below reproduces the issuer's envelope byte-for-byte (same payload shape,
same ``rfc8785.dumps`` canonicalisation, same base64url envelope) using stock
``pqcrypto`` + ``rfc8785`` -- exactly what the rails issuer does. So a credential minted
here is indistinguishable from one the deployed issuer emits, and verifying it exercises
the real client path.

Runnable two ways:
    pytest test_passport.py
    python test_passport.py        # plain-assert runner, exit 0 on success
"""
from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone

import rfc8785
from pqcrypto.sign.falcon_1024 import generate_keypair, sign

from algovoi_keystone import passport as pp

_TS_FMT = "%Y-%m-%dT%H:%M:%SZ"


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def mint(sk, pk, *, agent_did="did:key:z6MkAgent", scopes=("pay:invoice",),
         spend_limit=1_000_000, window="per_day", ttl_secs=3600, issued=None,
         passport_id="11111111-1111-1111-1111-111111111111", issuer_did=None):
    """Reproduce the rails issuer's credential exactly (see gateway passport router)."""
    now = (issued or datetime.now(timezone.utc)).replace(microsecond=0)
    kid = hashlib.sha256(pk).hexdigest()[:16]
    payload = {
        "type": "agent_passport",
        "version": "1",
        "passport_id": passport_id,
        "agent_did": agent_did,
        "scopes": list(scopes),
        "spend_limit_microusd": spend_limit,
        "spend_window": window,
        "issuer_did": issuer_did or f"did:key:passport-{kid}",
        "kid": kid,
        "issued_at": now.strftime(_TS_FMT),
        "expires_at": (now + timedelta(seconds=ttl_secs)).strftime(_TS_FMT),
    }
    sig = sign(sk, rfc8785.dumps(payload))
    env = {"payload": payload, "alg": "Falcon-1024", "kid": kid, "sig": _b64u(sig)}
    cred = _b64u(json.dumps(env, separators=(",", ":"), sort_keys=True).encode())
    return cred, kid, payload


# -- happy path --------------------------------------------------------------------------

def test_active_verifies_offline():
    pk, sk = generate_keypair()
    cred, kid, _ = mint(sk, pk)
    v = pp.verify_passport(cred, issuer_keys={kid: pk}, crl={"revoked": []})
    assert v.verified is True and v.status == "active", v
    assert bool(v) is True
    assert v.agent_did == "did:key:z6MkAgent"
    assert v.scopes == ("pay:invoice",)


def test_scope_and_agent_assertions_pass():
    pk, sk = generate_keypair()
    cred, kid, _ = mint(sk, pk, scopes=("pay:invoice", "refund"))
    v = pp.verify_passport(cred, issuer_keys={kid: pk}, crl={"revoked": []},
                           required_scope="refund", expected_agent_did="did:key:z6MkAgent")
    assert v.verified, v


def test_key_accepted_as_base64_and_bytes():
    # loop several keypairs so the url-safe (-/_) decode branch is exercised deterministically
    saw_urlsafe_special = False
    for _ in range(8):
        pk, sk = generate_keypair()
        cred, kid, _ = mint(sk, pk)
        u = _b64u(pk)
        if "-" in u or "_" in u:
            saw_urlsafe_special = True
        for form in (pk, base64.b64encode(pk).decode(), u):
            v = pp.verify_passport(cred, issuer_keys={kid: form}, crl={"revoked": []})
            assert v.verified, (form.__class__, u[:8], v)
    assert saw_urlsafe_special, "expected at least one url-safe key containing - or _"


def test_callable_resolver():
    pk, sk = generate_keypair()
    cred, kid, _ = mint(sk, pk)
    v = pp.verify_passport(cred, issuer_keys=lambda k, d: pk, crl={"revoked": []})
    assert v.verified, v


# -- failure modes (each must fail closed / correctly) -----------------------------------

def test_tampered_payload_rejected():
    pk, sk = generate_keypair()
    cred, kid, _ = mint(sk, pk)
    # flip a byte inside the decoded envelope's payload, re-encode
    env = json.loads(pp._b64u_decode(cred))
    env["payload"]["spend_limit_microusd"] = 999_999_999
    tampered = _b64u(json.dumps(env, separators=(",", ":"), sort_keys=True).encode())
    v = pp.verify_passport(tampered, issuer_keys={kid: pk}, crl={"revoked": []})
    assert not v.verified and v.status == "invalid" and v.error_code == "TAMPERED_SIGNATURE", v


def test_wrong_key_mismatch():
    pk, sk = generate_keypair()
    other_pk, _ = generate_keypair()
    cred, kid, _ = mint(sk, pk)
    # supply a different key under the credential's kid -> binding check fails
    v = pp.verify_passport(cred, issuer_keys={kid: other_pk}, crl={"revoked": []})
    assert not v.verified and v.error_code == "KID_KEY_MISMATCH", v


def test_expired():
    pk, sk = generate_keypair()
    old = datetime.now(timezone.utc) - timedelta(days=2)
    cred, kid, _ = mint(sk, pk, issued=old, ttl_secs=3600)
    v = pp.verify_passport(cred, issuer_keys={kid: pk}, crl={"revoked": []})
    assert not v.verified and v.status == "expired" and v.error_code == "EXPIRED", v


def test_revoked_via_crl():
    pk, sk = generate_keypair()
    cred, kid, payload = mint(sk, pk)
    crl = {"kid": kid, "revoked": [payload["passport_id"]]}
    v = pp.verify_passport(cred, issuer_keys={kid: pk}, crl=crl)
    assert not v.verified and v.status == "revoked" and v.error_code == "REVOKED", v


def test_no_key_is_unverifiable_not_valid():
    pk, sk = generate_keypair()
    cred, _, _ = mint(sk, pk)
    v = pp.verify_passport(cred, issuer_keys=None, crl={"revoked": []})
    assert not v.verified and v.status == "unverifiable" and v.error_code == "UNRESOLVED_ISSUER_KEY", v


def test_missing_crl_fails_closed():
    pk, sk = generate_keypair()
    cred, kid, _ = mint(sk, pk)
    v = pp.verify_passport(cred, issuer_keys={kid: pk}, crl=None)  # revocation unknown
    assert not v.verified and v.status == "unverifiable" and v.error_code == "REVOCATION_CHECK_FAILED", v


def test_missing_crl_allowed_when_opted_out():
    pk, sk = generate_keypair()
    cred, kid, _ = mint(sk, pk)
    v = pp.verify_passport(cred, issuer_keys={kid: pk}, crl=None, require_revocation_check=False)
    assert v.verified and v.status == "active", v


def test_malformed_credential():
    v = pp.verify_passport("not-a-real-credential", issuer_keys={})
    assert not v.verified and v.status == "invalid" and v.error_code == "INVALID_CREDENTIAL", v


# -- present helpers ---------------------------------------------------------------------

def test_present_helpers():
    cred = "SOME.credential"
    assert pp.x402_headers(cred) == {"X-Agent-Passport": cred}
    md = pp.a2a_message_metadata(cred, {"trace": "abc"})
    assert md["algovoi.dev/agent-passport"] == cred and md["trace"] == "abc"
    # input not mutated
    base = {"x": 1}
    pp.a2a_message_metadata(cred, base)
    assert base == {"x": 1}


def test_resolve_keys_from_wellknown_with_injected_fetch():
    pk, sk = generate_keypair()
    kid = pp.kid_for_key(pk)
    doc = {"issuer": "did:web:x", "keys": [
        {"kid": "did:web:x#falcon-1024-1", "alg": "Falcon-1024",
         "public_key_b64": base64.b64encode(pk).decode()},
        {"kid": kid, "alg": "Falcon-1024", "public_key_b64": base64.b64encode(pk).decode()},
    ]}
    keys = pp.resolve_keys_from_wellknown("https://x", fetch=lambda url: json.dumps(doc).encode())
    assert kid in keys and keys[kid] == pk
    cred, _, _ = mint(sk, pk)
    v = pp.verify_passport(cred, issuer_keys=keys, crl={"revoked": []})
    assert v.verified, v


def _run():
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    passed = 0
    for fn in fns:
        fn()
        print(f"  ok  {fn.__name__}")
        passed += 1
    print(f"\n{passed}/{len(fns)} passport client tests passed")


if __name__ == "__main__":
    _run()
