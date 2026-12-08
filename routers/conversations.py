from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from uuid import uuid4
from datetime import datetime, timezone
from typing import Literal
import json

from database import get_db
from models.schemas import ConversationResponse, ConversationDetail, MessageResponse, SessionFile, WorkflowRole
from services.cli_service import CLI_NAMES

router = APIRouter(prefix="/api/conversations", tags=["Sessions"])

SUMMARY = """SELECT c.*,
    (SELECT COUNT(*) FROM messages WHERE conversation_id=c.id) AS message_count,
    (SELECT COUNT(*) FROM session_files WHERE conversation_id=c.id) AS file_count,
    (SELECT COUNT(*) FROM session_binary_files WHERE conversation_id=c.id) AS binary_file_count,
    (SELECT COALESCE(SUM(token_usage),0) FROM messages WHERE conversation_id=c.id) AS token_usage,
    COALESCE((SELECT substr(content,1,220) FROM messages WHERE conversation_id=c.id
        ORDER BY created_at DESC, rowid DESC LIMIT 1),'') AS last_message
    FROM conversations c"""


class ConversationCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    provider: str
    model: str
    project: str = Field(default='', max_length=100)
    roles: list[WorkflowRole] = Field(default_factory=list)


class ConversationUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    project: str | None = Field(default=None, max_length=100)
    status: Literal['active', 'paused', 'done'] | None = None
    roles: list[WorkflowRole] | None = None


@router.get("/", response_model=list[ConversationResponse])
async def list_conversations():
    async with get_db() as db:
        rows = await (await db.execute(SUMMARY + " ORDER BY c.updated_at DESC")).fetchall()
    results = []
    for row in rows:
        row_dict = dict(row)
        # roles JSON 파싱
        roles_data = []
        if row_dict.get("roles"):
            try:
                roles_list = json.loads(row_dict["roles"])
                roles_data = [WorkflowRole(**r) for r in roles_list]
            except (json.JSONDecodeError, TypeError):
                pass
        row_dict["roles"] = roles_data
        results.append(ConversationResponse(**row_dict))
    return results


@router.get("/{conv_id}", response_model=ConversationDetail)
async def get_conversation(conv_id: str):
    async with get_db() as db:
        conv = await (await db.execute(SUMMARY + " WHERE c.id=?", (conv_id,))).fetchone()
        if not conv:
            raise HTTPException(404, "Session not found")
        msgs = await (await db.execute(
            "SELECT * FROM messages WHERE conversation_id=? ORDER BY created_at, rowid", (conv_id,)
        )).fetchall()
        files = await (await db.execute(
            "SELECT id,name,size,created_at FROM session_files WHERE conversation_id=? ORDER BY created_at", (conv_id,)
        )).fetchall()
        binary_files = await (await db.execute(
            "SELECT id,name,mime_type,size,created_at FROM session_binary_files WHERE conversation_id=? ORDER BY created_at", (conv_id,)
        )).fetchall()
    conv_dict = dict(conv)
    # roles JSON 파싱
    roles_data = []
    if conv_dict.get("roles"):
        try:
            roles_list = json.loads(conv_dict["roles"])
            roles_data = [WorkflowRole(**r) for r in roles_list]
        except (json.JSONDecodeError, TypeError):
            pass
    conv_dict["roles"] = roles_data
    return ConversationDetail(**conv_dict, messages=[MessageResponse(**dict(m)) for m in msgs],
                              files=[SessionFile(**dict(f)) for f in files],
                              binary_files=[dict(bf) for bf in binary_files])


@router.post("/", response_model=ConversationResponse)
async def create_conversation(data: ConversationCreate):
    if data.provider not in CLI_NAMES:
        raise HTTPException(400, "Unknown CLI provider")
    conv_id = str(uuid4())
    now = datetime.now(timezone.utc).isoformat()
    roles_json = json.dumps([r.model_dump() for r in data.roles])
    async with get_db() as db:
        await db.execute(
            "INSERT INTO conversations (id,title,provider,model,created_at,updated_at,project,roles) VALUES (?,?,?,?,?,?,?,?)",
            (conv_id, data.title.strip() or 'Untitled session', data.provider, data.model, now, now, data.project.strip(), roles_json),
        )
        await db.commit()
    return await get_conversation(conv_id)


@router.delete("/{conv_id}")
async def delete_conversation(conv_id: str):
    async with get_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        row = await (await db.execute("SELECT run_state FROM conversations WHERE id=?", (conv_id,))).fetchone()
        if not row:
            raise HTTPException(404, "Session not found")
        if row['run_state'] == 'running':
            raise HTTPException(409, "Wait for the running task before deleting this session.")
        await db.execute("DELETE FROM session_files WHERE conversation_id=?", (conv_id,))
        await db.execute("DELETE FROM session_binary_files WHERE conversation_id=?", (conv_id,))
        await db.execute("DELETE FROM messages WHERE conversation_id=?", (conv_id,))
        await db.execute("DELETE FROM conversations WHERE id=?", (conv_id,))
        await db.commit()
    return {"detail": "deleted"}


@router.patch("/{conv_id}", response_model=ConversationResponse)
async def update_conversation(conv_id: str, data: ConversationUpdate):
    changes = {k: v.strip() if isinstance(v, str) else v
               for k, v in data.model_dump(exclude_none=True).items()}
    if 'title' in changes and not changes['title']:
        raise HTTPException(422, "Session title cannot be empty")
    # roles를 JSON으로 변환
    if 'roles' in changes:
        changes['roles'] = json.dumps([r if isinstance(r, dict) else r.model_dump() for r in changes['roles']])
    async with get_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        row = await (await db.execute("SELECT run_state FROM conversations WHERE id=?", (conv_id,))).fetchone()
        if not row:
            raise HTTPException(404, "Session not found")
        if row['run_state'] == 'running' and 'status' in changes:
            raise HTTPException(409, "Wait for the running task before changing its status.")
        if changes:
            changes['updated_at'] = datetime.now(timezone.utc).isoformat()
            await db.execute("UPDATE conversations SET " + ','.join(f'{key}=?' for key in changes) + " WHERE id=?",
                             (*changes.values(), conv_id))
            await db.commit()
    return await get_conversation(conv_id)
