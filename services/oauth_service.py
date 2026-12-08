import httpx
import hashlib
import base64
import secrets
import uuid
from jose import jwt
from urllib.parse import urlencode

from services.oauth_config import load_config, save_config

# Claude uses Claude Code's public OAuth client_id
CLAUDE_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"

# OpenAI dynamic registration
OPENAI_DYNAMIC_CLIENT = "dynamic_agent_client"


def _get_host_id() -> str:
    """Get or create a persistent host ID for OpenAI dynamic registration."""
    config = load_config()
    host_id = config.get("_host_id")
    if not host_id or not host_id.startswith(("urn:", "did:")):
        # Earlier versions stored the UUID without the URI prefix.
        host_id = uuid.UUID(host_id).urn if host_id else uuid.uuid4().urn
        config["_host_id"] = host_id
        save_config(config)
    return host_id


def _get_openai_client_id() -> str:
    """Get saved OpenAI issued client_id, or return dynamic_agent_client for first time."""
    config = load_config()
    return config.get("openai", {}).get("issued_client_id", OPENAI_DYNAMIC_CLIENT)


def _save_openai_client_id(issued_client_id: str):
    """Save the issued client_id from OpenAI."""
    config = load_config()
    if "openai" not in config:
        config["openai"] = {}
    config["openai"]["issued_client_id"] = issued_client_id
    save_config(config)


def generate_pkce():
    code_verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(code_verifier.encode()).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return code_verifier, code_challenge


def get_auth_url(provider: str) -> dict:
    """Returns auth_url, state, and code_verifier for the provider."""
    state = secrets.token_urlsafe(32)
    code_verifier, code_challenge = generate_pkce()

    if provider == "anthropic":
        params = {
            "response_type": "code",
            "client_id": CLAUDE_CLIENT_ID,
            "redirect_uri": "http://localhost:3000/auth/callback/anthropic",
            "scope": "user:inference user:profile offline_access",
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "state": state,
        }
        auth_url = f"https://claude.ai/oauth/authorize?{urlencode(params)}"
        return {"auth_url": auth_url, "state": state, "code_verifier": code_verifier}

    elif provider == "openai":
        client_id = _get_openai_client_id()
        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "http://127.0.0.1:3000/auth/callback/openai",
            "scope": "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct",
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "state": state,
            "nonce": secrets.token_urlsafe(16),
            "resource": "https://api.openai.com/v1",
            "ext_agent_host_id": _get_host_id(),
        }
        if client_id == OPENAI_DYNAMIC_CLIENT:
            params["agent_name_hint"] = "AgentHub"
        auth_url = f"https://auth.openai.com/api/accounts/authorize?{urlencode(params)}"
        return {"auth_url": auth_url, "state": state, "code_verifier": code_verifier}

    elif provider == "google":
        config = load_config()
        google_config = config.get("google", {})
        client_id = google_config.get("client_id", "")
        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "http://localhost:3000/auth/callback/google",
            "scope": "openid email profile https://www.googleapis.com/auth/generative-language.retriever",
            "state": state,
            "access_type": "offline",
            "prompt": "consent",
        }
        auth_url = f"https://accounts.google.com/o/oauth2/v2/auth?{urlencode(params)}"
        return {"auth_url": auth_url, "state": state, "code_verifier": None}

    raise ValueError(f"Unknown provider: {provider}")


async def exchange_code(provider: str, code: str, code_verifier: str | None = None, issued_client_id: str | None = None) -> dict:
    """Exchange authorization code for tokens."""
    if provider == "anthropic":
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "http://localhost:3000/auth/callback/anthropic",
            "client_id": CLAUDE_CLIENT_ID,
            "code_verifier": code_verifier,
        }
        async with httpx.AsyncClient() as client:
            resp = await client.post("https://console.anthropic.com/v1/oauth/token", data=data)
            resp.raise_for_status()
            return resp.json()

    elif provider == "openai":
        # Use issued_client_id if available (from callback URL param), otherwise saved one
        client_id = issued_client_id or _get_openai_client_id()

        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "http://127.0.0.1:3000/auth/callback/openai",
            "client_id": client_id,
            "code_verifier": code_verifier,
            "resource": "https://api.openai.com/v1",
        }
        async with httpx.AsyncClient() as client:
            resp = await client.post("https://auth.openai.com/api/accounts/oauth/token", data=data)
            resp.raise_for_status()
            return resp.json()

    elif provider == "google":
        config = load_config()
        google_config = config.get("google", {})
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": "http://localhost:3000/auth/callback/google",
            "client_id": google_config.get("client_id", ""),
            "client_secret": google_config.get("client_secret", ""),
        }
        async with httpx.AsyncClient() as client:
            resp = await client.post("https://oauth2.googleapis.com/token", data=data)
            resp.raise_for_status()
            return resp.json()

    raise ValueError(f"Unknown provider: {provider}")


async def validate_openai_identity(tokens: dict, client_id: str, nonce: str) -> dict:
    issuer = "https://auth.openai.com"
    async with httpx.AsyncClient() as client:
        discovery = await client.get(f"{issuer}/.well-known/openid-configuration")
        discovery.raise_for_status()
        keys = await client.get(discovery.json()["jwks_uri"])
        keys.raise_for_status()
    claims = jwt.decode(tokens["id_token"], keys.json(), algorithms=["RS256"],
                        issuer=issuer, audience=client_id, access_token=tokens.get("access_token"),
                        options={"require_exp": True, "require_sub": True})
    if not nonce or claims.get("nonce") != nonce:
        raise ValueError("The sign-in nonce did not match.")
    return {k: claims[k] for k in ("sub", "email", "name", "picture") if k in claims}


async def refresh_access_token(provider: str, refresh_token: str) -> dict:
    """Refresh an expired access token."""
    if provider == "anthropic":
        data = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": CLAUDE_CLIENT_ID,
        }
        async with httpx.AsyncClient() as client:
            resp = await client.post("https://console.anthropic.com/v1/oauth/token", data=data)
            resp.raise_for_status()
            return resp.json()

    elif provider == "openai":
        client_id = _get_openai_client_id()
        data = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
            "resource": "https://api.openai.com/v1",
        }
        async with httpx.AsyncClient() as client:
            resp = await client.post("https://auth.openai.com/api/accounts/oauth/token", data=data)
            resp.raise_for_status()
            return resp.json()

    elif provider == "google":
        config = load_config()
        google_config = config.get("google", {})
        data = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": google_config.get("client_id", ""),
            "client_secret": google_config.get("client_secret", ""),
        }
        async with httpx.AsyncClient() as client:
            resp = await client.post("https://oauth2.googleapis.com/token", data=data)
            resp.raise_for_status()
            return resp.json()

    raise ValueError(f"Unknown provider: {provider}")


async def get_user_info(provider: str, access_token: str) -> dict | None:
    """Get user info from the provider."""
    if provider == "openai":
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                "https://auth.openai.com/api/accounts/oauth/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if resp.status_code == 200:
                return resp.json()
    elif provider == "google":
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                "https://www.googleapis.com/oauth2/v2/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if resp.status_code == 200:
                return resp.json()
    # Anthropic doesn't have a standard userinfo endpoint
    return None
