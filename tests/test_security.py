from datetime import timedelta

import jwt
import pytest

from core.security import (
    ACCESS_TOKEN_TYPE,
    REFRESH_TOKEN_TYPE,
    _create_token,
    create_access_token,
    create_refresh_token,
    decode_token,
    generate_reset_code,
    hash_password,
    hash_reset_code,
    verify_password,
)


def test_hash_and_verify_password():
    password_hash = hash_password("correct horse battery")
    assert password_hash != "correct horse battery"
    assert verify_password("correct horse battery", password_hash)
    assert not verify_password("wrong password", password_hash)


def test_verify_password_with_malformed_hash():
    assert not verify_password("anything", "not-a-bcrypt-hash")


def test_access_token_round_trip():
    payload = decode_token(create_access_token("uid123", token_version=3), ACCESS_TOKEN_TYPE)
    assert payload["sub"] == "uid123"
    assert payload["ver"] == 3
    assert payload["type"] == ACCESS_TOKEN_TYPE


def test_refresh_token_cannot_be_used_as_access_token():
    token = create_refresh_token("uid123", token_version=0)
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(token, ACCESS_TOKEN_TYPE)


def test_access_token_cannot_be_used_as_refresh_token():
    token = create_access_token("uid123", token_version=0)
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(token, REFRESH_TOKEN_TYPE)


def test_expired_token_rejected():
    token = _create_token("uid123", ACCESS_TOKEN_TYPE, 0, timedelta(seconds=-1))
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_token(token, ACCESS_TOKEN_TYPE)


def test_tampered_token_rejected():
    token = create_access_token("uid123", token_version=0)
    forged = jwt.encode({"sub": "admin", "type": ACCESS_TOKEN_TYPE}, "other-secret-key-of-sufficient-length", algorithm="HS256")
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(forged, ACCESS_TOKEN_TYPE)
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(token[:-2] + "xx", ACCESS_TOKEN_TYPE)


def test_reset_code_hash_is_deterministic_and_unique():
    code = generate_reset_code()
    assert hash_reset_code(code) == hash_reset_code(code)
    assert hash_reset_code(code) != hash_reset_code(generate_reset_code())
