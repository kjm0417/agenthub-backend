"""All inference is delegated to the user's authenticated local CLI."""
from typing import AsyncGenerator

from services.cli_service import cli_reply


async def chat_completion(provider: str, model: str, messages: list[dict],
                          system_prompt: str | None = None, effort: str | None = None) -> dict:
    return await cli_reply(provider, model, messages, system_prompt, effort)


async def chat_stream(provider: str, model: str, messages: list[dict],
                      system_prompt: str | None = None, effort: str | None = None) -> AsyncGenerator[str, None]:
    result = await cli_reply(provider, model, messages, system_prompt, effort)
    yield result["content"]
