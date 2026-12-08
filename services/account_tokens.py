from datetime import datetime
import json

from fastapi import HTTPException
from database import get_db
from services.key_service import decrypt_key, encrypt_key
from services.oauth_service import refresh_access_token


async def get_access_token(provider: str) -> str:
    async with get_db() as db:
        cursor = await db.execute(
            "SELECT access_token, refresh_token, expires_at, user_info FROM oauth_accounts WHERE provider = ? LIMIT 1",
            (provider,),
        )
        row = await cursor.fetchone()
    if not row:
        raise HTTPException(status_code=400, detail=f"No OAuth account connected for provider: {provider}")

    if provider == "openai" and json.loads(row["user_info"] or "{}").get("plan_usage") is False:
        raise HTTPException(403, "Reconnect ChatGPT and grant plan usage to access models.")
    access_token = decrypt_key(row["access_token"])

    # Auto-refresh if expired
    if row["expires_at"]:
        try:
            expires_at = datetime.fromisoformat(row["expires_at"])
            if datetime.utcnow() >= expires_at and row["refresh_token"]:
                refresh_tok = decrypt_key(row["refresh_token"])
                token_data = await refresh_access_token(provider, refresh_tok)
                access_token = token_data.get("access_token", access_token)
                new_refresh = token_data.get("refresh_token", refresh_tok)
                expires_in = token_data.get("expires_in")
                new_expires_at = None
                if expires_in:
                    from datetime import timedelta
                    new_expires_at = (datetime.utcnow() + timedelta(seconds=int(expires_in))).isoformat()
                now = datetime.utcnow().isoformat()
                async with get_db() as db:
                    await db.execute(
                        """UPDATE oauth_accounts
                           SET access_token = ?, refresh_token = ?, expires_at = ?, updated_at = ?
                           WHERE provider = ?""",
                        (encrypt_key(access_token), encrypt_key(new_refresh), new_expires_at, now, provider),
                    )
                    await db.commit()
        except Exception:
            pass  # Use existing token if refresh fails

    return access_token
