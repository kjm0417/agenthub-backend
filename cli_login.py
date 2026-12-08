"""Interactive login helper, launched explicitly by the user's Connect-*.cmd."""
import subprocess
import sys
from urllib.error import URLError
from urllib.request import Request, build_opener, ProxyHandler

from services.cli_service import CLI_INFO, command_prefix


def main():
    provider = sys.argv[1]
    info = CLI_INFO[provider]
    prefix = command_prefix(provider)
    if not prefix:
        print(f"Install {info['name']} first: {info['install_url']}")
        return 1
    args = {"anthropic": ["auth", "login"], "openai": ["login"], "google": []}[provider]
    print(f"Sign in using {info['name']}. After signing in, exit the CLI to connect AgentHub.", flush=True)
    result = subprocess.run([*prefix, *args])
    if result.returncode:
        return result.returncode
    try:
        client = build_opener(ProxyHandler({}))
        request = Request(f"http://127.0.0.1:3000/api/auth/cli/{provider}", data=b"", method="POST")
        with client.open(request, timeout=45):
            print("Connected. Open http://127.0.0.1:3000/chat")
    except (OSError, URLError):
        print("Start AgentHub, then choose Connect CLI in Settings.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
