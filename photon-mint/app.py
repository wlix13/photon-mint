from domain.errors import DuplicateCurrency, InsufficientBalance, NotFound, PocketInUse
from domain.models import DomainValidationError
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from web.deps import error_response
from web.routes_cards import router as cards_router
from web.routes_catalog import router as catalog_router
from web.routes_dashboard import router as dashboard_router
from web.routes_exports import router as exports_router
from web.routes_inbox import router as inbox_router
from web.routes_push import router as push_router
from web.routes_recurring import router as recurring_router
from web.routes_settings import router as settings_router
from web.routes_transactions import router as transactions_router


def create_app() -> FastAPI:
    app = FastAPI(title="Ledger")
    app.include_router(dashboard_router)
    app.include_router(cards_router)
    app.include_router(transactions_router)
    app.include_router(settings_router)
    app.include_router(catalog_router)
    app.include_router(exports_router)
    app.include_router(recurring_router)
    app.include_router(inbox_router)
    app.include_router(push_router)

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        if request.url.path != "/health":
            if "cache-control" not in response.headers:
                response.headers["Cache-Control"] = "private, no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.exception_handler(DomainValidationError)
    async def domain_validation_handler(request: Request, exc: DomainValidationError):
        return await error_response(request, exc.message)

    @app.exception_handler(InsufficientBalance)
    async def insufficient_balance_handler(request: Request, exc: InsufficientBalance):
        return await error_response(
            request,
            exc.user_message(),
        )

    @app.exception_handler(DuplicateCurrency)
    async def duplicate_currency_handler(request: Request, exc: DuplicateCurrency):
        return await error_response(
            request,
            str(exc),
        )

    @app.exception_handler(PocketInUse)
    async def pocket_in_use_handler(request: Request, exc: PocketInUse):
        return await error_response(
            request,
            exc.user_message(),
        )

    @app.exception_handler(NotFound)
    async def not_found_handler(request: Request, exc: NotFound):
        return await error_response(
            request,
            f"{exc.resource} not found",
            status_code=404,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, _exc: RequestValidationError):
        return await error_response(
            request,
            "Invalid form submission",
            status_code=422,
        )

    return app
