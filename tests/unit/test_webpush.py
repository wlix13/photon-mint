import hmac
import json
import struct

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from domain.models import DomainValidationError
from infra.notifier import NotificationEvent
from infra.webpush import (
    VAPID_EXP_SECONDS,
    WebPushNotifier,
    b64u_decode,
    b64u_encode,
    build_vapid_headers,
    encrypt_aes128gcm,
    parse_vapid_config,
    validate_push_subscription,
)

pytestmark = pytest.mark.unit


def _priv_from_bytes(priv_32: bytes) -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int.from_bytes(priv_32, "big"), ec.SECP256R1())


def _pub_from_bytes(pub_65: bytes) -> ec.EllipticCurvePublicKey:
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pub_65)


class CryptographyBackend:
    async def generate_ecdh_keypair(self) -> tuple[object, bytes]:
        priv = ec.generate_private_key(ec.SECP256R1())
        pub_bytes = priv.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
        return priv, pub_bytes

    async def ecdh_derive_secret(self, private_key: object, peer_pub_65: bytes) -> bytes:
        assert isinstance(private_key, ec.EllipticCurvePrivateKey)
        return private_key.exchange(ec.ECDH(), _pub_from_bytes(peer_pub_65))

    async def aes_gcm_encrypt(self, key_16: bytes, nonce_12: bytes, plaintext: bytes) -> bytes:
        return AESGCM(key_16).encrypt(nonce_12, plaintext, None)

    async def ecdsa_p256_sign(self, pub_65: bytes, priv_32: bytes, data: bytes) -> bytes:
        priv = _priv_from_bytes(priv_32)
        der_sig = priv.sign(data, ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der_sig)
        return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _decrypt_aes128gcm(body: bytes, ua_priv_32: bytes, auth_16: bytes) -> bytes:
    salt_16 = body[:16]
    rs, idlen = struct.unpack(">IB", body[16:21])
    assert rs == 4096
    assert idlen == 65
    as_pub_65 = body[21 : 21 + idlen]
    ciphertext = body[21 + idlen :]

    ua_priv = _priv_from_bytes(ua_priv_32)
    ua_pub_65 = ua_priv.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    ecdh_secret = ua_priv.exchange(ec.ECDH(), _pub_from_bytes(as_pub_65))
    prk_key = hmac.digest(auth_16, ecdh_secret, "sha256")
    ikm = hmac.digest(prk_key, b"WebPush: info\x00" + ua_pub_65 + as_pub_65 + b"\x01", "sha256")
    prk = hmac.digest(salt_16, ikm, "sha256")
    cek = hmac.digest(prk, b"Content-Encoding: aes128gcm\x00\x01", "sha256")[:16]
    nonce = hmac.digest(prk, b"Content-Encoding: nonce\x00\x01", "sha256")[:12]

    padded = AESGCM(cek).decrypt(nonce, ciphertext, None)
    assert padded.endswith(b"\x02")
    return padded[:-1]


async def test_encrypt_aes128gcm_rfc8291_appendix_a_vector() -> None:
    plaintext = b"When I grow up, I want to be a watermelon"
    ua_pub = b64u_decode(
        "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
    )
    ua_priv = b64u_decode("q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94")
    as_pub = b64u_decode(
        "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8"
    )
    as_priv = b64u_decode("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw")
    auth = b64u_decode("BTBZMqHH6r4Tts7J_aSIgg")
    salt = b64u_decode("DGv6ra1nlYgDCS1FRnbzlw")

    expected_body = b64u_decode(
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYW"
        "AmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgS"
        "xsj_Qulcy4a-fN"
    )
    body = await encrypt_aes128gcm(
        plaintext,
        ua_pub,
        auth,
        CryptographyBackend(),
        salt=salt,
        as_keypair=(_priv_from_bytes(as_priv), as_pub),
    )

    assert len(body) == 144
    assert body[:21] == salt + b"\x00\x00\x10\x00\x41"
    assert body[21:86] == as_pub
    assert len(body[86:]) == 58
    assert body == expected_body
    assert _decrypt_aes128gcm(body, ua_priv, auth) == plaintext


async def test_build_vapid_headers_es256_signature_and_claims() -> None:
    priv = ec.generate_private_key(ec.SECP256R1())
    pub_bytes = priv.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    priv_bytes = priv.private_numbers().private_value.to_bytes(32, "big")
    vapid = parse_vapid_config(
        b64u_encode(pub_bytes),
        b64u_encode(priv_bytes),
        "mailto:ops@example.com",
    )
    assert vapid is not None

    now = 1_700_000_000
    headers = await build_vapid_headers(
        "https://fcm.googleapis.com:443/fcm/send/token-123",
        vapid,
        CryptographyBackend(),
        now=now,
    )
    auth_header = headers["Authorization"]
    assert auth_header.startswith("vapid t=")
    token_part, key_part = auth_header.removeprefix("vapid ").split(", ")
    jwt_str = token_part.removeprefix("t=")
    assert key_part == f"k={vapid.public_key}"

    h_b64, p_b64, sig_b64 = jwt_str.split(".")
    jwt_header = json.loads(b64u_decode(h_b64))
    jwt_claims = json.loads(b64u_decode(p_b64))
    assert jwt_header == {"typ": "JWT", "alg": "ES256"}
    assert jwt_claims == {
        "aud": "https://fcm.googleapis.com",
        "exp": now + VAPID_EXP_SECONDS,
        "sub": "mailto:ops@example.com",
    }

    raw_sig = b64u_decode(sig_b64)
    assert len(raw_sig) == 64
    r = int.from_bytes(raw_sig[:32], "big")
    s = int.from_bytes(raw_sig[32:], "big")
    der_sig = encode_dss_signature(r, s)
    priv.public_key().verify(
        der_sig,
        f"{h_b64}.{p_b64}".encode("ascii"),
        ec.ECDSA(hashes.SHA256()),
    )


@pytest.mark.parametrize(
    ("endpoint", "pub", "auth", "ok"),
    [
        (
            "https://web.push.apple.com/Q123",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 16),
            True,
        ),
        (
            "https://us-east.push.apple.com/Q456",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 16),
            True,
        ),
        (
            "https://fcm.googleapis.com/fcm/send/abc",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 16),
            True,
        ),
        (
            "https://updates.push.services.mozilla.com/wpush/v2/xyz",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 16),
            True,
        ),
        (
            "https://wns2-par02p.notify.windows.com/w/?token=abc",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 16),
            True,
        ),
        (
            "http://fcm.googleapis.com/fcm/send/abc",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 16),
            False,
        ),
        (
            "https://evil.example.com/push",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 16),
            False,
        ),
        (
            "https://evil.googleapis.com/fcm/send/abc",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 16),
            False,
        ),
        (
            "https://notify.windows.com/w/?token=abc",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 16),
            False,
        ),
        (
            "https://fcm.googleapis.com/",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 16),
            False,
        ),
        (
            "https://user:pass@fcm.googleapis.com/fcm/send/abc",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 16),
            False,
        ),
        (
            r"https://evil.example.com\.push.apple.com/p",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 16),
            False,
        ),
        (
            "https://[invalid/p",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 16),
            False,
        ),
        (
            "https://.push.apple.com/p",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 16),
            False,
        ),
        (
            "https://fcm.googleapis.com/fcm/\tsend/abc",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 16),
            False,
        ),
        (
            "https://fcm.googleapis.com/fcm/send/abc",
            b64u_encode(b"\x04" * 32),
            b64u_encode(b"\x01" * 16),
            False,
        ),
        (
            "https://fcm.googleapis.com/fcm/send/abc",
            b64u_encode(b"\x04" + b"\x11" * 64),
            b64u_encode(b"\x01" * 8),
            False,
        ),
    ],
)
def test_validate_push_subscription(endpoint: str, pub: str, auth: str, ok: bool) -> None:
    if ok:
        assert validate_push_subscription(endpoint, pub, auth) == (endpoint, pub, auth)
    else:
        with pytest.raises(DomainValidationError):
            validate_push_subscription(endpoint, pub, auth)


class _FakeRepo:
    def __init__(self, subs: list[dict]) -> None:
        self.subs = list(subs)
        self.deleted: list[tuple[str, str]] = []
        self.touched: list[tuple[str, str]] = []

    async def list_push_subscriptions(self, workspace_id: str) -> list[dict]:
        return list(self.subs)

    async def delete_push_subscription_by_id(self, sub_id: str, workspace_id: str) -> None:
        self.deleted.append((sub_id, workspace_id))

    async def touch_push_subscription_last_used(self, sub_id: str, workspace_id: str) -> None:
        self.touched.append((sub_id, workspace_id))


def _make_vapid_and_sub() -> tuple[object, dict[str, str], bytes, bytes]:
    vapid_priv = ec.generate_private_key(ec.SECP256R1())
    vapid = parse_vapid_config(
        b64u_encode(
            vapid_priv.public_key().public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
        ),
        b64u_encode(vapid_priv.private_numbers().private_value.to_bytes(32, "big")),
        "https://photon-mint.example.com",
    )
    assert vapid is not None

    ua_priv = ec.generate_private_key(ec.SECP256R1())
    ua_priv_bytes = ua_priv.private_numbers().private_value.to_bytes(32, "big")
    ua_pub_b64 = b64u_encode(
        ua_priv.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
    )
    auth_bytes = b"\xaa" * 16
    sub = {
        "id": "sub-1",
        "endpoint": "https://fcm.googleapis.com/fcm/send/1",
        "p256dh": ua_pub_b64,
        "auth": b64u_encode(auth_bytes),
    }
    return vapid, sub, ua_priv_bytes, auth_bytes


async def test_webpush_notifier_lifecycle_and_isolation() -> None:
    vapid, sub1, ua_priv_bytes, auth_bytes = _make_vapid_and_sub()
    sub2 = {**sub1, "id": "sub-2", "endpoint": "https://fcm.googleapis.com/fcm/send/2"}
    sub3 = {**sub1, "id": "sub-3", "endpoint": "https://fcm.googleapis.com/fcm/send/3"}
    sub4 = {**sub1, "id": "sub-4", "endpoint": "https://fcm.googleapis.com/fcm/send/4"}

    repo = _FakeRepo([sub1, sub2, sub3, sub4])
    sent: dict[str, tuple[dict[str, str], bytes]] = {}

    async def fake_post(url: str, headers: dict[str, str], body: bytes) -> int:
        sent[url] = (headers, body)
        if url.endswith("/1"):
            return 201
        if url.endswith("/2"):
            return 410
        if url.endswith("/3"):
            return 503
        raise RuntimeError("boom")

    notifier = WebPushNotifier(repo, vapid, crypto=CryptographyBackend(), post_fn=fake_post)
    event = NotificationEvent(
        kind="due",
        title="Subscription due",
        body="Netflix $15.99",
        url="/inbox",
        tag="rec-1",
    )
    result = await notifier.notify("ws-1", event)

    assert result is True
    assert repo.touched == [("sub-1", "ws-1")]
    assert repo.deleted == [("sub-2", "ws-1")]

    headers, body = sent[sub1["endpoint"]]
    assert headers["Content-Encoding"] == "aes128gcm"
    assert headers["Content-Type"] == "application/octet-stream"
    assert headers["TTL"] == "86400"
    assert headers["Urgency"] == "normal"
    assert headers["Authorization"].startswith("vapid t=")

    decrypted = json.loads(_decrypt_aes128gcm(body, ua_priv_bytes, auth_bytes))
    assert decrypted == {
        "title": "Subscription due",
        "body": "Netflix $15.99",
        "url": "/inbox",
        "tag": "rec-1",
        "kind": "due",
    }

    class _TouchFailRepo(_FakeRepo):
        async def touch_push_subscription_last_used(self, sub_id: str, workspace_id: str) -> None:
            raise RuntimeError("db busy")

    touch_fail = WebPushNotifier(
        _TouchFailRepo([sub1]), vapid, crypto=CryptographyBackend(), post_fn=fake_post
    )
    assert await touch_fail.notify("ws-1", event) is True

    import asyncio

    async def slow_then_ok(url: str, headers: dict[str, str], body: bytes) -> int:
        if url.endswith("/4"):
            await asyncio.sleep(1.0)
        return 201

    timed = WebPushNotifier(
        _FakeRepo([sub4, sub1]),
        vapid,
        crypto=CryptographyBackend(),
        post_fn=slow_then_ok,
        timeout_seconds=0.05,
    )
    assert await timed.notify("ws-1", event) is True
