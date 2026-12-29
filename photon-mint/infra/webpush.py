from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hmac
import json
import os
import re
import struct
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urlsplit

from domain.models import DomainValidationError

if TYPE_CHECKING:
    from infra.notifier import NotificationEvent

MAX_PAYLOAD_BYTES = 3800
MAX_ENDPOINT_LEN = 2048
MAX_TITLE_CHARS = 120
MAX_BODY_CHARS = 500
VAPID_EXP_SECONDS = 43200
PUSH_TTL_SECONDS = 86400
PUSH_TIMEOUT_SECONDS = 10
_DNS_HOST_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)

PushPostFn = Callable[[str, dict[str, str], bytes], Awaitable[int]]


def _is_allowed_push_host(host: str) -> bool:
    if host == "fcm.googleapis.com":
        return True
    if host == "web.push.apple.com" or host.endswith(".push.apple.com"):
        return True
    if host.endswith(".notify.windows.com"):
        return True
    return host == "updates.push.services.mozilla.com" or host.endswith(
        ".push.services.mozilla.com"
    )


def _to_uint8(data: bytes) -> Any:
    import js

    arr = js.Uint8Array.new(len(data))
    arr.assign(data)
    return arr


def _js_obj(data: dict[str, Any]) -> Any:
    import js
    from pyodide.ffi import to_js

    return to_js(data, dict_converter=js.Object.fromEntries)


def b64u_encode(data: bytes) -> str:
    """Encode bytes as unpadded base64url string."""

    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_decode(raw: str) -> bytes:
    """Decode padded or unpadded standard or urlsafe base64 string."""

    if not isinstance(raw, str):
        raise ValueError("Base64 value must be string")
    text = raw.strip()
    if not text:
        raise ValueError("Base64 value is empty")
    normalized = text.replace("-", "+").replace("_", "/").rstrip("=")
    if len(normalized) % 4 == 1:
        raise ValueError("Invalid base64 length")
    padded = normalized + "=" * ((-len(normalized)) % 4)
    try:
        return base64.b64decode(padded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Invalid base64 encoding") from exc


@dataclass(frozen=True)
class VapidConfig:
    public_key: str
    public_key_bytes: bytes
    private_key_bytes: bytes
    subject: str


def parse_vapid_config(
    public_key: str | None,
    private_key: str | None,
    subject: str | None,
) -> VapidConfig | None:
    """Parse and validate VAPID ES256 configuration."""

    if not public_key or not private_key or not subject:
        return None
    pub_raw = public_key.strip()
    priv_raw = private_key.strip()
    sub = subject.strip()
    if not pub_raw or not priv_raw or not sub:
        return None
    if not sub.startswith(("mailto:", "https://")):
        return None
    try:
        pub_bytes = b64u_decode(pub_raw)
        priv_bytes = b64u_decode(priv_raw)
    except ValueError:
        return None
    if len(pub_bytes) != 65 or pub_bytes[0] != 0x04:
        return None
    if len(priv_bytes) != 32:
        return None
    return VapidConfig(
        public_key=b64u_encode(pub_bytes),
        public_key_bytes=pub_bytes,
        private_key_bytes=priv_bytes,
        subject=sub,
    )


def validate_push_subscription(
    endpoint: str,
    p256dh: str,
    auth: str,
) -> tuple[str, str, str]:
    """Validate push subscription endpoint and keys, returning normalized values."""

    clean_endpoint = endpoint.strip()
    if not clean_endpoint:
        raise DomainValidationError("endpoint", "Push endpoint is required")
    if len(clean_endpoint) > MAX_ENDPOINT_LEN:
        raise DomainValidationError("endpoint", "Push endpoint is too long")
    if any(
        ch == "\\" or ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in clean_endpoint
    ):
        raise DomainValidationError("endpoint", "Invalid push endpoint URL")
    try:
        parts = urlsplit(clean_endpoint)
        port = parts.port
    except ValueError:
        raise DomainValidationError("endpoint", "Invalid push endpoint URL") from None
    if parts.scheme.lower() != "https":
        raise DomainValidationError("endpoint", "Push endpoint must use HTTPS")
    if port not in (None, 443):
        raise DomainValidationError("endpoint", "Push endpoint must use port 443")
    if parts.username is not None or parts.password is not None:
        raise DomainValidationError("endpoint", "Push endpoint must not include credentials")
    if not parts.path or parts.path == "/":
        raise DomainValidationError("endpoint", "Push endpoint path is missing")
    host = (parts.hostname or "").lower()
    if not _DNS_HOST_RE.match(host):
        raise DomainValidationError("endpoint", "Invalid push endpoint host")
    if parts.netloc.lower() not in (host, f"{host}:443"):
        raise DomainValidationError("endpoint", "Invalid push endpoint host")
    if not _is_allowed_push_host(host):
        raise DomainValidationError("endpoint", "Unsupported push endpoint host")

    try:
        p256dh_bytes = b64u_decode(p256dh)
    except ValueError:
        raise DomainValidationError("p256dh", "Invalid p256dh key encoding") from None
    if len(p256dh_bytes) != 65 or p256dh_bytes[0] != 0x04:
        raise DomainValidationError("p256dh", "p256dh key must be 65-byte uncompressed P-256 point")

    try:
        auth_bytes = b64u_decode(auth)
    except ValueError:
        raise DomainValidationError("auth", "Invalid auth key encoding") from None
    if len(auth_bytes) != 16:
        raise DomainValidationError("auth", "auth key must be 16 bytes")

    return clean_endpoint, b64u_encode(p256dh_bytes), b64u_encode(auth_bytes)


class CryptoBackend(Protocol):
    async def generate_ecdh_keypair(self) -> tuple[object, bytes]: ...

    async def ecdh_derive_secret(self, private_key: object, peer_pub_65: bytes) -> bytes: ...

    async def aes_gcm_encrypt(self, key_16: bytes, nonce_12: bytes, plaintext: bytes) -> bytes: ...

    async def ecdsa_p256_sign(self, pub_65: bytes, priv_32: bytes, data: bytes) -> bytes: ...


async def encrypt_aes128gcm(
    payload: bytes,
    ua_pub_65: bytes,
    auth_16: bytes,
    crypto: CryptoBackend,
    *,
    salt: bytes | None = None,
    as_keypair: tuple[object, bytes] | None = None,
) -> bytes:
    """Encrypt push payload using RFC 8291 aes128gcm content encoding."""

    if len(payload) > MAX_PAYLOAD_BYTES:
        raise ValueError(f"Payload exceeds {MAX_PAYLOAD_BYTES} bytes")
    salt_16 = salt if salt is not None else os.urandom(16)
    as_priv, as_pub_65 = (
        as_keypair if as_keypair is not None else await crypto.generate_ecdh_keypair()
    )
    ecdh_secret = await crypto.ecdh_derive_secret(as_priv, ua_pub_65)

    prk_key = hmac.digest(auth_16, ecdh_secret, "sha256")
    ikm = hmac.digest(prk_key, b"WebPush: info\x00" + ua_pub_65 + as_pub_65 + b"\x01", "sha256")
    prk = hmac.digest(salt_16, ikm, "sha256")
    cek = hmac.digest(prk, b"Content-Encoding: aes128gcm\x00\x01", "sha256")[:16]
    nonce = hmac.digest(prk, b"Content-Encoding: nonce\x00\x01", "sha256")[:12]

    ciphertext = await crypto.aes_gcm_encrypt(cek, nonce, payload + b"\x02")
    return salt_16 + struct.pack(">IB", 4096, 65) + as_pub_65 + ciphertext


async def build_vapid_headers(
    endpoint: str,
    vapid: VapidConfig,
    crypto: CryptoBackend,
    *,
    now: int | None = None,
) -> dict[str, str]:
    """Build RFC 8292 VAPID Authorization header using ES256."""

    parts = urlsplit(endpoint)
    host = (parts.hostname or "").lower()
    port = parts.port
    scheme = parts.scheme.lower()
    aud = f"{scheme}://{host}" if port in (None, 443) else f"{scheme}://{host}:{port}"
    exp = (int(time.time()) if now is None else now) + VAPID_EXP_SECONDS

    header_json = json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode("ascii")
    claims_json = json.dumps(
        {"aud": aud, "exp": exp, "sub": vapid.subject},
        separators=(",", ":"),
    ).encode("utf-8")
    h = b64u_encode(header_json)
    p = b64u_encode(claims_json)
    signing_input = f"{h}.{p}".encode("ascii")
    sig_raw = await crypto.ecdsa_p256_sign(
        vapid.public_key_bytes,
        vapid.private_key_bytes,
        signing_input,
    )
    sig_b64 = b64u_encode(sig_raw)
    return {"Authorization": f"vapid t={h}.{p}.{sig_b64}, k={vapid.public_key}"}


class WebCryptoBackend:
    """Cloudflare Workers WebCrypto backend via Pyodide JS FFI."""

    async def generate_ecdh_keypair(self) -> tuple[object, bytes]:
        import js
        from pyodide.ffi import to_js

        subtle = js.crypto.subtle
        kp = await subtle.generateKey(
            _js_obj({"name": "ECDH", "namedCurve": "P-256"}),
            True,
            to_js(["deriveBits"]),
        )
        raw_pub = (await subtle.exportKey("raw", kp.publicKey)).to_bytes()
        return kp.privateKey, bytes(raw_pub)

    async def ecdh_derive_secret(self, private_key: object, peer_pub_65: bytes) -> bytes:
        import js
        from pyodide.ffi import to_js

        subtle = js.crypto.subtle
        peer = await subtle.importKey(
            "raw",
            _to_uint8(peer_pub_65),
            _js_obj({"name": "ECDH", "namedCurve": "P-256"}),
            False,
            to_js([]),
        )
        bits = await subtle.deriveBits(
            _js_obj({"name": "ECDH", "public": peer}),
            private_key,
            256,
        )
        return bytes(bits.to_bytes())

    async def aes_gcm_encrypt(self, key_16: bytes, nonce_12: bytes, plaintext: bytes) -> bytes:
        import js
        from pyodide.ffi import to_js

        subtle = js.crypto.subtle
        key = await subtle.importKey(
            "raw",
            _to_uint8(key_16),
            _js_obj({"name": "AES-GCM"}),
            False,
            to_js(["encrypt"]),
        )
        ct = await subtle.encrypt(
            _js_obj({"name": "AES-GCM", "iv": _to_uint8(nonce_12)}),
            key,
            _to_uint8(plaintext),
        )
        return bytes(ct.to_bytes())

    async def ecdsa_p256_sign(self, pub_65: bytes, priv_32: bytes, data: bytes) -> bytes:
        import js
        from pyodide.ffi import to_js

        subtle = js.crypto.subtle
        jwk = {
            "kty": "EC",
            "crv": "P-256",
            "x": b64u_encode(pub_65[1:33]),
            "y": b64u_encode(pub_65[33:65]),
            "d": b64u_encode(priv_32),
            "ext": False,
        }
        key = await subtle.importKey(
            "jwk",
            _js_obj(jwk),
            _js_obj({"name": "ECDSA", "namedCurve": "P-256"}),
            False,
            to_js(["sign"]),
        )
        sig = await subtle.sign(
            _js_obj({"name": "ECDSA", "hash": "SHA-256"}),
            key,
            _to_uint8(data),
        )
        return bytes(sig.to_bytes())


async def worker_push_post(url: str, headers: dict[str, str], body: bytes) -> int:
    """POST encrypted push body using Cloudflare Workers fetch."""

    import js
    from workers import fetch

    fetch_kwargs: dict[str, Any] = {
        "method": "POST",
        "headers": headers,
        "body": _to_uint8(body),
        "redirect": "manual",
    }
    abort_signal = getattr(js, "AbortSignal", None)
    if abort_signal is not None and hasattr(abort_signal, "timeout"):
        fetch_kwargs["signal"] = abort_signal.timeout(int(PUSH_TIMEOUT_SECONDS * 1000))
    response = await fetch(url, **fetch_kwargs)
    status = int(response.status)
    raw_resp = getattr(response, "js_object", response)
    body_stream = getattr(raw_resp, "body", None)
    if body_stream is not None and hasattr(body_stream, "cancel"):
        with contextlib.suppress(Exception):
            await body_stream.cancel()
    return status


class WebPushNotifier:
    """Send RFC 8291 + RFC 8292 Web Push notifications to workspace subscriptions."""

    def __init__(
        self,
        repo: Any,
        vapid: VapidConfig,
        *,
        crypto: CryptoBackend | None = None,
        post_fn: PushPostFn | None = None,
        timeout_seconds: float = PUSH_TIMEOUT_SECONDS,
    ) -> None:
        self.repo = repo
        self.vapid = vapid
        self.crypto = crypto if crypto is not None else WebCryptoBackend()
        self.post_fn = post_fn if post_fn is not None else worker_push_post
        self.timeout_seconds = timeout_seconds

    async def notify(self, workspace_id: str, event: NotificationEvent) -> bool:
        subs = await self.repo.list_push_subscriptions(workspace_id)
        if not subs:
            return False

        payload_bytes = json.dumps(
            {
                "title": event.title[:MAX_TITLE_CHARS],
                "body": event.body[:MAX_BODY_CHARS],
                "url": event.url,
                "tag": event.tag,
                "kind": event.kind,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")

        delivered = 0
        for sub in subs:
            sub_id = sub.get("id", "")
            try:
                endpoint = sub["endpoint"]
                ua_pub_65 = b64u_decode(sub["p256dh"])
                auth_16 = b64u_decode(sub["auth"])
                body = await encrypt_aes128gcm(payload_bytes, ua_pub_65, auth_16, self.crypto)
                headers = await build_vapid_headers(endpoint, self.vapid, self.crypto)
                headers["Content-Encoding"] = "aes128gcm"
                headers["Content-Type"] = "application/octet-stream"
                headers["TTL"] = str(PUSH_TTL_SECONDS)
                headers["Urgency"] = "normal"
                status = await asyncio.wait_for(
                    self.post_fn(endpoint, headers, body),
                    timeout=self.timeout_seconds,
                )
                if status in (404, 410):
                    await self.repo.delete_push_subscription_by_id(sub_id, workspace_id)
                elif 200 <= status < 300:
                    delivered += 1
                    try:
                        await self.repo.touch_push_subscription_last_used(sub_id, workspace_id)
                    except Exception as exc:
                        print(
                            json.dumps(
                                {
                                    "event": "webpush_touch_failed",
                                    "workspace_id": workspace_id,
                                    "subscription_id": sub_id,
                                    "kind": event.kind,
                                    "error": str(exc),
                                }
                            )
                        )
                else:
                    print(
                        json.dumps(
                            {
                                "event": "webpush_delivery_failed",
                                "workspace_id": workspace_id,
                                "subscription_id": sub_id,
                                "kind": event.kind,
                                "status": status,
                            }
                        )
                    )
            except Exception as exc:
                print(
                    json.dumps(
                        {
                            "event": "webpush_delivery_error",
                            "workspace_id": workspace_id,
                            "subscription_id": sub_id,
                            "kind": event.kind,
                            "error": str(exc),
                        }
                    )
                )
        return delivered > 0
