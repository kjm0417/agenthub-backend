from pydantic import BaseModel, Field
from typing import Optional, Literal


class WorkflowRole(BaseModel):
    """AI 역할 정의"""
    name: str = Field(min_length=1, max_length=50)  # 예: "구현", "검증", "테스트"
    provider: str  # "anthropic", "openai", "google"
    model: str  # 예: "sonnet", "opus"
    system_prompt: str = Field(default="", max_length=2000)  # 역할별 시스템 프롬프트
    reasoning_effort: str = ""  # 추론 강도 (예: "high", "low")


class OAuthAccount(BaseModel):
    id: str
    provider: str
    user_info: dict | None = None
    connected: bool
    created_at: str
    updated_at: str


class OAuthCallbackRequest(BaseModel):
    provider: str
    code: str
    state: str
    code_verifier: str | None = None
    issued_client_id: str | None = None


class OAuthStartResponse(BaseModel):
    auth_url: str
    state: str
    code_verifier: str | None = None


class ChatRequest(BaseModel):
    conversation_id: Optional[str] = None
    message: str = Field(min_length=1, max_length=100000)
    provider: str
    model: str
    role_system_prompt: Optional[str] = None
    reasoning_effort: str | None = None


class MessageResponse(BaseModel):
    id: str
    role: str
    content: str
    model: str
    token_usage: Optional[int] = None
    created_at: str


class ChatResponse(BaseModel):
    conversation_id: str
    message: MessageResponse


class ConversationResponse(BaseModel):
    id: str
    title: str
    provider: str
    model: str
    created_at: str
    updated_at: str
    project: str = ''
    status: Literal['active', 'paused', 'done'] = 'active'
    run_state: Literal['idle', 'running', 'error'] = 'idle'
    last_error: str | None = None
    message_count: int = 0
    file_count: int = 0
    binary_file_count: int = 0
    token_usage: int = 0
    last_message: str = ''
    roles: list[WorkflowRole] = Field(default_factory=list)


class SessionFile(BaseModel):
    id: str
    name: str
    size: int
    created_at: str


class BinaryFile(BaseModel):
    id: str
    name: str
    mime_type: str
    size: int
    created_at: str


class ConversationDetail(ConversationResponse):
    reasoning_effort: str | None = None
    messages: list[MessageResponse] = Field(default_factory=list)
    files: list[SessionFile] = Field(default_factory=list)
    binary_files: list[BinaryFile] = Field(default_factory=list)
