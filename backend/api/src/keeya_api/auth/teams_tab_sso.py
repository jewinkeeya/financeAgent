"""Teams Personal Tab SSO token 验签辅助函数。"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import Lock

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from keeya_api.auth.config import get_teams_tab_sso_audiences
from keeya_api.auth.real_flow import AuthFlowError

_HTTP_TIMEOUT_SECONDS = 5.0
_CACHE_TTL = timedelta(minutes=30)
_CLOCK_SKEW_SECONDS = 60
_cache_lock = Lock()
_openid_config_cache: dict[str, tuple[datetime, dict[str, object]]] = {}
_jwks_cache: dict[str, tuple[datetime, dict[str, object]]] = {}


@dataclass(frozen=True)
class VerifiedTeamsTabSsoToken:
    """表示已经完成签名与 claim 校验的 Teams SSO token 关键信息。"""

    email: str | None
    teams_object_id: str
    teams_tenant_id: str


def verify_teams_tab_sso_token(sso_token: str) -> VerifiedTeamsTabSsoToken:
    """验证 Teams Personal Tab SSO token，并提取稳定身份字段。"""

    normalized_token = sso_token.strip()
    if not normalized_token:
        raise AuthFlowError(status_code=401, detail="teams sso token is required")

    allowed_audiences = get_teams_tab_sso_audiences()
    if not allowed_audiences:
        raise AuthFlowError(
            status_code=503,
            detail="teams personal tab sso is not configured",
        )

    header_segment, payload_segment, signature_segment = _split_jwt(normalized_token)
    header = _decode_jwt_json_segment(header_segment, segment_name="header")
    payload = _decode_jwt_json_segment(payload_segment, segment_name="payload")

    signing_algorithm = _read_required_string(header, "alg", detail="invalid teams sso token")
    if signing_algorithm != "RS256":
        raise AuthFlowError(status_code=401, detail="invalid teams sso token")

    key_id = _read_required_string(header, "kid", detail="invalid teams sso token")
    teams_tenant_id = _read_required_string(payload, "tid", detail="invalid teams sso token")
    teams_object_id = _read_required_string(payload, "oid", detail="invalid teams sso token")
    token_audience = _read_required_string(payload, "aud", detail="invalid teams sso token")
    if token_audience not in allowed_audiences:
        raise AuthFlowError(status_code=401, detail="invalid teams sso token")

    _validate_time_claims(payload)

    openid_config = _load_openid_config(teams_tenant_id)
    issuer = _read_required_string(payload, "iss", detail="invalid teams sso token")
    openid_issuer = _read_required_string(openid_config, "issuer", detail="invalid teams sso token")
    if issuer not in {
        openid_issuer,
        f"https://sts.windows.net/{teams_tenant_id}/",
    }:
        raise AuthFlowError(status_code=401, detail="invalid teams sso token")

    jwks_uri = _read_required_string(openid_config, "jwks_uri", detail="invalid teams sso token")
    jwks_document = _load_jwks_document(jwks_uri)
    jwk = _find_jwk(jwks_document, key_id)
    _verify_signature(
        signing_input=f"{header_segment}.{payload_segment}".encode(),
        signature=_decode_base64url_bytes(signature_segment, detail="invalid teams sso token"),
        jwk=jwk,
    )

    return VerifiedTeamsTabSsoToken(
        email=_extract_email(payload),
        teams_object_id=teams_object_id,
        teams_tenant_id=teams_tenant_id,
    )


def _split_jwt(token: str) -> tuple[str, str, str]:
    parts = token.split(".")
    if len(parts) != 3 or not all(parts):
        raise AuthFlowError(status_code=401, detail="invalid teams sso token")
    return parts[0], parts[1], parts[2]


def _decode_jwt_json_segment(segment: str, *, segment_name: str) -> dict[str, object]:
    try:
        decoded = _decode_base64url_bytes(segment, detail=f"invalid teams sso {segment_name}")
        payload = json.loads(decoded.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AuthFlowError(
            status_code=401,
            detail=f"invalid teams sso {segment_name}",
        ) from exc
    if not isinstance(payload, dict):
        raise AuthFlowError(status_code=401, detail=f"invalid teams sso {segment_name}")
    return payload


def _decode_base64url_bytes(value: str, *, detail: str) -> bytes:
    padded_value = value + "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(padded_value.encode("ascii"))
    except (ValueError, UnicodeEncodeError) as exc:
        raise AuthFlowError(status_code=401, detail=detail) from exc


def _validate_time_claims(payload: dict[str, object]) -> None:
    now_ts = int(datetime.now(UTC).timestamp())
    expires_at_ts = _read_required_int(payload, "exp", detail="invalid teams sso token")
    if expires_at_ts <= now_ts - _CLOCK_SKEW_SECONDS:
        raise AuthFlowError(status_code=401, detail="teams sso token has expired")

    not_before_ts = _read_optional_int(payload, "nbf")
    if not_before_ts is not None and now_ts + _CLOCK_SKEW_SECONDS < not_before_ts:
        raise AuthFlowError(status_code=401, detail="invalid teams sso token")


def _load_openid_config(teams_tenant_id: str) -> dict[str, object]:
    return _load_cached_json_document(
        cache=_openid_config_cache,
        url=f"https://login.microsoftonline.com/{teams_tenant_id}/v2.0/.well-known/openid-configuration",
    )


def _load_jwks_document(jwks_uri: str) -> dict[str, object]:
    return _load_cached_json_document(cache=_jwks_cache, url=jwks_uri)


def _load_cached_json_document(
    *,
    cache: dict[str, tuple[datetime, dict[str, object]]],
    url: str,
) -> dict[str, object]:
    now = datetime.now(UTC)
    with _cache_lock:
        cached = cache.get(url)
        if cached is not None and cached[0] > now:
            return cached[1]

    try:
        response = httpx.get(url, timeout=_HTTP_TIMEOUT_SECONDS)
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, json.JSONDecodeError) as exc:
        raise AuthFlowError(
            status_code=503, detail="teams sso verification is unavailable"
        ) from exc

    if not isinstance(payload, dict):
        raise AuthFlowError(status_code=503, detail="teams sso verification is unavailable")

    with _cache_lock:
        cache[url] = (now + _CACHE_TTL, payload)
    return payload


def _find_jwk(jwks_document: dict[str, object], key_id: str) -> dict[str, object]:
    raw_keys = jwks_document.get("keys")
    if not isinstance(raw_keys, list):
        raise AuthFlowError(status_code=503, detail="teams sso verification is unavailable")

    for raw_key in raw_keys:
        if isinstance(raw_key, dict) and raw_key.get("kid") == key_id:
            return raw_key
    raise AuthFlowError(status_code=401, detail="invalid teams sso token")


def _verify_signature(
    *,
    signing_input: bytes,
    signature: bytes,
    jwk: dict[str, object],
) -> None:
    modulus = _decode_base64url_bytes(
        _read_required_string(jwk, "n", detail="invalid teams sso token"),
        detail="invalid teams sso token",
    )
    exponent = _decode_base64url_bytes(
        _read_required_string(jwk, "e", detail="invalid teams sso token"),
        detail="invalid teams sso token",
    )
    public_key = rsa.RSAPublicNumbers(
        e=int.from_bytes(exponent, byteorder="big"),
        n=int.from_bytes(modulus, byteorder="big"),
    ).public_key()
    try:
        public_key.verify(
            signature,
            signing_input,
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
    except InvalidSignature as exc:
        raise AuthFlowError(status_code=401, detail="invalid teams sso token") from exc


def _extract_email(payload: dict[str, object]) -> str | None:
    # 中文注释：Teams SSO token 并不保证稳定提供 `email` 字段；
    # 不同租户/身份源里常见的是 `preferred_username`、`upn` 或 `unique_name`。
    # 这里按“显式邮箱 claim 优先，其次是带 `@` 的 UPN 类字段”统一归一，
    # 让后续邮箱补绑只消费真正像邮箱的值，避免把 display name 误当账号。
    for field_name in ("email", "preferred_username", "upn", "unique_name"):
        raw_value = payload.get(field_name)
        if isinstance(raw_value, str):
            normalized = raw_value.strip().lower()
            if normalized and "@" in normalized:
                return normalized
    return None


def _read_required_string(
    payload: dict[str, object],
    field_name: str,
    *,
    detail: str,
) -> str:
    raw_value = payload.get(field_name)
    if not isinstance(raw_value, str):
        raise AuthFlowError(status_code=401, detail=detail)
    normalized = raw_value.strip()
    if not normalized:
        raise AuthFlowError(status_code=401, detail=detail)
    return normalized


def _read_required_int(
    payload: dict[str, object],
    field_name: str,
    *,
    detail: str,
) -> int:
    raw_value = payload.get(field_name)
    if isinstance(raw_value, int):
        return raw_value
    if isinstance(raw_value, str) and raw_value.strip().isdigit():
        return int(raw_value.strip())
    raise AuthFlowError(status_code=401, detail=detail)


def _read_optional_int(payload: dict[str, object], field_name: str) -> int | None:
    raw_value = payload.get(field_name)
    if raw_value is None:
        return None
    if isinstance(raw_value, int):
        return raw_value
    if isinstance(raw_value, str) and raw_value.strip().isdigit():
        return int(raw_value.strip())
    raise AuthFlowError(status_code=401, detail="invalid teams sso token")
