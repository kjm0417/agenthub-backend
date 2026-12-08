import aiosqlite
import os
from contextlib import asynccontextmanager

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agenthub.db")


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute("CREATE TABLE IF NOT EXISTS cli_connections (provider TEXT PRIMARY KEY, models TEXT NOT NULL)")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS oauth_attempts (
                state TEXT PRIMARY KEY, provider TEXT NOT NULL, browser_token TEXT NOT NULL,
                verifier TEXT, client_id TEXT NOT NULL, nonce TEXT, expires_at INTEGER NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS oauth_accounts (
                id TEXT PRIMARY KEY,
                provider TEXT NOT NULL UNIQUE,
                access_token TEXT NOT NULL,
                refresh_token TEXT,
                token_type TEXT DEFAULT 'Bearer',
                expires_at TEXT,
                user_info TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                model TEXT,
                token_usage INTEGER,
                created_at TEXT NOT NULL,
                FOREIGN KEY (conversation_id) REFERENCES conversations(id)
            )
        """)
        columns = await (await db.execute("PRAGMA table_info(conversations)")).fetchall()
        if "reasoning_effort" not in {col[1] for col in columns}:
            await db.execute("ALTER TABLE conversations ADD COLUMN reasoning_effort TEXT")
        existing = {col[1] for col in columns}
        for name, definition in {
            "project": "TEXT NOT NULL DEFAULT ''", "status": "TEXT NOT NULL DEFAULT 'active'",
            "run_state": "TEXT NOT NULL DEFAULT 'idle'", "last_error": "TEXT",
            "roles": "TEXT DEFAULT '[]'",
        }.items():
            if name not in existing:
                await db.execute(f"ALTER TABLE conversations ADD COLUMN {name} {definition}")
        await db.execute("""CREATE TABLE IF NOT EXISTS session_files (
            id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, name TEXT NOT NULL,
            content TEXT NOT NULL, size INTEGER NOT NULL, created_at TEXT NOT NULL,
            FOREIGN KEY (conversation_id) REFERENCES conversations(id)
        )""")
        # Binary file storage for images, DWG, etc.
        await db.execute("""CREATE TABLE IF NOT EXISTS session_binary_files (
            id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, name TEXT NOT NULL,
            data BLOB NOT NULL, mime_type TEXT NOT NULL, size INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (conversation_id) REFERENCES conversations(id)
        )""")
        await db.execute("CREATE INDEX IF NOT EXISTS session_binary_files_conversation ON session_binary_files(conversation_id)")
        await db.execute("CREATE INDEX IF NOT EXISTS session_files_conversation ON session_files(conversation_id)")
        await db.execute("CREATE INDEX IF NOT EXISTS messages_conversation ON messages(conversation_id, created_at)")
        await db.execute("UPDATE conversations SET run_state='error', last_error='Server restarted before the task finished. Send a message to retry.' WHERE run_state='running'")
        await db.commit()


@asynccontextmanager
async def get_db():
    db = await aiosqlite.connect(DB_PATH)
    db.row_factory = aiosqlite.Row
    try:
        yield db
    finally:
        await db.close()
