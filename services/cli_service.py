"""Run official CLIs using their own local login; never extract account tokens."""
import asyncio
import json
import os
import shutil
import signal
import subprocess
import tempfile
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException
from starlette.requests import HTTPConnection

from database import get_db
from services.model_catalog import local_models, parse_antigravity, validate_choice

CLI_NAMES = {"anthropic": "claude", "openai": "codex", "google": "agy"}
CLI_INFO = {
    "anthropic": {"name": "Claude Code", "login_command": "claude auth login",
                  "install_url": "https://code.claude.com/docs/en/setup"},
    "openai": {"name": "Codex", "login_command": "codex login",
               "install_url": "https://developers.openai.com/codex/cli"},
    "google": {"name": "Antigravity", "login_command": "agy",
               "install_url": "https://antigravity.google/docs/install?tab=cli"},
}
PACKAGES = {"claude": "@anthropic-ai/claude-code", "codex": "@openai/codex"}


def require_local_cli(connection: HTTPConnection) -> None:
    def local(host: str | None) -> bool:
        if host == "localhost":
            return True
        try:
            address = ip_address(host or "")
            return (getattr(address, "ipv4_mapped", None) or address).is_loopback
        except ValueError:
            return False

    hosts = [connection.client.host if connection.client else None, connection.url.hostname]
    for forwarded in connection.headers.getlist("x-forwarded-for"):
        hosts.extend(part.strip() for part in forwarded.split(","))
    if origin := connection.headers.get("origin"):
        hosts.append(urlsplit(origin).hostname)
    if forwarded_host := connection.headers.get("x-forwarded-host"):
        hosts.append(urlsplit("//" + forwarded_host).hostname)
    if not all(local(host) for host in hosts):
        raise HTTPException(403, "Local CLI access requires a loopback connection.")


def command_prefix(provider: str) -> list[str] | None:
    """Resolve native binaries and npm shims without running a shell."""
    if provider not in CLI_NAMES:
        raise HTTPException(400, "Unknown CLI provider")
    name = CLI_NAMES[provider]
    candidates = []
    override = os.environ.get(f"AGENTHUB_{name.upper()}_PATH")
    if override:
        candidates.append(Path(override))
    for suffix in ([".exe", ".cmd", ""] if os.name == "nt" else [""]):
        if installed := shutil.which(name + suffix):
            candidates.append(Path(installed))
    candidates.append(Path.home() / ".local" / "bin" / (name + ".exe" if os.name == "nt" else name))
    if name == "agy" and os.name == "nt":
        if local_appdata := os.environ.get("LOCALAPPDATA"):
            candidates.append(Path(local_appdata) / "agy" / "bin" / "agy.exe")
        if program_files := os.environ.get("ProgramFiles"):
            candidates.append(Path(program_files) / "Google" / "antigravity-cli" / "agy.exe")
    if os.name == "nt" and os.environ.get("APPDATA"):
        candidates.append(Path(os.environ["APPDATA"]) / "npm" / (name + ".cmd"))
    for candidate in candidates:
        if not candidate.is_file():
            continue
        if candidate.suffix.lower() in (".cmd", ".ps1", ".bat"):
            if name not in PACKAGES:
                continue
            # npm launchers are resolved to their package's JS entry point, so prompt
            # text and model names can never be interpreted by cmd.exe.
            package = candidate.parent / "node_modules" / PACKAGES[name]
            try:
                metadata = json.loads((package / "package.json").read_text(encoding="utf-8"))
                entry = metadata["bin"]
                entry = entry[name] if isinstance(entry, dict) else entry
                script = (package / entry).resolve()
                if not script.is_relative_to(package.resolve()) or not script.is_file():
                    continue
                node = candidate.parent / "node.exe"
                runtime = str(node) if node.is_file() else shutil.which("node")
                if runtime:
                    return [runtime, str(script)]
            except (OSError, ValueError, KeyError, TypeError):
                continue
        else:
            return [str(candidate)]
    return None


def executable(provider: str) -> str | None:
    prefix = command_prefix(provider)
    return prefix[-1] if prefix else None


def _clean_env():
    """Return a copy of os.environ without stale API-key overrides.

    When ANTHROPIC_API_KEY (or similar) is set in the process environment the
    CLI will prefer it over its own OAuth token, which causes "Invalid API key"
    errors if the key is expired or revoked.  Removing these variables lets the
    CLI fall back to its own auth store.
    """
    env = os.environ.copy()
    for key in ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY"):
        env.pop(key, None)
    return env


def _execute(command: list[str], data: str, directory: str, timeout: int):
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=directory, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        start_new_session=os.name != "nt",
        env=_clean_env(),
    ) as process:
        try:
            stdout, stderr = process.communicate(data.encode("utf-8"), timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                os.killpg(process.pid, signal.SIGKILL)
            process.kill()
            process.communicate()
            raise
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


async def run(provider: str, args: list[str], data: str = "", timeout: int = 180,
              login_check: bool = False) -> str:
    name = CLI_NAMES[provider]
    prefix = command_prefix(provider)
    if not prefix:
        raise HTTPException(409, f"{name}: CLI not found. Install it on the backend PC and restart AgentHub.")
    with tempfile.TemporaryDirectory(prefix="agenthub-cli-") as directory:
        try:
            result = await asyncio.to_thread(_execute, [*prefix, *args], data, directory, timeout)
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(504, f"{name}: CLI timed out. Check login and network, then retry.") from exc
        except OSError as exc:
            raise HTTPException(503, f"{name}: could not start the CLI on the backend PC.") from exc
    if result.returncode:
        if login_check:
            raise HTTPException(409, f"Sign in on the backend PC: {CLI_INFO[provider]['login_command']}")
        raise HTTPException(502, f"{name} exited with code {result.returncode}. Check CLI login, quota, model access and network.")
    # Some CLIs print auth status to stderr. Never forward it to the browser.
    output = result.stdout or (result.stderr if login_check else b"")
    return output.decode("utf-8", errors="replace").strip()


async def check_login(provider: str) -> list[dict] | None:
    if provider == "anthropic":
        try:
            status = json.loads(await run(provider, ["auth", "status"], timeout=15, login_check=True))
            if not status.get("loggedIn"):
                raise HTTPException(409, "Sign in on the backend PC: claude auth login")
        except (ValueError, AttributeError) as exc:
            raise HTTPException(502, "Could not read Claude login status. Update Claude Code and try again.") from exc
    elif provider == "openai":
        await run(provider, ["login", "status"], timeout=15, login_check=True)
    elif provider == "google":
        # The CLI checks its own credentials and returns the account's live catalog.
        output = await run(provider, ["models"], timeout=30, login_check=True)
        models = parse_antigravity(output)
        if not models:
            raise HTTPException(409, "Run agy on the backend PC and sign in to Antigravity, then reconnect.")
        return local_models(provider) + models
    else:
        raise HTTPException(400, "Unknown CLI provider")


async def connection_enabled(provider: str) -> bool:
    async with get_db() as db:
        row = await (await db.execute("SELECT models FROM cli_connections WHERE provider = ?", (provider,))).fetchone()
    if not row:
        return False
    try:
        saved = json.loads(row["models"])
        # Only reuse a connection belonging to the currently selected CLI.
        return (isinstance(saved, dict) and saved.get("cli") == CLI_NAMES[provider]) or (
            provider == "anthropic" and isinstance(saved, list))
    except ValueError:
        return False


async def provider_status(provider: str) -> dict:
    installed = command_prefix(provider) is not None
    enabled = await connection_enabled(provider)
    result = {**CLI_INFO[provider], "cli": CLI_NAMES[provider], "installed": installed,
              "configured": installed, "connected": False, "enabled": enabled,
              "models": [], "model_details": [], "login_detected": False}
    # 항상 로컬 모델 목록 보여주기 (빠른 로드)
    local = local_models(provider)
    result.update(models=[item["id"] for item in local], model_details=local)
    if installed and enabled:
        # 연결되어 있으면 최신 로그인 상태 확인
        try:
            catalog = await check_login(provider)
            result["login_detected"] = True
            result["connected"] = enabled
            details = catalog or local
            result.update(models=[item["id"] for item in details], model_details=details)
        except HTTPException as exc:
            result["connection_error"] = exc.detail
    return result


async def connect_cli(provider: str) -> None:
    if not command_prefix(provider):
        raise HTTPException(409, f"Install {CLI_NAMES[provider]} on the backend PC, then restart AgentHub.")
    await check_login(provider)
    async with get_db() as db:
        await db.execute("INSERT OR REPLACE INTO cli_connections(provider, models) VALUES (?, ?)",
                         (provider, json.dumps({"cli": CLI_NAMES[provider]})))
        await db.commit()


def parse_reply(provider: str, output: str) -> dict:
    try:
        tokens = None
        if provider == "openai":
            parts = []
            completed = False
            for line in output.splitlines():
                event = json.loads(line)
                if event.get("type") in ("error", "turn.failed"):
                    raise ValueError("CLI failed")
                if event.get("type") == "item.completed":
                    item = event.get("item", {})
                    if item.get("type") == "agent_message":
                        parts.append(item["text"])
                if event.get("type") == "turn.completed":
                    completed = True
                    usage = event.get("usage") or {}
                    tokens = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
            if not completed:
                raise ValueError("Incomplete turn")
            content = "\n\n".join(parts)
        elif provider == "google":
            results = []
            for line in output.splitlines():
                event = json.loads(line)
                if event.get("event") == "result":
                    results.append(event["result"])
            if len(results) != 1:
                raise ValueError("Missing or ambiguous final result")
            reply = results[0]
            if reply.get("status") != "SUCCESS" or reply.get("error"):
                raise ValueError("CLI failed")
            content = reply.get("response")
            tokens = (reply.get("usage") or {}).get("total_tokens")
        else:
            reply = json.loads(output)
            if reply.get("is_error") or reply.get("error"):
                raise ValueError("CLI failed")
            content = reply.get("result")
            usage = reply.get("usage") or {}
            tokens = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
        if not isinstance(content, str) or not content.strip():
            raise ValueError("No assistant text")
        content = annotate_follow_up_choices(content)
        return {"content": content, "token_usage": tokens}
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(502, "The CLI returned no complete reply. Check its version, login and quota.") from exc


def annotate_follow_up_choices(content: str) -> str:
    """Offer grounded, click-to-answer choices when an assistant clearly asks a question."""
    lines = content.splitlines()
    normalized = {line.strip().lower().rstrip(':：?？') for line in lines}
    headings = {'다음 단계', '선택해 주세요', '선택해주세요', '어떤 방향', '어느 쪽', '다음 중 선택',
                'next steps', 'choose one', 'which option', 'which approach', 'which direction'}
    asks = any(('?' in line or '？' in line or '?' in line or
                any(token in line.lower() for token in ('어떤 쪽', '어느 쪽', '무엇을 원', '선호하시', 'choose', 'which would')))
               for line in lines)
    if not asks and not (normalized & headings):
        return content
    seen: set[str] = set()
    choices = []
    for line in lines:
        item = line.strip()
        if item.startswith(('-', '*', '•')):
            item = item[1:].strip()
        elif len(item) > 2 and item[:1].isdigit() and item[1:3] in ('. ', ') '):
            item = item[3:].strip()
        else:
            continue
        label = item.strip('`*_ ').strip()
        if len(label) < 2 or len(label) > 80 or label.lower() in seen:
            continue
        seen.add(label.lower())
        choices.append(label)
        if len(choices) == 5:
            break
    if not choices:
        return content
    return content.rstrip() + '\n\n<!-- agenthub:follow-up-choices ' + json.dumps(choices, ensure_ascii=False) + ' -->'


async def cli_reply(provider: str, model: str, messages: list[dict], system_prompt: str | None,
                    effort: str | None = None) -> dict:
    effort = effort or None  # normalize empty string to None
    if provider not in CLI_NAMES:
        raise HTTPException(400, "Unknown CLI provider")
    if not await connection_enabled(provider):
        raise HTTPException(409, "Connect the CLI in Settings first.")
    catalog = await check_login(provider)
    validate_choice(catalog or local_models(provider), model, effort)
    turns = ([{"role": "system", "content": system_prompt}] if system_prompt else []) + messages
    prompt = "Continue this conversation. Answer the final user message.\n" + json.dumps(turns, ensure_ascii=False)
    if provider == "anthropic":
        args = ["-p", "--output-format", "json", "--tools", "", "--strict-mcp-config",
                "--disable-slash-commands", "--no-session-persistence", "--setting-sources", ""]
        if effort:
            args.extend(["--effort", effort])
    elif provider == "openai":
        args = ["exec", "--json", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
                "-c", 'approval_policy="never"']
        if effort:
            args.extend(["-c", f'model_reasoning_effort="{effort}"'])
    else:
        args = ["--input-format", "stream-json", "--output-format", "stream-json",
                "--disable-slash-commands", "--sandbox", "--settings",
                json.dumps({"agentMode": "", "toolPermission": "strict",
                            "allowNonWorkspaceAccess": False,
                            "permissions": {"allow": [], "deny": [
                                "command(*)", "read_file(*)", "write_file(*)",
                                "read_url(*)", "execute_url(*)", "mcp(*)"]}})]
        prompt = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
    if model != "default":
        args.extend(["--model", model])
    if provider == "openai":
        args.append("-")
    return parse_reply(provider, await run(provider, args, prompt))
