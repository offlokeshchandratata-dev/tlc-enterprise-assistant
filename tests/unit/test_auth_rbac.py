from __future__ import annotations

import time
import uuid

import jwt
import pytest
from sqlalchemy.dialects import postgresql

from app.config.settings import AuthSettings
from app.database.models import Role, User
from app.security.auth import (
    AuthenticationError,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)
from app.security.rbac import chunk_acl_clause
from tests.fakes import principal

SETTINGS = AuthSettings(jwt_secret="unit-test-secret-" + "x" * 32)


def _user(**kw: object) -> User:
    defaults: dict[str, object] = {
        "id": uuid.uuid4(),
        "username": "alice",
        "roles": ["editor"],
        "departments": ["engineering"],
        "clearance_level": 1,
    }
    defaults.update(kw)
    return User(**defaults)


# ------------------------------------------------------------------ passwords


def test_password_hash_roundtrip_and_salting() -> None:
    h1, h2 = hash_password("s3cret!"), hash_password("s3cret!")
    assert h1 != h2  # per-hash random salt
    assert verify_password("s3cret!", h1)
    assert not verify_password("wrong", h1)
    assert not verify_password("s3cret!", "garbage$format")


# ------------------------------------------------------------------ JWT


def test_jwt_roundtrip_carries_authorization_claims() -> None:
    user = _user()
    token, ttl = create_access_token(user, SETTINGS)
    p = decode_access_token(token, SETTINGS)
    assert ttl == SETTINGS.access_token_ttl_s
    assert p.user_id == user.id
    assert p.departments == frozenset({"engineering"})
    assert p.clearance_level == 1
    assert p.token_id


def test_expired_token_rejected() -> None:
    s = AuthSettings(jwt_secret=SETTINGS.jwt_secret, access_token_ttl_s=1)
    token, _ = create_access_token(_user(), s)
    claims = jwt.decode(token, options={"verify_signature": False})
    claims["exp"] = int(time.time()) - 10
    expired = jwt.encode(claims, s.jwt_secret.get_secret_value(), algorithm="HS256")
    with pytest.raises(AuthenticationError, match="expired"):
        decode_access_token(expired, s)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: {**c, "aud": "other-service"},
        lambda c: {**c, "iss": "evil-issuer"},
        lambda c: {k: v for k, v in c.items() if k != "jti"},
    ],
)
def test_wrong_claims_rejected(mutate: object) -> None:
    token, _ = create_access_token(_user(), SETTINGS)
    claims = jwt.decode(token, options={"verify_signature": False})
    bad = jwt.encode(mutate(claims), SETTINGS.jwt_secret.get_secret_value(), algorithm="HS256")  # type: ignore[operator]
    with pytest.raises(AuthenticationError):
        decode_access_token(bad, SETTINGS)


def test_tampered_and_alg_none_tokens_rejected() -> None:
    token, _ = create_access_token(_user(clearance_level=1), SETTINGS)
    claims = jwt.decode(token, options={"verify_signature": False})
    claims["clearance"] = 3  # privilege escalation attempt
    forged = jwt.encode(claims, "attacker-key-" + "y" * 32, algorithm="HS256")
    unsigned = jwt.encode(claims, key=None, algorithm="none")  # type: ignore[arg-type]
    for bad in (forged, unsigned):
        with pytest.raises(AuthenticationError):
            decode_access_token(bad, SETTINGS)


# ------------------------------------------------------------------ RBAC


def test_role_hierarchy() -> None:
    admin = principal(roles=("admin",))
    editor = principal(roles=("editor",))
    viewer = principal(roles=("viewer",))
    assert admin.has_role(Role.EDITOR) and admin.has_role(Role.VIEWER)
    assert editor.has_role(Role.VIEWER) and not editor.has_role(Role.ADMIN)
    assert not viewer.has_role(Role.EDITOR)


@pytest.mark.parametrize(
    ("depts", "clearance", "admin", "doc_dept", "doc_level", "allowed"),
    [
        (("engineering",), 1, False, "engineering", 1, True),
        (("engineering",), 1, False, "engineering", 2, False),  # clearance too low
        (("engineering",), 3, False, "hr", 1, False),  # wrong department
        (("engineering",), 1, False, "all", 0, True),  # company-wide doc
        (("engineering",), 1, False, "all", 2, False),  # company-wide but confidential
        ((), 3, True, "hr", 3, True),  # admin: any department...
        ((), 1, True, "hr", 2, False),  # ...but never above clearance
    ],
)
def test_document_access_matrix(
    depts: tuple[str, ...],
    clearance: int,
    admin: bool,
    doc_dept: str,
    doc_level: int,
    allowed: bool,
) -> None:
    p = principal(
        departments=depts, clearance=clearance, roles=("admin",) if admin else ("viewer",)
    )
    assert p.can_access(doc_dept, doc_level) is allowed


def test_acl_clause_is_part_of_the_sql() -> None:
    sql = str(
        chunk_acl_clause(principal(departments=("support",), clearance=1)).compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "document_chunks.security_level <= 1" in sql
    assert "'support'" in sql and "'all'" in sql


def test_acl_fingerprint_differs_when_visibility_differs() -> None:
    a = principal("a", ("engineering",), 1)
    b = principal("b", ("engineering",), 1)
    c = principal("c", ("engineering",), 2)
    assert a.acl_fingerprint() == b.acl_fingerprint()  # same visibility → may share cache
    assert a.acl_fingerprint() != c.acl_fingerprint()
