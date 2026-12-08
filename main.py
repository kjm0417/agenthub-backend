from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager

from database import init_db
from routers import auth, chat, conversations, files, autocad


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield


app = FastAPI(title="AgentHub API", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000", "https://frontend-rho-gray-56.vercel.app"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(conversations.router)
app.include_router(files.router)
app.include_router(autocad.router)

# AI 서비스 목록
AI_SERVICES = [
    {"id": "claude", "name": "Claude", "url": "https://claude.ai", "icon": "🤖", "provider": "Anthropic"},
    {"id": "chatgpt", "name": "ChatGPT", "url": "https://chat.openai.com", "icon": "💬", "provider": "OpenAI"},
    {"id": "antigravity", "name": "Antigravity", "url": "https://antigravity.google.com", "icon": "✨", "provider": "Google"},
]


@app.get("/")
def root():
    return {"message": "AgentHub API is running"}


@app.get("/api/services")
def get_services():
    return AI_SERVICES
