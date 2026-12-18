"""FastAPI backend for the Telegram Mini App."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from config import Settings
from integration import get_field, load_repository, repo_call

logger = logging.getLogger(__name__)
WEB_DIR = Path(__file__).resolve().parent / "web"
MAX_PAGE_SIZE = 50
MAX_COLLECTION_SCAN = 100_000
RARITY_ORDER = {"common": 1, "uncommon": 2, "rare": 3, "epic": 4, "legendary": 5}


class InitDataError(ValueError):
    """Invalid, expired or forged Telegram Web App initData."""


@dataclass(frozen=True, slots=True)
class TelegramIdentity:
    telegram_id: int
    username: str | None
    display_name: str


@dataclass(frozen=True, slots=True)
class AuthContext:
    identity: TelegramIdentity
    user_id: int


def validate_init_data(
    init_data: str,
    bot_token: str,
    max_age_seconds: int = 3600,
    *,
    now: int | None = None,
) -> TelegramIdentity:
    """Verify Telegram's HMAC signature and auth_date, then parse its user object.

    The client-supplied user ID is never trusted independently of this signature.
    """
    if not init_data or not bot_token:
        raise InitDataError("missing_init_data")
    if len(init_data) > 16_384:
        raise InitDataError("init_data_too_large")
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    except ValueError as exc:
        raise InitDataError("malformed_init_data") from exc
    values: dict[str, str] = {}
    for key, value in pairs:
        if key in values:
            raise InitDataError("duplicate_field")
        values[key] = value

    received_hash = values.pop("hash", None)
    if not received_hash or len(received_hash) != 64:
        raise InitDataError("missing_hash")
    if any(char not in "0123456789abcdef" for char in received_hash.lower()):
        raise InitDataError("invalid_hash")

    data_check_string = "\n".join(f"{key}={values[key]}" for key in sorted(values))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    calculated_hash = hmac.new(
        secret_key,
        data_check_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(calculated_hash, received_hash.lower()):
        raise InitDataError("signature_mismatch")

    try:
        auth_date = int(values["auth_date"])
    except (KeyError, ValueError) as exc:
        raise InitDataError("invalid_auth_date") from exc
    current_time = int(time.time()) if now is None else int(now)
    if auth_date > current_time + 30:
        raise InitDataError("auth_date_in_future")
    if current_time - auth_date > max_age_seconds:
        raise InitDataError("expired_init_data")

    try:
        user_data = json.loads(values["user"])
    except (KeyError, json.JSONDecodeError) as exc:
        raise InitDataError("invalid_user") from exc
    if not isinstance(user_data, dict):
        raise InitDataError("invalid_user")
    telegram_id = user_data.get("id")
    if isinstance(telegram_id, bool) or not isinstance(telegram_id, int) or telegram_id <= 0:
        raise InitDataError("invalid_user_id")

    first_name = user_data.get("first_name")
    last_name = user_data.get("last_name")
    username = user_data.get("username")
    if username is not None and not isinstance(username, str):
        username = None
    display_name = " ".join(
        value.strip()
        for value in (first_name, last_name)
        if isinstance(value, str) and value.strip()
    ) or (username or f"Игрок {telegram_id}")
    return TelegramIdentity(
        telegram_id=telegram_id,
        username=username,
        display_name=display_name,
    )


def _capture_payload(capture: Any) -> dict[str, Any]:
    capture_id = get_field(capture, "id")
    return {
        "id": capture_id,
        "car_id": get_field(capture, "car_id"),
        "brand": get_field(capture, "brand"),
        "model": get_field(capture, "model"),
        "generation": get_field(capture, "generation"),
        "price_usd": get_field(capture, "price_usd"),
        "rarity": get_field(capture, "rarity"),
        "points": get_field(capture, "points"),
        "created_at": get_field(capture, "created_at"),
        "photo_url": f"/api/captures/{capture_id}/photo" if capture_id is not None else None,
    }


def _leaderboard_payload(rows: list[Any]) -> list[dict[str, Any]]:
    return [
        {
            "place": index,
            "user_id": get_field(row, "user_id"),
            "display_name": get_field(row, "display_name") or get_field(row, "username") or "Игрок",
            "username": get_field(row, "username"),
            "total_points": int(get_field(row, "total_points", 0) or 0),
        }
        for index, row in enumerate(rows, start=1)
    ]


async def _fetch_telegram_photo(
    file_id: str, bot_token: str, *, proxy: str | None = None
) -> tuple[bytes, str]:
    """Download a Telegram photo server-side; never return a token-bearing URL."""
    timeout = httpx.Timeout(12.0, connect=5.0)
    max_bytes = 20 * 1024 * 1024
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, proxy=proxy) as client:
        api_url = f"https://api.telegram.org/bot{bot_token}/getFile"
        response = await client.get(api_url, params={"file_id": file_id})
        response.raise_for_status()
        payload = response.json()
        if not payload.get("ok") or not isinstance(payload.get("result"), dict):
            raise ValueError("telegram_file_unavailable")
        file_path = payload["result"].get("file_path")
        if (
            not isinstance(file_path, str)
            or not file_path
            or len(file_path) > 1024
            or file_path.startswith(("/", "\\"))
            or "\\" in file_path
            or "://" in file_path
            or any(part in {".", ".."} for part in file_path.split("/"))
        ):
            raise ValueError("telegram_file_unavailable")
        safe_path = quote(file_path, safe="/")
        download_url = f"https://api.telegram.org/file/bot{bot_token}/{safe_path}"
        async with client.stream("GET", download_url) as image_response:
            image_response.raise_for_status()
            media_type = image_response.headers.get("content-type", "image/jpeg").split(";", 1)[0]
            # Worker accepts decoded JPEGs only. A few file gateways may label
            # JPEG bytes as application/octet-stream, so verify the signature too.
            if media_type not in {"image/jpeg", "application/octet-stream"}:
                raise ValueError("telegram_file_not_jpeg")
            body = bytearray()
            async for chunk in image_response.aiter_bytes():
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise ValueError("telegram_file_size_invalid")
        if len(body) < 3 or bytes(body[:3]) != b"\xff\xd8\xff":
            raise ValueError("telegram_file_not_jpeg")
        return bytes(body), "image/jpeg"


def create_app(
    repository: Any | None = None,
    settings: Settings | None = None,
    photo_fetcher: Callable[[str, str], Awaitable[tuple[bytes, str]]] | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    app = FastAPI(title="Car Hunt API", docs_url=None, redoc_url=None)
    app.state.repository = repository
    app.state.settings = settings
    app.state.photo_fetcher = photo_fetcher or partial(
        _fetch_telegram_photo, proxy=settings.telegram_proxy_url or None
    )

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")

    def get_repo() -> Any:
        if app.state.repository is None:
            if settings.demo_mode:
                from dev_support import DemoRepository

                app.state.repository = DemoRepository()
                logger.warning(
                    "APP_MODE=demo: API uses in-memory data; no real game progress is stored"
                )
            else:
                app.state.repository = load_repository(settings.db_path)
        return app.state.repository

    async def authenticated_user(
        authorization: str | None = Header(default=None),
        x_telegram_init_data: str | None = Header(default=None),
    ) -> AuthContext:
        raw_init_data = x_telegram_init_data
        if authorization:
            scheme, _, credential = authorization.partition(" ")
            if scheme.lower() == "tma" and credential.strip():
                raw_init_data = credential.strip()
        if not raw_init_data:
            raise HTTPException(status_code=401, detail="Telegram authorization required")
        if not settings.telegram_bot_token:
            raise HTTPException(status_code=503, detail="Telegram authorization unavailable")
        try:
            identity = validate_init_data(
                raw_init_data,
                settings.telegram_bot_token,
                settings.init_data_max_age_seconds,
            )
        except InitDataError:
            # Do not reveal which part of the signed payload failed.
            raise HTTPException(
                status_code=401,
                detail="Invalid or expired Telegram session",
            ) from None

        try:
            user = await repo_call(
                get_repo(),
                "register_user",
                telegram_id=identity.telegram_id,
                username=identity.username,
                display_name=identity.display_name,
            )
            internal_user_id = get_field(user, "id")
            if isinstance(internal_user_id, bool) or not isinstance(internal_user_id, int):
                raise TypeError("repository returned invalid internal user id")
        except Exception as exc:  # noqa: BLE001 - Keep backend details out of auth responses.
            logger.error("Mini App user registration failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=503,
                detail="Game data is temporarily unavailable",
            ) from None
        return AuthContext(identity=identity, user_id=internal_user_id)

    require_auth = Depends(authenticated_user)

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/meta")
    async def meta() -> dict[str, str | None]:
        return {"bot_username": settings.bot_username or None}

    @app.get("/api/profile")
    async def profile(context: AuthContext = require_auth) -> dict[str, Any]:
        repo = get_repo()
        try:
            profile_data = await repo_call(repo, "get_profile", context.user_id)
            recent_page = await repo_call(
                repo,
                "get_collection",
                context.user_id,
                limit=5,
                offset=0,
            )
            rank = await repo_call(repo, "get_user_rank", context.user_id)
            captures = await _load_all_captures(repo, context.user_id)
        except Exception as exc:  # noqa: BLE001 - Translate repository failures to a safe 503.
            logger.error("Mini App profile query failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=503,
                detail="Game data is temporarily unavailable",
            ) from None

        current_rank = int(rank) if rank is not None else None
        expensive = max(
            captures,
            key=lambda item: int(get_field(item, "price_usd", 0) or 0),
            default=None,
        )
        rarest = max(
            captures,
            key=lambda item: (
                RARITY_ORDER.get(str(get_field(item, "rarity", "common")), 0),
                str(get_field(item, "created_at", "")),
            ),
            default=None,
        )
        return {
            "user": {
                "telegram_id": context.identity.telegram_id,
                "username": context.identity.username,
                "display_name": context.identity.display_name,
            },
            "total_points": int(get_field(profile_data, "total_points", 0) or 0),
            "capture_count": int(get_field(profile_data, "capture_count", 0) or 0),
            "distinct_models": int(get_field(profile_data, "distinct_models", 0) or 0),
            "rank": current_rank,
            "recent_captures": [
                _capture_payload(item) for item in (get_field(recent_page, "items", []) or [])
            ],
            "most_expensive": _capture_payload(expensive) if expensive is not None else None,
            "rarest_capture": _capture_payload(rarest) if rarest is not None else None,
        }

    @app.get("/api/collection")
    async def collection(
        limit: int = Query(default=12, ge=1, le=MAX_PAGE_SIZE),
        offset: int = Query(default=0, ge=0),
        context: AuthContext = require_auth,
    ) -> dict[str, Any]:
        try:
            page = await repo_call(
                get_repo(), "get_collection", context.user_id, limit=limit, offset=offset
            )
        except Exception as exc:  # noqa: BLE001 - Translate repository failures to a safe 503.
            logger.error("Mini App collection query failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=503,
                detail="Game data is temporarily unavailable",
            ) from None
        return {
            "items": [_capture_payload(item) for item in (get_field(page, "items", []) or [])],
            "total": int(get_field(page, "total", 0) or 0),
            "offset": int(get_field(page, "offset", offset) or 0),
            "limit": int(get_field(page, "limit", limit) or limit),
        }

    @app.get("/api/leaderboard")
    async def leaderboard(
        context: AuthContext = require_auth,
    ) -> dict[str, Any]:
        repo = get_repo()
        try:
            top_rows = await repo_call(repo, "get_leaderboard", limit=10)
            profile_data = await repo_call(repo, "get_profile", context.user_id)
            rank = await repo_call(repo, "get_user_rank", context.user_id)
        except Exception as exc:  # noqa: BLE001 - Translate repository failures to a safe 503.
            logger.error("Mini App leaderboard query failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=503,
                detail="Game data is temporarily unavailable",
            ) from None
        me = {
            "place": int(rank) if rank is not None else None,
            "user_id": context.user_id,
            "display_name": get_field(get_field(profile_data, "user"), "display_name")
            or context.identity.display_name,
            "username": get_field(get_field(profile_data, "user"), "username"),
            "total_points": int(get_field(profile_data, "total_points", 0) or 0),
        }
        return {"items": _leaderboard_payload(list(top_rows or [])), "me": me}

    @app.get("/api/captures/{capture_id}/photo")
    async def capture_photo(
        capture_id: int,
        context: AuthContext = require_auth,
    ) -> Response:
        if capture_id <= 0:
            raise HTTPException(status_code=404, detail="Photo not found")
        try:
            capture = await _get_owned_capture(get_repo(), context.user_id, capture_id)
        except Exception as exc:  # noqa: BLE001 - Translate repository failures to a safe 503.
            logger.error("Mini App capture lookup failed: %s", type(exc).__name__)
            raise HTTPException(
                status_code=503,
                detail="Game data is temporarily unavailable",
            ) from None
        photo_file_id = get_field(capture, "photo_file_id") if capture is not None else None
        if not photo_file_id:
            raise HTTPException(status_code=404, detail="Photo not found")
        try:
            image_bytes, media_type = await app.state.photo_fetcher(
                str(photo_file_id), settings.telegram_bot_token
            )
        except Exception as exc:  # noqa: BLE001 - Telegram errors can contain the bot token.
            logger.info("Owned capture image unavailable: %s", type(exc).__name__)
            raise HTTPException(status_code=404, detail="Photo not found") from None
        return Response(
            content=image_bytes,
            media_type=media_type,
            headers={
                "Cache-Control": "private, max-age=60",
                "X-Content-Type-Options": "nosniff",
                "Vary": "Authorization, X-Telegram-Init-Data",
            },
        )

    return app


async def _load_all_captures(repository: Any, user_id: int) -> list[Any]:
    """Load pages for profile extrema; bounded to protect the API process."""
    result: list[Any] = []
    offset = 0
    page_size = 500
    while offset < MAX_COLLECTION_SCAN:
        page = await repo_call(
            repository,
            "get_collection",
            user_id,
            limit=page_size,
            offset=offset,
        )
        items = get_field(page, "items", []) or []
        result.extend(items)
        total = int(get_field(page, "total", len(result)) or 0)
        offset += len(items)
        if not items or offset >= total:
            break
    return result


async def _get_owned_capture(repository: Any, user_id: int, capture_id: int) -> Any | None:
    """Find a capture while enforcing ownership, even with the v2.0 repository API.

    If participant 2 adds get_capture(user_id, capture_id), prefer that indexed
    method. Otherwise scan this user's collection pages only; never search globally.
    """
    direct_method = getattr(repository, "get_capture", None)
    if direct_method is not None:
        return await repo_call(repository, "get_capture", user_id, capture_id)

    offset = 0
    page_size = 200
    while offset < MAX_COLLECTION_SCAN:
        page = await repo_call(
            repository,
            "get_collection",
            user_id,
            limit=page_size,
            offset=offset,
        )
        items = get_field(page, "items", []) or []
        for item in items:
            if get_field(item, "id") == capture_id:
                return item
        total = int(get_field(page, "total", len(items)) or 0)
        offset += len(items)
        if not items or offset >= total:
            break
    return None


app = create_app()
