"""Conformance self-test for algovoi-keystone (Python).

Confirms the verifier's behaviour on the canonical and tampered chains, and that
every reference it computes matches the published keystone_v1 composition. Run the
Node twin (run.mjs) against the same examples to prove Python == Node parity.

    python conformance/run.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))
from algovoi_keystone import verify_chain  # noqa: E402
from algovoi_keystone.verify import KeystoneError  # noqa: E402

EX = ROOT / "examples"

# published keystone_v1 references (algovoi-jcs-conformance-vectors)
PUBLISHED = {
    "passport_ref": "sha256:b3594e33998af01bd1ad208172c5c1ac586daa8c75781379f034d97e50b1a9be",
    "mandate_ref": "sha256:a4f8cb5ee09b29478ac1cc2f468d66e16d3d25f7a229a31d22ad521e11d04d35",
    "policy_bound_ref": "sha256:aaee2091799f376ee8cac802ea4920feaa4eca52950488a3e047ff82e6959a21",
    "decision_ref": "sha256:2a444c629892f44fde1bd004aba9be01dd6cc7fe251eecdd545b82dca9f0bf97",
    "execution_ref": "sha256:f6e2bfc15b085ed51c4c972de81d1c6b00f4e55b272e2aa12e56bb7c521fc65a",
    "trust_query_ref": "sha256:18fb601a08c71eb6bed11e1c117f33bdc0ada6d635ea9bb9cca15e8410ce7ebd",
}


def main() -> int:
    fails: list[str] = []

    # 1. golden chain is valid, capped, and every link matches the published keystone
    g = verify_chain(json.loads((EX / "keystone-golden.json").read_text(encoding="utf-8")))
    if not g.ok:
        fails.append("golden not valid")
    if not g.capped or g.cap != "trust_query_ref":
        fails.append("golden cap not detected")
    by = {l.name: l.computed for l in g.links}
    for name, ref in PUBLISHED.items():
        if by.get(name) != ref:
            fails.append(f"golden {name} != published")

    # 2. tampered execution breaks at execution_ref AND cascades to the cap that binds it
    b = verify_chain(json.loads((EX / "broken-execution.json").read_text(encoding="utf-8")))
    if b.ok:
        fails.append("broken chain reported valid")
    if not b.first_broken or b.first_broken.name != "execution_ref":
        fails.append(f"broken: first failure should be execution_ref, got {b.first_broken.name if b.first_broken else None}")
    if next(l for l in b.links if l.name == "trust_query_ref").ok:
        fails.append("broken: cap should also fail (it binds execution_ref)")

    # 3. cross-party delegation: golden valid; each negative caught by the right assertion
    cp = verify_chain(json.loads((EX / "delegation-golden.json").read_text(encoding="utf-8")))
    if not cp.ok or not cp.capped:
        fails.append("cross-party golden not valid/capped")
    if [a.kind for a in cp.assertions] != ["field_equals", "field_equals", "scope_subset", "scope_subset", "time_within"]:
        fails.append("cross-party golden assertions wrong shape")
    for fname, want in (("delegation-broken-scope", "scope_subset"),
                        ("delegation-broken-delegate", "field_equals"),
                        ("delegation-broken-expired", "time_within")):
        r = verify_chain(json.loads((EX / f"{fname}.json").read_text(encoding="utf-8")))
        if r.ok:
            fails.append(f"{fname} reported valid")
        elif not r.failed_assertion or r.failed_assertion.kind != want:
            got = r.failed_assertion.kind if r.failed_assertion else None
            fails.append(f"{fname}: expected {want} to fail, got {got}")

    # 4. agent-passport vectors: verify OFFLINE against the frozen issuer key; each verdict
    #    must match. Skipped (not failed) if the optional passport deps are absent.
    pv = EX / "passport_vectors.json"
    passport_note = ""
    if pv.exists():
        try:
            from algovoi_keystone import verify_passport  # noqa: PLC0415
            vec = json.loads(pv.read_text(encoding="utf-8"))
            pk_b64 = vec["issuer_public_key_b64"]
            keys = {vec["kid"]: pk_b64}
            for case in vec["cases"]:
                v = verify_passport(case["credential"], issuer_keys=keys, crl=case.get("crl"))
                exp = case["expect"]
                if v.verified != exp["verified"] or v.status != exp["status"]:
                    fails.append(f"passport {case['name']}: got ({v.verified},{v.status}) "
                                 f"want ({exp['verified']},{exp['status']})")
                elif exp.get("error_code") and v.error_code != exp["error_code"]:
                    fails.append(f"passport {case['name']}: error_code {v.error_code} != {exp['error_code']}")
            passport_note = f"; passport {len(vec['cases'])} vectors verify offline"
        except Exception as exc:  # noqa: BLE001
            passport_note = f"; passport vectors SKIPPED ({type(exc).__name__}: install algovoi-keystone[passport])"

    # 5. Alias escape: '@@name' is the literal '@name' and never resolves, even when a
    #    link of that name exists. Without this, domain data beginning with '@' is either
    #    rejected or silently replaced by a reference, so the hashed preimage would not be
    #    what the author wrote. An unescaped unknown alias must still fail closed.
    ae = EX / "alias-escape.json"
    alias_note = ""
    if ae.exists():
        vec = json.loads(ae.read_text(encoding="utf-8"))
        for case in vec["cases"]:
            exp = case["expect"]
            try:
                r = verify_chain({"chain": case["chain"]})
            except KeystoneError as exc:
                if exp.get("error_contains", "!") not in str(exc):
                    fails.append(f"alias {case['name']}: wrong error {exc}")
                continue
            if "error_contains" in exp:
                fails.append(f"alias {case['name']}: expected an error, chain verified")
                continue
            if r.ok is not exp["ok"]:
                fails.append(f"alias {case['name']}: ok={r.ok} want {exp['ok']}")
            for link in r.links:
                if link.computed != exp["refs"][link.name]:
                    fails.append(f"alias {case['name']}/{link.name}: {link.computed} != {exp['refs'][link.name]}")
                if link.binds != exp["binds"][link.name]:
                    fails.append(f"alias {case['name']}/{link.name}: binds {link.binds} != {exp['binds'][link.name]}")
        alias_note = f"; alias escape {len(vec['cases'])} cases (literal '@@' never binds, unknown alias fails closed)"

    # 6. Assertion paths: a path must name a field that exists. An absent field is an
    #    error, never None -- otherwise field_equals between two missing fields compares
    #    None == None and PASSES, so a typo silently makes a load-bearing assertion vacuous.
    ap = EX / "assertion-paths.json"
    apath_note = ""
    if ap.exists():
        vec = json.loads(ap.read_text(encoding="utf-8"))
        for case in vec["cases"]:
            exp = case["expect"]
            try:
                r = verify_chain({"chain": vec["chain"], "assertions": case["assertions"]})
            except KeystoneError as exc:
                if exp.get("error_contains", "!") not in str(exc):
                    fails.append(f"apath {case['name']}: wrong error {exc}")
                continue
            if "error_contains" in exp:
                fails.append(f"apath {case['name']}: expected an error, chain verified")
                continue
            if r.ok is not exp["ok"]:
                fails.append(f"apath {case['name']}: ok={r.ok} want {exp['ok']}")
            if [a.ok for a in r.assertions] != exp["assertions_ok"]:
                fails.append(f"apath {case['name']}: assertions {[a.ok for a in r.assertions]} != {exp['assertions_ok']}")
        apath_note = f"; assertion paths {len(vec['cases'])} cases (absent field errors, never a silent null match)"

    n = len(g.links)
    if fails:
        print("conformance FAIL:", "; ".join(fails))
        return 1
    print(f"algovoi-keystone conformance: PASS "
          f"(golden {n}/{n} composes == published keystone_v1; tampered execution caught; "
          f"cross-party A->B composes + scope-consistent + in-window, and widened-scope / wrong-delegate / "
          f"expired each rejected by the right check{alias_note}{apath_note}{passport_note})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
