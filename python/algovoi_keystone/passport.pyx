"""algovoi_keystone.passport -- offline client for AlgoVoi Agent Passports.

An Agent Passport is a Falcon-1024 (FIPS 206) signed credential that binds an agent DID to
a set of scopes, a spend bound, and an expiry, issued by a federated operator. The issuer
half runs inside the payment rails; this module is the *client* half an agent developer
needs:

  * PRESENT: an agent loads its passport and attaches it to an outbound A2A task or x402
    request (:func:`x402_headers`, :func:`a2a_message_metadata`, :func:`load_credential`).
  * VERIFY: a relying party checks a received passport fully OFFLINE, against the issuer's
    published key, with a stock trust base (``rfc8785`` + ``pqcrypto`` + stdlib) and no
    AlgoVoi service in the trust path (:func:`verify_passport`).

The credential is ``base64url(envelope)`` where
``envelope = {"payload": {...}, "alg": "Falcon-1024", "kid": <kid>, "sig": <b64url>}``.
The signature is a Falcon-1024 signature over the RFC 8785 (JCS) canonical bytes of the
payload. ``kid == sha256(public_key)[:16]`` (hex), which binds the key to the credential:
a verifier recomputes the kid from whatever key it resolves and refuses a mismatch, so a
swapped key can never validate.

Verification mirrors the issuer's own semantics exactly, returning one of:

    active | revoked | expired | invalid | unverifiable

``unverifiable`` is the fail-closed outcome: when the signature cannot be checked (no key
resolved) or revocation cannot be confirmed, the client refuses to assert validity rather
than defaulting to trust.
"""
from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone

# Falcon public key is 1793 bytes (FN-DSA / FIPS 206, Falcon-1024).
FALCON_1024_PUBLIC_KEY_BYTES = 1793
_ALG = "Falcon-1024"
_TS_FMT = "%Y-%m-%dT%H:%M:%SZ"

# Where a passport travels on the wire when an agent presents it.
X402_PASSPORT_HEADER = "X-Agent-Passport"
A2A_PASSPORT_METADATA_KEY = "algovoi.dev/agent-passport"

# Environment variable an agent can point at its own credential.
PASSPORT_ENV_VAR = "ALGOVOI_AGENT_PASSPORT"


class PassportError(Exception):
    """A passport credential is structurally malformed (not merely invalid)."""


@dataclass(frozen=True)
class DecodedPassport:
    """The parsed envelope of a passport, before any cryptographic check."""

    payload: dict
    alg: str
    kid: str | None
    sig: bytes
    # The exact canonical bytes the signature is computed over (RFC 8785 of payload).
    signed_bytes: bytes

    @property
    def agent_did(self) -> str | None:
        return self.payload.get("agent_did")

    @property
    def issuer_did(self) -> str | None:
        return self.payload.get("issuer_did")

    @property
    def scopes(self) -> tuple[str, ...]:
        return tuple(self.payload.get("scopes") or ())


@dataclass(frozen=True)
class PassportVerdict:
    """The outcome of verifying a passport. ``verified`` is True only for ``active``."""

    verified: bool
    status: str  # active | revoked | expired | invalid | unverifiable
    agent_did: str | None = None
    scopes: tuple[str, ...] = ()
    spend_limit_microusd: int | None = None
    spend_window: str | None = None
    issuer_did: str | None = None
    kid: str | None = None
    issued_at: str | None = None
    expires_at: str | None = None
    error_code: str | None = None
    error_message: str | None = None

    def __bool__(self) -> bool:  # `if verify_passport(...):`
        return self.verified


# -- base64url (no padding), matching the issuer's envelope encoding ----------------------

def _b64u_decode(s: str) -> bytes:
    s = s.strip()
    return base64.urlsafe_b64decode(s + "=" * ((-len(s)) % 4))


def _b64u_encode(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _load_crypto():
    """Lazily import the stock verification primitives.

    Kept out of module import so that presenting a passport (which needs neither) has no
    heavy dependency, and so the error is actionable when they are missing.
    """
    try:
        import rfc8785  # canonical JSON (RFC 8785 / JCS)
        from pqcrypto.sign.falcon_1024 import verify as falcon_verify  # FIPS 206
    except Exception as exc:  # noqa: BLE001
        raise PassportError(
            "passport verification needs 'rfc8785' and 'pqcrypto' "
            "(pip install 'algovoi-keystone[passport]')"
        ) from exc
    return rfc8785, falcon_verify


def kid_for_key(public_key: bytes) -> str:
    """The key id an issuer publishes for a public key: ``sha256(pk)[:16]`` (hex)."""
    return hashlib.sha256(public_key).hexdigest()[:16]


def _coerce_key(value) -> bytes:
    """Accept a Falcon public key as raw bytes or (standard or url-safe) base64 text.

    ``base64.b64decode`` defaults to ``validate=False``, which silently DROPS url-safe
    characters (``-`` / ``_``) instead of raising -- decoding a url-safe key to the wrong
    bytes. So detect url-safe input explicitly, and always pad before decoding.
    """
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if not isinstance(value, str):
        raise PassportError("issuer key must be bytes or base64 text")
    s = value.strip()
    pad = "=" * ((-len(s)) % 4)
    if "-" in s or "_" in s:
        return base64.urlsafe_b64decode(s + pad)
    try:
        return base64.b64decode(s + pad, validate=True)
    except Exception:  # noqa: BLE001
        return base64.urlsafe_b64decode(s + pad)


# -- decode ------------------------------------------------------------------------------

def decode_passport(credential: str) -> DecodedPassport:
    """Parse a credential envelope without verifying it. Raises :class:`PassportError`.

    Use this for display/inspection; it performs NO cryptographic check, so never treat a
    successfully decoded passport as trusted.
    """
    if not isinstance(credential, str) or not credential.strip():
        raise PassportError("credential must be a non-empty string")
    try:
        env = json.loads(_b64u_decode(credential))
    except Exception as exc:  # noqa: BLE001
        raise PassportError(f"malformed credential envelope: {exc}") from exc
    if not isinstance(env, dict):
        raise PassportError("credential envelope is not an object")
    payload = env.get("payload")
    if not isinstance(payload, dict):
        raise PassportError("credential payload is not an object")
    try:
        sig = _b64u_decode(env["sig"])
    except Exception as exc:  # noqa: BLE001
        raise PassportError(f"credential signature is not base64url: {exc}") from exc

    rfc8785, _ = _load_crypto()
    signed_bytes = rfc8785.dumps(payload)
    return DecodedPassport(
        payload=payload,
        alg=env.get("alg", ""),
        kid=env.get("kid"),
        sig=sig,
        signed_bytes=signed_bytes,
    )


# -- expiry / revocation helpers ---------------------------------------------------------

def _is_expired(expires_at: str | None, now: datetime) -> bool:
    if not expires_at:
        return True
    try:
        exp = datetime.strptime(expires_at, _TS_FMT).replace(tzinfo=timezone.utc)
    except Exception:  # noqa: BLE001
        return True
    return now >= exp


def _revoked_ids(crl) -> set[str] | None:
    """Normalise a CRL argument to a set of revoked passport ids, or None if absent.

    Accepts the ``/passport/crl/<kid>.json`` document ``{"revoked": [...]}``, a bare list/
    set of ids, or None (revocation status unknown).
    """
    if crl is None:
        return None
    if isinstance(crl, dict):
        revoked = crl.get("revoked", [])
    else:
        revoked = crl
    try:
        return {str(x) for x in revoked}
    except TypeError as exc:
        raise PassportError("crl must be a mapping with 'revoked', a list, or None") from exc


# -- verify ------------------------------------------------------------------------------

def verify_passport(
    credential: str,
    *,
    issuer_keys=None,
    crl=None,
    required_scope: str | None = None,
    expected_agent_did: str | None = None,
    require_revocation_check: bool = True,
    now: datetime | None = None,
) -> PassportVerdict:
    """Verify a passport OFFLINE and return a :class:`PassportVerdict`.

    This function performs no network I/O: resolve the issuer key(s) and CRL up front (see
    :func:`resolve_keys_from_wellknown` and :func:`fetch_crl`) and pass them in, or pin them
    from a local trust store. That keeps the trust base auditable and the verification
    reproducible with no issuer contact.

    Args:
        credential: the ``base64url`` passport as presented by the agent.
        issuer_keys: how to obtain the issuer's Falcon public key. One of
            * a mapping ``{kid: key}`` (key as raw bytes or base64 text),
            * a single key (bytes / base64 text) when you already trust one issuer,
            * a callable ``resolver(kid, issuer_did) -> key | None``,
            * ``None`` -> the signature cannot be checked and the verdict is
              ``unverifiable`` (fail closed).
        crl: revocation data (the CRL document, a list of revoked ids, or ``None``).
        required_scope: if set, the passport must grant this scope.
        expected_agent_did: if set, the passport must be bound to this agent DID.
        require_revocation_check: when True (default), a passport whose revocation status
            cannot be confirmed is ``unverifiable``. Set False only when you have an
            out-of-band reason not to check revocation.
        now: current time (UTC); defaults to ``datetime.now(timezone.utc)``. Injectable for
            deterministic tests.

    The kid carried in the credential is checked against ``sha256(pk)[:16]`` of the resolved
    key, so a key that does not match the credential's kid is rejected as ``invalid`` even
    if it would otherwise verify the signature.
    """
    now = now or datetime.now(timezone.utc)

    # 1. structural decode
    try:
        dec = decode_passport(credential)
    except PassportError as exc:
        return PassportVerdict(
            verified=False, status="invalid",
            error_code="INVALID_CREDENTIAL", error_message=str(exc),
        )

    payload = dec.payload
    kid = dec.kid
    agent_did = dec.agent_did
    scopes = dec.scopes
    issuer_did = dec.issuer_did
    expires_at = payload.get("expires_at")
    issued_at = payload.get("issued_at")

    def _fail(status: str, code: str, msg: str) -> PassportVerdict:
        return PassportVerdict(
            verified=False, status=status, agent_did=agent_did, scopes=scopes,
            spend_limit_microusd=payload.get("spend_limit_microusd"),
            spend_window=payload.get("spend_window"), issuer_did=issuer_did, kid=kid,
            issued_at=issued_at, expires_at=expires_at,
            error_code=code, error_message=msg,
        )

    if dec.alg and dec.alg != _ALG:
        return _fail("invalid", "UNSUPPORTED_ALG", f"unsupported alg {dec.alg!r}")

    # 2. resolve the issuer public key for this kid
    try:
        pk = _resolve_key(issuer_keys, kid, issuer_did)
    except PassportError as exc:
        return _fail("invalid", "INVALID_CREDENTIAL", str(exc))
    if pk is None:
        # fail closed: without a key we cannot check authenticity
        return _fail(
            "unverifiable", "UNRESOLVED_ISSUER_KEY",
            "no issuer key available to verify the signature",
        )
    if len(pk) != FALCON_1024_PUBLIC_KEY_BYTES:
        return _fail("invalid", "BAD_ISSUER_KEY",
                     f"issuer key is {len(pk)} bytes, expected {FALCON_1024_PUBLIC_KEY_BYTES}")

    # 3. bind the key to the credential: kid must be sha256(pk)[:16]
    if kid and kid_for_key(pk) != kid:
        return _fail("invalid", "KID_KEY_MISMATCH",
                     "resolved key does not match the credential kid")

    # 4. signature over the RFC 8785 canonical bytes (bool-checked; pqcrypto does not raise)
    _, falcon_verify = _load_crypto()
    try:
        sig_ok = bool(falcon_verify(pk, dec.signed_bytes, dec.sig))
    except Exception:  # noqa: BLE001
        sig_ok = False
    if not sig_ok:
        return _fail("invalid", "TAMPERED_SIGNATURE", "signature verification failed")

    # 5. expiry
    if _is_expired(expires_at, now):
        return _fail("expired", "EXPIRED", "credential has expired")

    # 6. revocation -- fail closed
    revoked = _revoked_ids(crl)
    passport_id = str(payload.get("passport_id") or "")
    if revoked is None:
        if require_revocation_check:
            return _fail("unverifiable", "REVOCATION_CHECK_FAILED",
                         "could not confirm revocation status")
    elif not passport_id:
        # A CRL was supplied but this credential carries no passport_id, so its
        # revocation status cannot be confirmed against the list. Previously this
        # fell through to 'active' -- an id-less credential was permanently
        # unrevocable. Fail closed when a revocation check is required.
        if require_revocation_check:
            return _fail("unverifiable", "REVOCATION_ID_MISSING",
                         "credential has no passport_id to check against the CRL")
    elif passport_id in revoked:
        return _fail("revoked", "REVOKED", "credential has been revoked")

    # 7. caller assertions (the signature already held, so status stays 'active')
    if expected_agent_did and expected_agent_did != agent_did:
        return _fail("active", "AGENT_MISMATCH", "agent_did does not match expected")
    if required_scope and required_scope not in scopes:
        return _fail("active", "SCOPE_NOT_GRANTED", f"scope {required_scope!r} not granted")

    return PassportVerdict(
        verified=True, status="active", agent_did=agent_did, scopes=scopes,
        spend_limit_microusd=payload.get("spend_limit_microusd"),
        spend_window=payload.get("spend_window"), issuer_did=issuer_did, kid=kid,
        issued_at=issued_at, expires_at=expires_at,
    )


def _resolve_key(issuer_keys, kid, issuer_did) -> bytes | None:
    if issuer_keys is None:
        return None
    if callable(issuer_keys):
        got = issuer_keys(kid, issuer_did)
        return _coerce_key(got) if got is not None else None
    if isinstance(issuer_keys, dict):
        got = issuer_keys.get(kid)
        if got is None and issuer_did is not None:
            got = issuer_keys.get(issuer_did)
        return _coerce_key(got) if got is not None else None
    # a single key value for a single trusted issuer
    return _coerce_key(issuer_keys)


# -- opt-in resolvers (the ONLY functions here that touch the network) -------------------

def resolve_keys_from_wellknown(issuer_url: str, *, fetch=None, timeout: float = 6.0) -> dict:
    """Fetch ``<issuer_url>/.well-known/pqc-keys.json`` and return ``{kid: pk_bytes}``.

    This is a convenience for online use. For a strictly offline trust base, pin the key
    once and pass it to :func:`verify_passport` directly. ``fetch`` may be injected (a
    callable ``url -> bytes``) for tests or to route through your own HTTP client.
    """
    doc = _get_json(issuer_url.rstrip("/") + "/.well-known/pqc-keys.json", fetch, timeout)
    out: dict[str, bytes] = {}
    for key in doc.get("keys", []) or []:
        if key.get("alg") != _ALG:
            continue
        pk_b64 = key.get("public_key_b64")
        k_kid = key.get("kid")
        if pk_b64 and k_kid:
            try:
                out[str(k_kid)] = base64.b64decode(pk_b64)
            except Exception:  # noqa: BLE001
                continue
    return out


def fetch_crl(issuer_url: str, kid: str, *, fetch=None, timeout: float = 6.0) -> dict:
    """Fetch the revocation list ``<issuer_url>/passport/crl/<kid>.json``."""
    return _get_json(f"{issuer_url.rstrip('/')}/passport/crl/{kid}.json", fetch, timeout)


def _get_json(url: str, fetch, timeout: float) -> dict:
    if fetch is not None:
        raw = fetch(url)
    else:
        import urllib.request  # noqa: PLC0415
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # nosec B310 (https issuer)
            raw = resp.read()
    doc = json.loads(raw)
    if not isinstance(doc, dict):
        raise PassportError(f"{url} did not return a JSON object")
    return doc


# -- present (agent side) ----------------------------------------------------------------

def load_credential(source: str | None = None) -> str:
    """Load an agent's own passport credential.

    ``source`` may be a path to a file whose contents are the credential; if omitted, the
    credential is read from the :data:`PASSPORT_ENV_VAR` environment variable.
    """
    if source:
        from pathlib import Path  # noqa: PLC0415
        return Path(source).read_text(encoding="utf-8").strip()
    import os  # noqa: PLC0415
    cred = os.environ.get(PASSPORT_ENV_VAR, "").strip()
    if not cred:
        raise PassportError(
            f"no credential given and {PASSPORT_ENV_VAR} is unset"
        )
    return cred


def x402_headers(credential: str) -> dict:
    """HTTP header(s) that present a passport on an x402 request."""
    return {X402_PASSPORT_HEADER: credential}


def a2a_message_metadata(credential: str, metadata: dict | None = None) -> dict:
    """Return A2A message metadata carrying the passport under a namespaced key.

    Pass an existing ``metadata`` mapping to extend it (a copy is returned; the input is
    not mutated), or omit it to get a fresh one.
    """
    out = dict(metadata or {})
    out[A2A_PASSPORT_METADATA_KEY] = credential
    return out
