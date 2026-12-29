from typing import Annotated

from config import Config
from domain.models import DomainValidationError, User, Workspace
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from infra.notifier import NotificationEvent, build_notifier
from infra.repository import Repository
from infra.webpush import parse_vapid_config, validate_push_subscription

from web.deps import get_config, get_repo, require_same_origin, require_user

router = APIRouter(dependencies=[Depends(require_same_origin)])

MAX_PUSH_SUBSCRIPTIONS = 10


@router.get("/push/vapid-public-key")
async def vapid_public_key(
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    config: Annotated[Config, Depends(get_config)] = None,
) -> JSONResponse:
    vapid = parse_vapid_config(
        config.vapid_public_key,
        config.vapid_private_key,
        config.vapid_subject,
    )
    return JSONResponse(
        {
            "public_key": vapid.public_key if vapid is not None else "",
            "configured": vapid is not None,
        }
    )


@router.post("/push/subscribe")
async def push_subscribe(
    request: Request,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
) -> JSONResponse:
    user, workspace = user_ws
    try:
        body = await request.json()
    except Exception:
        raise DomainValidationError("subscription", "Invalid JSON payload") from None
    if not isinstance(body, dict):
        raise DomainValidationError("subscription", "Invalid subscription payload")
    keys = body.get("keys")
    if isinstance(keys, dict):
        raw_p256dh = str(keys.get("p256dh", "") or "")
        raw_auth = str(keys.get("auth", "") or "")
    else:
        raw_p256dh = str(body.get("p256dh", "") or "")
        raw_auth = str(body.get("auth", "") or "")
    raw_endpoint = str(body.get("endpoint", "") or "")
    endpoint, p256dh, auth = validate_push_subscription(
        raw_endpoint,
        raw_p256dh,
        raw_auth,
    )
    user_agent = request.headers.get("user-agent", "")[:200]
    saved = await repo.upsert_push_subscription(
        workspace.id,
        user.id,
        endpoint,
        p256dh,
        auth,
        user_agent,
        max_subscriptions=MAX_PUSH_SUBSCRIPTIONS,
    )
    if not saved:
        raise DomainValidationError(
            "subscription",
            f"Maximum of {MAX_PUSH_SUBSCRIPTIONS} push devices reached",
        )
    count = await repo.count_push_subscriptions(workspace.id)
    return JSONResponse({"status": "ok", "count": count})


@router.post("/push/unsubscribe")
async def push_unsubscribe(
    request: Request,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
) -> JSONResponse:
    user, workspace = user_ws
    try:
        body = await request.json()
    except Exception:
        raise DomainValidationError("subscription", "Invalid JSON payload") from None
    endpoint = str(body.get("endpoint", "") or "").strip() if isinstance(body, dict) else ""
    if endpoint:
        await repo.delete_push_subscription_by_endpoint(workspace.id, user.id, endpoint)
    count = await repo.count_push_subscriptions(workspace.id)
    return JSONResponse({"status": "ok", "count": count})


@router.post("/push/test")
async def push_test(
    request: Request,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
    config: Annotated[Config, Depends(get_config)] = None,
) -> JSONResponse:
    _user, workspace = user_ws
    notifier = getattr(request.app.state, "notifier", None) or build_notifier(repo, config)
    delivered = await notifier.notify(
        workspace.id,
        NotificationEvent(
            kind="test",
            title="Ledger notifications active",
            body="Push notifications are working on this device.",
            url="/settings",
            tag="test",
        ),
    )
    vapid = parse_vapid_config(
        config.vapid_public_key,
        config.vapid_private_key,
        config.vapid_subject,
    )
    configured = getattr(request.app.state, "notifier", None) is not None or vapid is not None
    return JSONResponse(
        {
            "status": "ok" if configured else "unavailable",
            "delivered": delivered,
        }
    )
