from typing import Annotated

from domain.errors import NotFound
from domain.models import CategoryKind, DomainValidationError, TxKind, User, Workspace
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from infra.repository import Repository

from web.deps import (
    CHECKBOX_ON,
    combined_response,
    get_repo,
    parse_color,
    parse_name,
    render_template,
    require_same_origin,
    require_user,
)
from web.routes_settings import settings_context, settings_section

router = APIRouter(dependencies=[Depends(require_same_origin)])

VALID_KINDS = (
    TxKind.EXPENSE,
    CategoryKind.INCOME,
    CategoryKind.BOTH,
)


def _validate_kind(raw: str) -> str:
    raw = raw.strip()
    if raw not in VALID_KINDS:
        raise DomainValidationError("kind", "Kind must be expense, income or both")
    return raw


async def _find_category(
    repo: Repository,
    workspace_id: str,
    category_id: str,
) -> dict | None:
    categories = await repo.list_categories(workspace_id)
    archived = await repo.list_archived_categories(workspace_id)
    return next(
        (c for c in (*categories, *archived) if c["id"] == category_id),
        None,
    )


async def _find_tag(
    repo: Repository,
    workspace_id: str,
    tag_id: str,
) -> dict | None:
    tags = await repo.list_tags(workspace_id)
    return next(
        (t for t in tags if t["id"] == tag_id),
        None,
    )


@router.post("/categories")
async def create_category(
    request: Request,
    name: Annotated[str, Form()],
    kind: Annotated[str, Form()],
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    await repo.create_category(
        workspace.id,
        parse_name(name),
        _validate_kind(kind),
    )
    section = await settings_section(
        request,
        "categories",
        await settings_context(repo, user, workspace, request=request),
    )
    return await combined_response(
        section,
        events={"showToast": {"message": "Category added", "tone": "success"}},
    )


@router.get(
    "/partials/category-edit/{category_id}",
    response_class=HTMLResponse,
)
async def category_edit_partial(
    request: Request,
    category_id: str,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    _user, workspace = user_ws
    category = await _find_category(repo, workspace.id, category_id)
    if category is None:
        raise NotFound("Category")
    return await render_template(
        request, "partials/category_edit_modal.html", {"category": category}
    )


@router.patch("/categories/{category_id}")
async def update_category(
    request: Request,
    category_id: str,
    name: Annotated[str, Form()],
    kind: Annotated[str, Form()],
    archive: Annotated[str, Form()] = "",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    if await _find_category(repo, workspace.id, category_id) is None:
        raise NotFound("Category")
    await repo.update_category(
        category_id,
        workspace.id,
        parse_name(name),
        _validate_kind(kind),
        archive in ("1", CHECKBOX_ON),
    )
    section = await settings_section(
        request,
        "categories",
        await settings_context(repo, user, workspace, request=request),
    )
    return await combined_response(
        section,
        events={
            "showToast": {"message": "Category updated", "tone": "success"},
            "closeModal": True,
        },
    )


@router.delete("/categories/{category_id}")
async def delete_category(
    request: Request,
    category_id: str,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    await repo.delete_category(category_id, workspace.id)
    section = await settings_section(
        request,
        "categories",
        await settings_context(repo, user, workspace, request=request),
    )
    return await combined_response(
        section,
        events={"showToast": {"message": "Category deleted", "tone": "success"}},
    )


@router.post("/tags")
async def create_tag(
    request: Request,
    name: Annotated[str, Form()],
    color_hex: Annotated[str, Form()] = "#2dd4bf",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    await repo.create_tag(
        workspace.id,
        parse_name(name),
        parse_color(color_hex),
    )
    section = await settings_section(
        request,
        "tags",
        await settings_context(repo, user, workspace, request=request),
    )
    return await combined_response(
        section,
        events={"showToast": {"message": "Tag added", "tone": "success"}},
    )


@router.get(
    "/partials/tag-edit/{tag_id}",
    response_class=HTMLResponse,
)
async def tag_edit_partial(
    request: Request,
    tag_id: str,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    _user, workspace = user_ws
    tag = await _find_tag(repo, workspace.id, tag_id)
    if tag is None:
        raise NotFound("Tag")
    return await render_template(
        request,
        "partials/tag_edit_modal.html",
        {"tag": tag},
    )


@router.patch("/tags/{tag_id}")
async def update_tag(
    request: Request,
    tag_id: str,
    name: Annotated[str, Form()],
    color_hex: Annotated[str, Form()] = "#2dd4bf",
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    if await _find_tag(repo, workspace.id, tag_id) is None:
        raise NotFound("Tag")
    await repo.update_tag(
        tag_id,
        workspace.id,
        parse_name(name),
        parse_color(color_hex),
    )
    section = await settings_section(
        request,
        "tags",
        await settings_context(repo, user, workspace, request=request),
    )
    return await combined_response(
        section,
        events={
            "showToast": {"message": "Tag updated", "tone": "success"},
            "closeModal": True,
        },
    )


@router.delete("/tags/{tag_id}")
async def delete_tag(
    request: Request,
    tag_id: str,
    user_ws: Annotated[tuple[User, Workspace], Depends(require_user)] = None,
    repo: Annotated[Repository, Depends(get_repo)] = None,
):
    user, workspace = user_ws
    if await _find_tag(repo, workspace.id, tag_id) is None:
        raise NotFound("Tag")
    await repo.delete_tag(tag_id, workspace.id)
    section = await settings_section(
        request,
        "tags",
        await settings_context(repo, user, workspace, request=request),
    )
    return await combined_response(
        section,
        events={"showToast": {"message": "Tag deleted", "tone": "success"}},
    )
