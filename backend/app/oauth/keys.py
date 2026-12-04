"""The signing key of the access tokens (ES256, EC P-256). The private key lives in OAUTH_SIGNING_KEY_B64 (base64 of the PEM); the public half is published as a JWKS so
the mcp service (and any client) can check a token without ever holding the private key. Make a key with:  python -m app.oauth.keys"""
import base64
import sys
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from ..config import settings

_cache: dict[str, Any] = {}


def configured() -> bool:
    return bool(settings.oauth_signing_key_b64.strip())


def _private() -> ec.EllipticCurvePrivateKey:
    raw = settings.oauth_signing_key_b64.strip()
    if raw not in _cache:
        key = serialization.load_pem_private_key(base64.b64decode(raw), password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
            raise ValueError("OAUTH_SIGNING_KEY_B64 must be an EC P-256 private key")
        _cache.clear()
        _cache[raw] = key
    return _cache[raw]


def sign(claims: dict[str, Any]) -> str:
    return jwt.encode(claims, _private(), algorithm="ES256", headers={"kid": settings.oauth_key_id})


def verify(token: str, *, audience: str, issuer: str) -> dict[str, Any] | None:
    """The claims of a valid, unexpired access token for this audience, else None."""
    try:
        return jwt.decode(token, _private().public_key(), algorithms=["ES256"], audience=audience, issuer=issuer, options={"require": ["exp", "iat", "sub", "aud", "iss"]})
    except jwt.PyJWTError:
        return None


def _b64u(n: int) -> str:
    return base64.urlsafe_b64encode(n.to_bytes(32, "big")).rstrip(b"=").decode()


def jwks() -> dict[str, Any]:
    nums = _private().public_key().public_numbers()
    return {"keys": [{"kty": "EC", "crv": "P-256", "x": _b64u(nums.x), "y": _b64u(nums.y), "use": "sig", "alg": "ES256", "kid": settings.oauth_key_id}]}


def generate_b64() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    return base64.b64encode(pem).decode()


if __name__ == "__main__":
    sys.stdout.write(generate_b64())
