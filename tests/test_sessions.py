import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

import database
from main import app
from routers import chat
from routers.files import IGNORED_DIRS, MAX_FILE_BYTES, MAX_FILES, MAX_SESSION_BYTES, safe_relative_path
from services import cli_service


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(database, 'DB_PATH', str(Path(self.temp.name, 'test.db')))
        self.db_patch.start()
        self.client = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 50000))
        self.client.__enter__()

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.db_patch.stop()
        self.temp.cleanup()

    def create(self, title='Session A'):
        response = self.client.post('/api/conversations/', json={'title': title, 'provider': 'google', 'model': 'default', 'project': 'AgentHub'})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['id']

    def upload(self, session_id, name='sample.py', data=b'print("hello")'):
        return self.client.post('/api/conversations/' + session_id + '/files', params={'name': name},
                                content=data, headers={'Content-Type': 'application/octet-stream'})

    def send(self, session_id, message='Review attached files'):
        return self.client.post('/api/chat/', json={
            'conversation_id': session_id, 'message': message, 'provider': 'google', 'model': 'default',
        })

    def test_session_metadata_counts_and_attachment_content_reach_ai(self):
        session_id = self.create()
        file = self.upload(session_id, 'hello.py', 'print("한글")'.encode()).json()
        with patch.object(chat, 'chat_completion', AsyncMock(return_value={'content': 'Reviewed', 'token_usage': 7})) as completion:
            response = self.send(session_id)
        self.assertEqual(response.status_code, 200, response.text)
        history = completion.call_args.args[2]
        self.assertIn('hello.py', history[0]['content'])
        self.assertIn('한글', history[0]['content'])
        self.assertEqual(history[-1]['content'], 'Review attached files')
        detail = self.client.get('/api/conversations/' + session_id).json()
        self.assertEqual(detail['message_count'], 2)
        self.assertEqual(detail['file_count'], 1)
        self.assertEqual(detail['token_usage'], 7)
        self.assertEqual(detail['last_message'], 'Reviewed')
        self.assertEqual(detail['run_state'], 'idle')
        updated = self.client.patch('/api/conversations/' + session_id, json={'title': 'Review complete', 'project': 'Backend', 'status': 'done'}).json()
        self.assertEqual(updated['status'], 'done')
        self.assertEqual(updated['project'], 'Backend')
        self.assertEqual(updated['title'], 'Review complete')
        self.assertEqual(self.client.get('/api/conversations/' + session_id + '/files/' + file['id']).text, 'print("한글")')

    def test_file_validation_scope_and_cleanup(self):
        a, b = self.create(), self.create('Session B')
        self.assertEqual(self.upload(a, '../bad.py').status_code, 400)
        self.assertEqual(self.upload(a, 'bad.exe').status_code, 415)
        self.assertEqual(self.upload(a, 'bad.txt', b'\x00\xff').status_code, 415)
        self.assertEqual(self.upload(a, 'large.txt', b'x' * (MAX_FILE_BYTES + 1)).status_code, 413)
        self.assertEqual(self.upload('missing').status_code, 404)
        file = self.upload(a).json()
        self.assertEqual(self.client.get('/api/conversations/' + b + '/files/' + file['id']).status_code, 404)
        self.assertEqual(self.client.delete('/api/conversations/' + b + '/files/' + file['id']).status_code, 404)
        denied = self.client.post('/api/conversations/' + a + '/files?name=demo.py', content=b'x', headers={'Origin': 'https://example.com'})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(self.client.delete('/api/conversations/' + a).status_code, 200)
        with closing(sqlite3.connect(database.DB_PATH)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM session_files WHERE conversation_id=?', (a,)).fetchone()[0], 0)

    def test_file_count_and_session_size_limits(self):
        a = self.create()
        for i in range(MAX_FILES):
            self.assertEqual(self.upload(a, str(i) + '.txt', b'x').status_code, 200)
        self.assertEqual(self.upload(a, 'overflow.txt').status_code, 413)
        b = self.create('Large files')
        for i in range((MAX_SESSION_BYTES + MAX_FILE_BYTES - 1) // MAX_FILE_BYTES):
            self.assertEqual(self.upload(b, str(i) + '.txt', b'x' * MAX_FILE_BYTES).status_code, 200)
        self.assertEqual(self.upload(b, 'overflow.txt', b'x').status_code, 413)

    def test_full_project_tree_preserves_paths_and_skips_generated_directories(self):
        session = self.create('Project folder')
        file = self.client.post('/api/conversations/' + session + '/files', params={
            'name': 'app.tsx', 'relative_path': 'src/components/app.tsx',
        }, content=b'export default 1', headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(file.status_code, 200, file.text)
        self.assertEqual(file.json()['name'], 'src/components/app.tsx')
        self.assertEqual(safe_relative_path('src/components/app.tsx'), 'src/components/app.tsx')
        self.assertEqual(safe_relative_path('.gitignore'), '.gitignore')
        for path in ('../secret.txt', 'src/../../secret.txt', 'C:/secret.txt', 'src/.env.local', 'node_modules/pkg/index.ts', '.git/config'):
            with self.subTest(path=path):
                with self.assertRaises(HTTPException):
                    safe_relative_path(path)
        self.assertTrue({'node_modules', '.git'}.issubset(IGNORED_DIRS))

    def test_error_state_missing_session_and_retry(self):
        self.assertEqual(self.send('missing').status_code, 404)
        a = self.create()
        with patch.object(chat, 'chat_completion', AsyncMock(side_effect=HTTPException(502, 'CLI unavailable'))):
            self.assertEqual(self.send(a).status_code, 502)
        detail = self.client.get('/api/conversations/' + a).json()
        self.assertEqual(detail['run_state'], 'error')
        self.assertEqual(detail['last_error'], 'CLI unavailable')
        self.assertEqual(len(detail['messages']), 1)
        with patch.object(chat, 'chat_completion', AsyncMock(return_value={'content': 'Recovered'})):
            self.assertEqual(self.send(a, 'Try again').status_code, 200)
        detail = self.client.get('/api/conversations/' + a).json()
        self.assertEqual(detail['run_state'], 'idle')
        self.assertIsNone(detail['last_error'])

    def test_running_session_is_locked_but_other_sessions_can_run(self):
        a, b = self.create(), self.create('Session B')
        started, release = threading.Event(), threading.Event()
        async def completion(provider, model, messages, *args):
            if messages[-1]['content'] == 'slow':
                started.set()
                await asyncio.to_thread(release.wait, 8)
            return {'content': 'done'}
        with patch.object(chat, 'chat_completion', completion), ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.send, a, 'slow')
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(self.client.get('/api/conversations/' + a).json()['run_state'], 'running')
                self.assertEqual(self.send(a).status_code, 409)
                self.assertEqual(self.upload(a).status_code, 409)
                self.assertEqual(self.client.delete('/api/conversations/' + a).status_code, 409)
                self.assertEqual(self.client.patch('/api/conversations/' + a, json={'status': 'done'}).status_code, 409)
                self.assertEqual(self.send(b, 'independent').status_code, 200)
            finally:
                release.set()
            self.assertEqual(pending.result(timeout=5).status_code, 200)

    def test_existing_sessions_survive_idempotent_migration(self):
        a = self.create('Keep existing')
        asyncio.run(database.init_db())
        detail = self.client.get('/api/conversations/' + a).json()
        self.assertEqual(detail['title'], 'Keep existing')
        self.assertEqual(detail['status'], 'active')


if __name__ == '__main__':
    unittest.main()
