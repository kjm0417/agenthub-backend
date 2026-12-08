"""Local CLI connections. Authentication credentials remain owned by each CLI."""
import asyncio

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from database import get_db
from services.cli_service import CLI_NAMES, CLI_INFO, connect_cli, provider_status, require_local_cli

router = APIRouter(prefix="/api/auth", tags=["Auth"])


@router.get("/providers")
async def get_providers(request: Request):
    require_local_cli(request)
    statuses = await asyncio.gather(*(provider_status(provider) for provider in CLI_NAMES))
    return [{"id": provider, **status} for provider, status in zip(CLI_NAMES, statuses)]


@router.post("/cli/{provider}")
async def enable_cli(provider: str, request: Request):
    require_local_cli(request)
    if provider not in CLI_NAMES:
        raise HTTPException(404, "Unknown CLI provider")
    await connect_cli(provider)
    return {"connected": True}


@router.delete("/{provider}")
async def disconnect_provider(provider: str, request: Request):
    require_local_cli(request)
    if provider not in CLI_NAMES:
        raise HTTPException(404, "Unknown CLI provider")
    async with get_db() as db:
        await db.execute("DELETE FROM cli_connections WHERE provider = ?", (provider,))
        await db.commit()
    return {"detail": "disconnected"}


# Old bookmarks return to CLI settings. No token exchange or refresh remains active.
@router.get("/connect/{provider}")
async def connect_oauth(provider: str):
    return RedirectResponse("/settings", status_code=303)


@router.get("/start/{provider}")
@router.post("/callback")
@router.post("/refresh/{provider}")
@router.post("/config")
async def retired_oauth():
    raise HTTPException(410, "AgentHub now uses CLI login. Open Settings and connect Claude Code, Codex or Antigravity (agy).")


@router.get("/accounts")
async def list_accounts():
    return []


@router.get("/config")
async def get_config():
    return {provider: {"needs_config": False, "login_command": info["login_command"]}
            for provider, info in CLI_INFO.items()}
