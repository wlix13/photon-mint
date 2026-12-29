from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from infra.webpush import CryptoBackend, PushPostFn, WebPushNotifier, parse_vapid_config


@dataclass(frozen=True)
class NotificationEvent:
    kind: str
    title: str
    body: str
    url: str = "/"
    tag: str = ""


class Notifier(Protocol):
    async def notify(self, workspace_id: str, event: NotificationEvent) -> bool: ...


class NoopNotifier:
    """Drop all notification events."""

    async def notify(self, workspace_id: str, event: NotificationEvent) -> bool:
        return False


class CompositeNotifier:
    """Fan out notifications across channels, isolating per-channel errors."""

    def __init__(self, channels: list[Notifier]) -> None:
        self.channels = list(channels)

    async def notify(self, workspace_id: str, event: NotificationEvent) -> bool:
        delivered = False
        for channel in self.channels:
            try:
                if await channel.notify(workspace_id, event):
                    delivered = True
            except Exception as exc:
                print(
                    json.dumps(
                        {
                            "event": "notifier_channel_error",
                            "workspace_id": workspace_id,
                            "channel": type(channel).__name__,
                            "kind": event.kind,
                            "error": str(exc),
                        }
                    )
                )
        return delivered


def build_notifier(
    repo: Any,
    config: Any,
    *,
    crypto: CryptoBackend | None = None,
    post_fn: PushPostFn | None = None,
) -> Notifier:
    """Build WebPushNotifier when VAPID config valid, else NoopNotifier."""

    vapid = parse_vapid_config(
        config.vapid_public_key,
        config.vapid_private_key,
        config.vapid_subject,
    )
    if vapid is None:
        return NoopNotifier()
    return WebPushNotifier(repo, vapid, crypto=crypto, post_fn=post_fn)
