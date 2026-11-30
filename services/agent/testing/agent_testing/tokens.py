"""Clerk-shaped session tokens signed with a local key pair (ADR-003: tests never call Clerk; the
verifier takes its key source from configuration)."""

import base64
import hmac
import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

AZP = "https://app.example.test"
ROLE_CLAIM = "role"


@dataclass
class SigningKey:
    kid: str
    private: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )

    def jwk(self) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(RSAAlgorithm.to_jwk(self.private.public_key()))
        return {**data, "kid": self.kid, "alg": "RS256", "use": "sig"}

    def jwks(self) -> dict[str, Any]:
        return {"keys": [self.jwk()]}

    def token(self, headers: Mapping[str, Any] | None = None, /, **changes: Any) -> str:
        """A valid customer token; ``changes`` set or (with ``None``) remove claims."""
        now = int(time.time())
        claims: dict[str, Any] = {
            "sub": "user_test",
            "azp": AZP,
            ROLE_CLAIM: "customer",
            "iat": now,
            "nbf": now - 5,
            "exp": now + 60,
        }
        for name, value in changes.items():
            if value is None:
                claims.pop(name, None)
            else:
                claims[name] = value
        return jwt.encode(
            claims, self.private, algorithm="RS256", headers={"kid": self.kid, **(headers or {})}
        )


def unsigned(claims: dict[str, Any], kid: str) -> str:
    """An ``alg: none`` token: no signature at all."""
    return jwt.encode(claims, "", algorithm="none", headers={"kid": kid})


def hmac_with_public_key(claims: dict[str, Any], key: SigningKey) -> str:
    """The key-confusion attack: HS256 keyed with the public key's PEM, which anyone has. Built
    by hand, because PyJWT refuses to sign HMAC with an asymmetric key."""
    pem = key.private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )

    def part(data: dict[str, Any]) -> bytes:
        raw = json.dumps(data, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=")

    signing_input = part({"alg": "HS256", "typ": "JWT", "kid": key.kid}) + b"." + part(claims)
    signature = base64.urlsafe_b64encode(hmac.digest(pem, signing_input, "sha256")).rstrip(b"=")
    return (signing_input + b"." + signature).decode()
