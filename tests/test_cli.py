import json
from contextlib import closing
import os
import sqlite3
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

import database
from main import app
from services import cli_service as cli
from services.model_catalog import local_models, parse_antigravity


def agy_reply(text, **overrides):
    return json.dumps({"event": "result", "result": {
        "status": "SUCCESS", "response": text, "usage": {"total_tokens": 5}, **overrides,
    }})


class ReplyTests(unittest.TestCase):
    def test_subprocess_preserves_utf8_stdin_and_special_characters(self):
        with tempfile.TemporaryDirectory() as directory:
            content = '한글 & $(bad) "quote"'
            result = cli._execute(
                [sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"],
                content, directory, 10,
            )
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout.decode("utf-8"), content)

    def test_provider_formats(self):
        cases = [
            ("anthropic", json.dumps({"result": "안녕하세요", "usage": {"input_tokens": 2, "output_tokens": 3}})),
            ("google", agy_reply("안녕하세요")),
            ("openai", '\n'.join(json.dumps(e) for e in [
                {"type": "item.completed", "item": {"type": "agent_message", "text": "안녕하세요"}},
                {"type": "turn.completed", "usage": {"input_tokens": 2, "output_tokens": 3}},
            ])),
        ]
        for provider, output in cases:
            with self.subTest(provider=provider):
                self.assertEqual(cli.parse_reply(provider, output), {"content": "안녕하세요", "token_usage": 5})

    def test_failure_and_incomplete_results_are_not_saved_as_success(self):
        for provider, output in [
            ("anthropic", '{"result":"failure","is_error":true}'),
            ("google", agy_reply("partial", status="ERROR", error="private detail")),
            ("google", agy_reply("partial", status="CANCELLED")),
            ("google", '{"event":"message","message":{"content":"partial"}}'),
            ("google", agy_reply("one") + '\n' + agy_reply("two")),
            ("openai", '{"type":"item.completed","item":{"type":"agent_message","text":"partial"}}'),
            ("openai", '{"type":"turn.failed","error":{"message":"private detail"}}'),
            ("google", "not json"),
        ]:
            with self.subTest(provider=provider, output=output), self.assertRaises(HTTPException) as error:
                cli.parse_reply(provider, output)
            self.assertNotIn("private detail", error.exception.detail)

    def test_codex_cache_and_missing_cache(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"CODEX_HOME": directory}):
            self.assertEqual([m["id"] for m in local_models("openai")], ["default"])
            Path(directory, "models_cache.json").write_text(json.dumps({"models": [
                {"slug": "test-model", "visibility": "list", "supported_reasoning_levels": [{"effort": "high"}]},
                {"slug": "hidden", "visibility": "hide"},
            ]}), encoding="utf-8")
            self.assertEqual(local_models("openai")[1]["efforts"], ["high"])
            self.assertEqual(len(local_models("openai")), 2)

    def test_npm_shim_is_resolved_without_shell(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shim = root / "codex.cmd"
            shim.touch()
            package = root / "node_modules" / "@openai" / "codex"
            package.mkdir(parents=True)
            (package / "package.json").write_text('{"bin":{"codex":"entry.js"}}')
            (package / "entry.js").touch()
            (root / "node.exe").touch()
            with patch.dict(os.environ, {"AGENTHUB_CODEX_PATH": str(shim)}):
                self.assertEqual(cli.command_prefix("openai"), [str(root / "node.exe"), str(package / "entry.js")])

    def test_antigravity_catalog_ignores_progress_and_deduplicates(self):
        models = parse_antigravity("Fetching available models...\nmodel-one\tModel One\nmodel-two  Model Two\nmodel-one\tDuplicate")
        self.assertEqual([m["id"] for m in models], ["model-one", "model-two"])
        self.assertEqual(models[1]["name"], "Model Two")

    def test_follow_up_choices_are_detected_and_encoded_for_the_ui(self):
        text = '어떤 방식이 좋으신가요?\n1. 빠른 구현\n2. 먼저 설계'
        parsed = cli.annotate_follow_up_choices(text)
        choices_json = parsed.split('<!-- agenthub:follow-up-choices ', 1)[1].split(' -->', 1)[0]
        self.assertEqual(json.loads(choices_json), ['빠른 구현', '먼저 설계'])
        no_choices = cli.annotate_follow_up_choices('수정 사항을 완료했습니다.')
        self.assertEqual(no_choices, '수정 사항을 완료했습니다.')

    def test_antigravity_native_override(self):
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory, "agy.exe")
            binary.touch()
            with patch.dict(os.environ, {"AGENTHUB_AGY_PATH": str(binary)}):
                self.assertEqual(cli.command_prefix("google"), [str(binary)])


class LoginTests(unittest.IsolatedAsyncioTestCase):
    async def test_codex_uses_exit_status_not_stdout(self):
        with patch.object(cli, "run", AsyncMock(return_value="")) as run:
            await cli.check_login("openai")
            self.assertEqual(run.call_args.args, ("openai", ["login", "status"]))

    async def test_antigravity_checks_login_with_live_models(self):
        with patch.object(cli, "run", AsyncMock(return_value="model-one\tModel One")) as run:
            models = await cli.check_login("google")
            self.assertEqual([m["id"] for m in models], ["default", "model-one"])
            self.assertEqual(run.call_args.args, ("google", ["models"]))
        with patch.object(cli, "run", AsyncMock(return_value="Fetching available models...")):
            with self.assertRaises(HTTPException):
                await cli.check_login("google")

    async def test_prompt_uses_stdin_and_default_model_is_not_passed(self):
        with patch.object(cli, "connection_enabled", AsyncMock(return_value=True)), \
             patch.object(cli, "check_login", AsyncMock(return_value=None)), \
             patch.object(cli, "run", AsyncMock(return_value=agy_reply("ok"))) as run:
            await cli.cli_reply("google", "default", [{"role": "user", "content": '한글 & $(bad) "quote"'}], None)
            args = run.call_args.args
            self.assertNotIn("--model", args[1])
            self.assertNotIn("$(bad)", " ".join(args[1]))
            self.assertIn("$(bad)", args[2])
            self.assertEqual(json.loads(args[2])["event"], "user")
            self.assertEqual(args[1][:4], ["--input-format", "stream-json", "--output-format", "stream-json"])
            settings = json.loads(args[1][args[1].index("--settings") + 1])
            self.assertIn("command(*)", settings["permissions"]["deny"])
            self.assertNotIn("--dangerously-skip-permissions", args[1])

    async def test_antigravity_validates_and_passes_live_model(self):
        models = local_models("google") + parse_antigravity("model-one\tModel One")
        with patch.object(cli, "connection_enabled", AsyncMock(return_value=True)), \
             patch.object(cli, "check_login", AsyncMock(return_value=models)), \
             patch.object(cli, "run", AsyncMock(return_value=agy_reply("ok"))) as run:
            await cli.cli_reply("google", "model-one", [], None)
            self.assertEqual(run.call_args.args[1][-2:], ["--model", "model-one"])
            with self.assertRaises(HTTPException) as error:
                await cli.cli_reply("google", "unknown", [], None)
            self.assertEqual(error.exception.status_code, 400)


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(database, "DB_PATH", str(Path(self.temp.name, "test.db")))
        self.db_patch.start()
        self.resolve = patch.object(cli, "command_prefix", return_value=["fake"])
        self.login = patch.object(cli, "check_login", AsyncMock(return_value=None))
        self.resolve.start()
        self.login.start()
        self.client = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.login.stop()
        self.resolve.stop()
        self.db_patch.stop()
        self.temp.cleanup()

    def test_all_providers_connect_chat_and_disconnect_without_oauth(self):
        outputs = {"anthropic": '{"result":"ok"}', "google": agy_reply("ok"),
                   "openai": '{"type":"item.completed","item":{"type":"agent_message","text":"ok"}}\n{"type":"turn.completed"}'}
        for provider in cli.CLI_NAMES:
            self.assertEqual(self.client.post(f"/api/auth/cli/{provider}").status_code, 200)
            with patch.object(cli, "run", AsyncMock(return_value=outputs[provider])):
                response = self.client.post("/api/chat/", json={
                    "message": "hello", "provider": provider, "model": "default",
                })
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["message"]["content"], "ok")
            self.assertTrue(self.client.get("/api/auth/providers").json()[provider]["connected"])
            self.client.delete(f"/api/auth/{provider}")
            self.assertFalse(self.client.get("/api/auth/providers").json()[provider]["connected"])
        self.assertEqual(self.client.post("/api/auth/callback", json={}).status_code, 410)
        self.assertEqual(self.client.post("/api/auth/refresh/openai").status_code, 410)

    def test_logout_and_remote_origin(self):
        self.client.post("/api/auth/cli/openai")
        with patch.object(cli, "check_login", AsyncMock(side_effect=HTTPException(409, "Sign in again"))):
            self.assertFalse(self.client.get("/api/auth/providers").json()["openai"]["connected"])
        response = self.client.post("/api/auth/cli/openai", headers={"Origin": "https://example.com"})
        self.assertEqual(response.status_code, 403)

    def test_gemini_connection_requires_antigravity_reconnection(self):
        with closing(sqlite3.connect(database.DB_PATH)) as db:
            db.execute("INSERT INTO cli_connections VALUES (?, ?)", ("google", '{"cli":"gemini"}'))
            db.commit()
        status = self.client.get("/api/auth/providers").json()["google"]
        self.assertFalse(status["connected"])
        self.assertEqual(status["cli"], "agy")
        self.assertEqual(self.client.post("/api/auth/cli/google").status_code, 200)
        self.assertTrue(self.client.get("/api/auth/providers").json()["google"]["connected"])

    def test_websocket_uses_cli_and_saves_response(self):
        self.client.post("/api/auth/cli/google")
        conversation = self.client.post("/api/conversations", json={
            "title": "WebSocket", "provider": "google", "model": "default",
        }).json()
        with patch.object(cli, "run", AsyncMock(return_value=agy_reply("socket reply"))):
            with self.client.websocket_connect(f"ws://127.0.0.1/api/chat/ws/chat/{conversation['id']}") as socket:
                socket.send_json({"message": "hello", "provider": "google", "model": "default"})
                self.assertEqual(socket.receive_json(), {"type": "chunk", "content": "socket reply"})
                self.assertEqual(socket.receive_json()["type"], "done")


if __name__ == "__main__":
    unittest.main()
