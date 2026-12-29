import json
import posixpath
from datetime import UTC, datetime
from urllib.parse import unquote, urlsplit

from app import create_app
from config import Config
from infra.cron import ingest_fx_rates, process_recurring_due, worker_fetch_text
from infra.d1_repo import D1Repository
from infra.notifier import build_notifier
from workers import WorkerEntrypoint, asgi

app = create_app()

STATIC_EXACT = frozenset(
    {
        "/htmx.min.js",
        "/app.js",
        "/styles.css",
        "/manifest.json",
        "/favicon.ico",
        "/favicon.svg",
        "/sw.js",
    }
)


def _is_static_asset_request(request) -> bool:
    if request.method not in ("GET", "HEAD"):
        return False
    raw_path = unquote(urlsplit(request.url).path)
    normalized = posixpath.normpath(raw_path)
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    if ".." in raw_path.split("/"):
        return False
    return normalized in STATIC_EXACT or normalized.startswith("/icons/")


class Default(WorkerEntrypoint):
    async def fetch(self, request):
        js_request = getattr(request, "js_object", request)
        if _is_static_asset_request(request):
            return await self.env.ASSETS.fetch(js_request)
        return await asgi.fetch(
            app,
            request,
            self.env,
            self.ctx,
        )

    async def scheduled(self, controller, *args):
        repo = D1Repository(self.env.DB)
        config = Config.from_env(self.env)
        notifier = build_notifier(repo, config)
        fetch_text = worker_fetch_text()
        try:
            fx_count = await ingest_fx_rates(
                repo,
                datetime.now(UTC).date(),
                fetch_text,
                config.allrates_api_key,
            )
        except Exception as exc:
            print(json.dumps({"event": "cron_fx_error", "error": str(exc)}))
            fx_count = 0
        try:
            recurring_stats = await process_recurring_due(
                repo,
                fetch_text,
                notifier=notifier,
            )
        except Exception as exc:
            print(json.dumps({"event": "cron_recurring_fatal", "error": str(exc)}))
            raise
        print(
            json.dumps(
                {
                    "event": "cron_done",
                    "fx_count": fx_count,
                    "recurring": recurring_stats,
                }
            )
        )
