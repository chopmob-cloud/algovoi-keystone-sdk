"""Regression tests for the verify_chain / scope_contains hardening (S3 + S4)."""
import pytest

from algovoi_keystone.verify import KeystoneError, scope_contains, verify_chain

WIDENING_CHAIN = {
    "chain": [
        {"name": "grant", "preimage": {"scope": {"max_amount": 10, "resource": "/a"}}},
        {"name": "use", "preimage": {"parent": "@grant",
                                     "scope": {"max_amount": 1_000_000, "resource": "/a/b"}}},
    ]
}
SCOPE_SUBSET = {"kind": "scope_subset", "inner": "use", "outer": "grant"}


# --- S3: assertions are advisory unless the relying party requires them ---

def test_widened_scope_passes_without_assertion():
    """The documented gap: structural links recompute, no scope_subset declared."""
    assert verify_chain(WIDENING_CHAIN).ok is True


def test_required_assertion_catches_widened_scope():
    """require= evaluates the guard regardless of what the chain declared."""
    r = verify_chain(WIDENING_CHAIN, require=[SCOPE_SUBSET])
    assert r.ok is False
    assert any(a.kind == "scope_subset" and not a.ok for a in r.assertions)


def test_required_assertion_passes_when_scope_not_widened():
    chain = {
        "chain": [
            {"name": "grant", "preimage": {"scope": {"max_amount": 1000}}},
            {"name": "use", "preimage": {"parent": "@grant", "scope": {"max_amount": 100}}},
        ]
    }
    assert verify_chain(chain, require=[SCOPE_SUBSET]).ok is True


def test_required_assertion_missing_link_fails_closed():
    with pytest.raises(KeystoneError):
        verify_chain(WIDENING_CHAIN, require=[{"kind": "scope_subset", "inner": "nope", "outer": "grant"}])


# --- S4: scope_contains type-confusion / malleability ---

def test_numeric_string_amount_no_longer_crashes():
    ok, why = scope_contains({"max_amount": 10}, {"max_amount": "999999"})
    assert ok is False and "numeric" in why  # was: uncaught TypeError


def test_bool_amount_rejected():
    assert scope_contains({"max_amount": 1}, {"max_amount": True})[0] is False


def test_string_capabilities_not_char_set_bypass():
    # outer authored as a string must NOT be treated as a char-set that ["a","d",..] subsets.
    assert scope_contains({"capabilities": "admin"}, {"capabilities": ["a", "d", "m", "i", "n"]})[0] is False


def test_valid_capability_subset_still_passes():
    assert scope_contains({"capabilities": ["read", "write"]}, {"capabilities": ["read"]})[0] is True


def test_valid_numeric_bound_still_passes():
    assert scope_contains({"max_amount": 100}, {"max_amount": 50})[0] is True
