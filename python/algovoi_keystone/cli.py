"""`keystone` CLI.

Commands:
  keystone verify <chain.json>              prove a keystone chain composes
  keystone passport verify <credential>     verify an agent passport (offline)
  keystone passport inspect <credential>    decode a passport without trusting it
  keystone passport present <credential>    emit headers/metadata to present a passport

Exit code 0 on success (chain composes / passport active / decoded); 1 if broken or the
passport is not active; 2 on a malformed input or bad usage.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .verify import KeystoneError, verify_chain

_USAGE = (
    "usage:\n"
    "  keystone verify <chain.json>\n"
    "  keystone passport verify <credential> [--issuer-url URL] [--key KID=PK_B64]\n"
    "                                        [--keys FILE] [--crl FILE] [--scope S]\n"
    "                                        [--agent DID] [--no-revocation-check]\n"
    "  keystone passport inspect <credential>\n"
    "  keystone passport present <credential> (--x402 | --a2a)"
)


def _verify(path: str) -> int:
    try:
        chain = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        print(f"error: no such file: {path}", file=sys.stderr)
        return 2
    except json.JSONDecodeError as exc:
        print(f"error: {path} is not valid JSON: {exc}", file=sys.stderr)
        return 2

    try:
        r = verify_chain(chain)
    except KeystoneError as exc:
        print(f"error: malformed keystone chain: {exc}", file=sys.stderr)
        return 2

    arrow = "  ->  "
    print("keystone chain:", arrow.join(l.name for l in r.links))
    print("-" * 60)
    for l in r.links:
        mark = "OK  " if l.ok else "BAD "
        binds = f"  binds {', '.join(l.binds)}" if l.binds else ""
        print(f"  {mark}{l.name}")
        print(f"      {l.computed}{binds}")
        if not l.ok:
            print(f"      ^ {l.detail}")
    if r.assertions:
        print("assertions:")
        for a in r.assertions:
            print(f"  {'OK  ' if a.ok else 'BAD '}{a.kind}" + ("" if a.ok else f": {a.detail}"))
    print("-" * 60)

    if r.ok:
        n = len(r.links)
        extra = ""
        if r.assertions:
            kinds = sorted({a.kind for a in r.assertions})
            extra = " + " + ", ".join(k.replace("_", "-") for k in kinds) + " hold"
        print(f"KEYSTONE VALID: {n}/{n} links compose, recompute byte-for-byte, no issuer contact{extra}.")
        if r.capped:
            print(f"  capped: {r.cap} is one verdict over [{', '.join(r.cap_covers)}] in order.")
        return 0

    bad = r.first_broken
    if bad is not None:
        print(f"KEYSTONE BROKEN at {bad.name}: {bad.detail or 'reference mismatch'}.")
        print("  every link that binds it is therefore not provable from these bytes.")
    else:
        fa = r.failed_assertion
        print(f"KEYSTONE BROKEN: {fa.kind} failed -- {fa.detail}.")
        print("  the chain recomputes, but it does not prove what it claims (e.g. scope widened, or out of window).")
    return 1


def _read_arg_value(v: str) -> str:
    """A CLI value that is either a literal or ``@path`` to read from a file."""
    if v.startswith("@"):
        return Path(v[1:]).read_text(encoding="utf-8").strip()
    return v


def _passport(argv: list[str]) -> int:
    from . import passport as pp

    if not argv:
        print(_USAGE, file=sys.stderr)
        return 2
    sub, rest = argv[0], argv[1:]

    if sub == "inspect":
        if len(rest) != 1:
            print("usage: keystone passport inspect <credential>", file=sys.stderr)
            return 2
        try:
            dec = pp.decode_passport(_read_arg_value(rest[0]))
        except pp.PassportError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(dec.payload, indent=2, sort_keys=True))
        print(f"# alg={dec.alg} kid={dec.kid}  (NOT verified -- signature unchecked)")
        return 0

    if sub == "present":
        if len(rest) < 2:
            print("usage: keystone passport present <credential> (--x402 | --a2a)", file=sys.stderr)
            return 2
        cred = _read_arg_value(rest[0])
        mode = rest[1]
        if mode == "--x402":
            print(json.dumps(pp.x402_headers(cred), indent=2))
            return 0
        if mode == "--a2a":
            print(json.dumps({"metadata": pp.a2a_message_metadata(cred)}, indent=2))
            return 0
        print("error: choose --x402 or --a2a", file=sys.stderr)
        return 2

    if sub == "verify":
        return _passport_verify(rest, pp)

    print(f"error: unknown passport command '{sub}'\n{_USAGE}", file=sys.stderr)
    return 2


def _passport_verify(rest: list[str], pp) -> int:
    if not rest:
        print(_USAGE, file=sys.stderr)
        return 2
    cred = _read_arg_value(rest[0])
    keys: dict[str, str] = {}
    issuer_url: str | None = None
    crl = None
    required_scope: str | None = None
    expected_agent: str | None = None
    require_revocation = True

    i = 1
    try:
        while i < len(rest):
            a = rest[i]
            if a == "--key":
                kid, _, pk = rest[i + 1].partition("=")
                if not _:
                    print("error: --key expects KID=PK_B64", file=sys.stderr)
                    return 2
                keys[kid] = pk
                i += 2
            elif a == "--keys":
                doc = json.loads(Path(rest[i + 1]).read_text(encoding="utf-8"))
                keys.update({str(k): v for k, v in doc.items()})
                i += 2
            elif a == "--issuer-url":
                issuer_url = rest[i + 1]
                i += 2
            elif a == "--crl":
                crl = json.loads(Path(rest[i + 1]).read_text(encoding="utf-8"))
                i += 2
            elif a == "--scope":
                required_scope = rest[i + 1]
                i += 2
            elif a == "--agent":
                expected_agent = rest[i + 1]
                i += 2
            elif a == "--no-revocation-check":
                require_revocation = False
                i += 1
            else:
                print(f"error: unknown flag {a!r}\n{_USAGE}", file=sys.stderr)
                return 2
    except IndexError:
        print("error: a flag is missing its value", file=sys.stderr)
        return 2

    # Online resolution (opt-in via --issuer-url): fill any missing key + CRL.
    if issuer_url:
        try:
            if not keys:
                # resolver returns {kid: pk_bytes}; verify_passport accepts bytes directly
                keys.update(pp.resolve_keys_from_wellknown(issuer_url))
            if crl is None:
                dec = pp.decode_passport(cred)
                if dec.kid:
                    crl = pp.fetch_crl(issuer_url, dec.kid)
        except Exception as exc:  # noqa: BLE001
            print(f"warning: issuer-url resolution failed ({exc}); "
                  f"verifying with whatever was supplied", file=sys.stderr)

    verdict = pp.verify_passport(
        cred,
        issuer_keys=keys or None,
        crl=crl,
        required_scope=required_scope,
        expected_agent_did=expected_agent,
        require_revocation_check=require_revocation,
    )

    print(f"agent_did : {verdict.agent_did}")
    print(f"issuer    : {verdict.issuer_did}  kid={verdict.kid}")
    print(f"scopes    : {', '.join(verdict.scopes) or '(none)'}")
    if verdict.spend_limit_microusd is not None:
        print(f"spend     : {verdict.spend_limit_microusd} microusd / {verdict.spend_window}")
    print(f"expires   : {verdict.expires_at}")
    print("-" * 60)
    if verdict.verified:
        print(f"PASSPORT ACTIVE: signature verifies offline, not expired, not revoked "
              f"(status={verdict.status}).")
        return 0
    print(f"PASSPORT NOT ACTIVE: status={verdict.status} "
          f"[{verdict.error_code}] {verdict.error_message}")
    return 1


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(_USAGE)
        return 0 if argv else 2
    if argv[0] == "verify":
        if len(argv) != 2:
            print(_USAGE, file=sys.stderr)
            return 2
        return _verify(argv[1])
    if argv[0] == "passport":
        return _passport(argv[1:])
    print(f"error: unknown command '{argv[0]}'\n{_USAGE}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
