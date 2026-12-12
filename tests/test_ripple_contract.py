# [Ouroboros] Modified by Ouroboros (op=op-01a16aa6-) at 2026-10-23 21:25 UTC
# Reason: `backend/core/ouroboros/cross_repo_mesh/ripple_contract.py` has no corresponding test module. CREATE `tests/test_ripple_

from __future__ import annotations
import time
import pytest
from backend.core.ouroboros.cross_repo_mesh.ripple_contract import (
    RippleKind,
    VerifyVerdict,
    RipplePayload,
    sign_ripple,
    NonceSeen,
    verify_ripple,
)

def _K() -> bytes:
    # Deterministic key for tests. Production uses secrets.token_bytes(32).
    return b"k" * 32

def _payload(
    *,
    nonce: str = "n1",
    issued_at_unix: float = 1000.0,
    ttl_s: float = 3600.0,
    ripple_kind: str = "contract_changed",
    source_repo: str = "jarvis-prime",
    intent: str = "a change happened",
) -> RipplePayload:
    return RipplePayload(
        schema_version="cross_repo_ripple.1",
        ripple_kind=ripple_kind,
        source_repo=source_repo,
        intent=intent,
        payload_sha256="abc123def456",
        nonce=nonce,
        issued_at_unix=issued_at_unix,
        ttl_s=ttl_s,
    )

def test_import_smoke_test():
    # Ensure all public symbols can be imported
    assert RippleKind
    assert VerifyVerdict
    assert RipplePayload
    assert sign_ripple
    assert NonceSeen
    assert verify_ripple

def test_sign_and_verify_roundtrip_valid():
    payload = _payload()
    token = sign_ripple(payload, _K())
    assert "." in token
    
    verdict, decoded = verify_ripple(
        token,
        _K(),
        now_unix=1001.0,
        seen_nonces=set(),
    )
    assert verdict is VerifyVerdict.VERIFIED
    assert decoded is not None
    assert decoded.nonce == "n1"

def test_verify_ripple_malformed_token():
    # Token with no dots
    verdict, _ = verify_ripple("no_dot_token", _K(), now_unix=1001.0)
    assert verdict is VerifyVerdict.DROPPED_MALFORMED
    
    # Token with multiple dots
    verdict, _ = verify_ripple("a.b.c.d", _K(), now_unix=1001.0)
    assert verdict is VerifyVerdict.DROPPED_MALFORMED
    
    # Token with empty parts
    verdict, _ = verify_ripple(".", _K(), now_unix=1001.0)
    assert verdict is VerifyVerdict.DROPPED_MALFORMED
    
    # Token with non-string input
    verdict, _ = verify_ripple(123, _K(), now_unix=1001.0)
    assert verdict is VerifyVerdict.DROPPED_MALFORMED

def test_verify_ripple_bad_signature():
    payload = _payload()
    token = sign_ripple(payload, _K())
    
    # Tamper with the signature part
    parts = token.split(".")
    tampered_sig = "".join(reversed(parts[1]))  # Reverse the signature
    tampered_token = f"{parts[0]}.{tampered_sig}"
    
    verdict, _ = verify_ripple(tampered_token, _K(), now_unix=1001.0)
    assert verdict is VerifyVerdict.DROPPED_BAD_SIGNATURE

def test_verify_ripple_wrong_origin():
    payload = _payload(source_repo="jarvis-prime")
    token = sign_ripple(payload, _K())
    
    # Try to verify with a different expected origin
    verdict, _ = verify_ripple(
        token,
        _K(),
        now_unix=1001.0,
        expected_origins=["different-repo"]
    )
    assert verdict is VerifyVerdict.DROPPED_WRONG_ORIGIN

def test_verify_ripple_expired():
    payload = _payload(issued_at_unix=1000.0, ttl_s=10.0)
    token = sign_ripple(payload, _K())
    
    # Try to verify after expiry
    verdict, _ = verify_ripple(token, _K(), now_unix=1012.0)
    assert verdict is VerifyVerdict.DROPPED_EXPIRED

def test_verify_ripple_replay_detected():
    payload = _payload()
    token = sign_ripple(payload, _K())
    
    # First verify should succeed
    verdict, _ = verify_ripple(token, _K(), now_unix=1001.0, seen_nonces=set())
    assert verdict is VerifyVerdict.VERIFIED
    
    # Second verify with same nonce should fail
    verdict, _ = verify_ripple(token, _K(), now_unix=1001.0, seen_nonces=set(["n1"]))
    assert verdict is VerifyVerdict.DROPPED_REPLAY

def test_verify_ripple_nonce_seen_with_nonce_seen_class():
    payload = _payload()
    token = sign_ripple(payload, _K())
    
    # Use NonceSeen class
    seen = NonceSeen(capacity=2)
    verdict, _ = verify_ripple(token, _K(), now_unix=1001.0, seen_nonces=seen)
    assert verdict is VerifyVerdict.VERIFIED
    
    # Try again - should be replay
    verdict, _ = verify_ripple(token, _K(), now_unix=1001.0, seen_nonces=seen)
    assert verdict is VerifyVerdict.DROPPED_REPLAY

def test_verify_ripple_nonce_seen_with_set():
    payload = _payload()
    token = sign_ripple(payload, _K())
    
    # Use a plain set
    seen = set()
    verdict, _ = verify_ripple(token, _K(), now_unix=1001.0, seen_nonces=seen)
    assert verdict is VerifyVerdict.VERIFIED
    
    # Try again - should be replay
    verdict, _ = verify_ripple(token, _K(), now_unix=1001.0, seen_nonces=seen)
    assert verdict is VerifyVerdict.DROPPED_REPLAY

def test_verify_ripple_nonce_seen_capacity_limit():
    payload = _payload(nonce="n1")
    token1 = sign_ripple(payload, _K())
    
    # Create a NonceSeen with capacity 1
    seen = NonceSeen(capacity=1)
    
    # First verify should succeed
    verdict, _ = verify_ripple(token1, _K(), now_unix=1001.0, seen_nonces=seen)
    assert verdict is VerifyVerdict.VERIFIED
    
    # Add a second nonce (this should evict n1)
    payload2 = _payload(nonce="n2")
    token2 = sign_ripple(payload2, _K())
    verdict, _ = verify_ripple(token2, _K(), now_unix=1001.0, seen_nonces=seen)
    assert verdict is VerifyVerdict.VERIFIED
    
    # Now try to verify the first token again - it should be accepted (evicted)
    verdict, _ = verify_ripple(token1, _K(), now_unix=1001.0, seen_nonces=seen)
    assert verdict is VerifyVerdict.VERIFIED
