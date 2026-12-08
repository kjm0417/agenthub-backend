"""Run the local backend on Windows and point the development frontend to it."""

import asyncio
import errno
from contextlib import asynccontextmanager
from pathlib import Path
import re
import socket

import uvicorn

from main import app


FRONTEND = Path(__file__).resolve().parents[1] / "frontend"
PORT = 8012


def select_backend(frontend: Path, port: int) -> None:
    env_file = frontend / ".env.development.local"
    previous = env_file.read_text(encoding="utf-8-sig") if env_file.exists() else ""
    setting = f"AGENTHUB_BACKEND_URL=http://127.0.0.1:{port}"
    key = r"(?m)^[ \t]*AGENTHUB_BACKEND_URL[ \t]*=[^\n]*"
    updated = re.sub(key, lambda _: setting, previous) if re.search(key, previous) else (
        previous + ("" if not previous or previous.endswith("\n") else "\n") + setting + "\n"
    )
    if updated != previous:
        env_file.write_text(updated, encoding="utf-8")
    # Next computes external rewrites on startup. Reload even if only the env file changed.
    (frontend / "next.config.ts").touch(exist_ok=True)


async def main() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind(("127.0.0.1", PORT))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE and getattr(exc, "winerror", None) != 10048:
                raise SystemExit(f"Cannot listen on 127.0.0.1:{PORT}: {exc}") from exc
            raise SystemExit(f"Port {PORT} is already in use. Check the existing backend window.") from exc

        original_lifespan = app.router.lifespan_context

        @asynccontextmanager
        async def local_lifespan(application):
            async with original_lifespan(application):
                select_backend(FRONTEND, PORT)
                print(f"AgentHub backend: http://127.0.0.1:{PORT}", flush=True)
                yield

        app.router.lifespan_context = local_lifespan
        config = uvicorn.Config(app, host="127.0.0.1", port=PORT, access_log=False, lifespan="on")
        server = uvicorn.Server(config)
        await server.serve(sockets=[listener])
        if not server.started:
            raise SystemExit("Backend startup failed. See the error above.")


if __name__ == "__main__":
    asyncio.run(main())
