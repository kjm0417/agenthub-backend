"""Session-scoped file attachments (text + binary); never execute uploaded content."""
from datetime import datetime, timezone
from pathlib import PurePosixPath
from uuid import uuid4
from urllib.parse import quote
import mimetypes

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from database import get_db
from models.schemas import SessionFile
from services.cli_service import require_local_cli

router = APIRouter(prefix='/api/conversations', tags=['Files'])
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_BINARY_FILE_BYTES = 50 * 1024 * 1024  # 50MB for images/DWG
MAX_SESSION_BYTES = 40 * 1024 * 1024
MAX_SESSION_BINARY_BYTES = 500 * 1024 * 1024  # 500MB for binary files
MAX_FILES = 1000
TEXT_EXTENSIONS = set('txt md mdx rst json jsonl csv tsv log yaml yml toml ini cfg xml html css scss less js jsx ts tsx mjs cjs py ipynb go rs java kt kts c h cpp hpp cs fs swift rb php sql sh bash ps1 dart vue svelte graphql gql proto diff patch properties gitignore dockerfile makefile'.split())
BINARY_EXTENSIONS = {'png', 'jpg', 'jpeg', 'bmp', 'tif', 'tiff', 'gif', 'webp', 'dwg', 'dxf', 'dgn', 'shp', 'pdf',
                     'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'zip', 'rar', '7z', 'tar', 'gz',
                     'mp4', 'mp3', 'wav', 'avi', 'mov', 'mkv', 'svg', 'ico', 'psd', 'ai', 'eps',
                     'exe', 'dll', 'so', 'dylib', 'bin', 'dat', 'db', 'sqlite'}
MIME_MAP = {
    'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
    'bmp': 'image/bmp', 'tif': 'image/tiff', 'tiff': 'image/tiff',
    'gif': 'image/gif', 'webp': 'image/webp', 'svg': 'image/svg+xml', 'ico': 'image/x-icon',
    'dwg': 'application/acad', 'dxf': 'application/dxf',
    'dgn': 'application/dgn', 'shp': 'application/x-shapefile', 'pdf': 'application/pdf',
    'doc': 'application/msword', 'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'xls': 'application/vnd.ms-excel', 'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'ppt': 'application/vnd.ms-powerpoint', 'pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    'zip': 'application/zip', 'rar': 'application/x-rar-compressed', '7z': 'application/x-7z-compressed',
    'mp4': 'video/mp4', 'mp3': 'audio/mpeg', 'wav': 'audio/wav',
}
IGNORED_DIRS = {'.git', '.hg', '.svn', 'node_modules', 'venv', '.venv', '__pycache__', '.next', 'dist', 'build', 'coverage', '.turbo', '.idea', '.vscode', '.gradle', 'target', 'vendor', 'backups'}


def safe_relative_path(value: str) -> str:
    path = value.replace(chr(92), '/')
    parts = path.split('/')
    if (len(path) > 360 or len(parts) > 16 or any(not part or part in ('.', '..') for part in parts)
            or any(':' in part for part in parts)
            or any(ord(char) < 32 for char in path)
            or any(part.startswith('.') and part.lower() not in ('.gitignore', '.editorconfig', '.dockerignore') for part in parts)):
        raise HTTPException(400, 'The attached path must stay inside the selected project folder.')
    if any(part.lower() in IGNORED_DIRS for part in parts[:-1]):
        raise HTTPException(415, 'Generated, dependency, backup, and version-control folders are skipped.')
    name = parts[-1]
    extension = PurePosixPath(name).suffix.lower().lstrip('.')
    if extension not in TEXT_EXTENSIONS and name.lower() not in ('.gitignore', '.editorconfig', '.dockerignore'):
        raise HTTPException(415, f'{name}: binary, archive, and non-source files are not supported.')
    return '/'.join(parts)


async def editable_session(db, conv_id):
    row = await (await db.execute('SELECT run_state FROM conversations WHERE id=?', (conv_id,))).fetchone()
    if not row:
        raise HTTPException(404, 'Session not found')
    if row['run_state'] == 'running':
        raise HTTPException(409, 'Wait for the running task before changing its files.')


@router.post('/{conv_id}/files', response_model=SessionFile)
async def upload_file(conv_id: str, request: Request, name: str, relative_path: str | None = None):
    require_local_cli(request)
    if not name or len(name) > 180 or any(ord(c) < 32 for c in name) or '/' in name or chr(92) in name or name in ('.', '..'):
        raise HTTPException(400, 'Use a filename without a directory path.')
    if relative_path is None:
        relative_path = safe_relative_path(name)
    else:
        relative_path = safe_relative_path(relative_path)
        if relative_path.split('/')[-1] != name:
            raise HTTPException(400, 'The file name does not match its project path.')
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_FILE_BYTES:
            raise HTTPException(413, 'Each file must be 2 MB or smaller.')
    try:
        content = body.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise HTTPException(415, 'The file must use UTF-8 text encoding.')
    if any(ord(c) < 32 and c not in '\n\r\t' for c in content):
        raise HTTPException(415, 'Binary files are not supported.')
    stored_name = relative_path
    file = SessionFile(id=str(uuid4()), name=stored_name, size=len(body), created_at=datetime.now(timezone.utc).isoformat())
    async with get_db() as db:
        await db.execute('BEGIN IMMEDIATE')
        await editable_session(db, conv_id)
        totals = await (await db.execute('SELECT COUNT(*) AS n,COALESCE(SUM(size),0) AS size FROM session_files WHERE conversation_id=?', (conv_id,))).fetchone()
        if totals['n'] >= MAX_FILES or totals['size'] + len(body) > MAX_SESSION_BYTES:
            raise HTTPException(413, 'A session supports up to 1,000 files and 40 MB in total.')
        await db.execute('INSERT INTO session_files VALUES (?,?,?,?,?,?)',
                         (file.id, conv_id, stored_name, content, file.size, file.created_at))
        await db.execute('UPDATE conversations SET updated_at=? WHERE id=?', (file.created_at, conv_id))
        await db.commit()
    return file


@router.get('/{conv_id}/files/{file_id}')
async def download_file(conv_id: str, file_id: str, request: Request):
    require_local_cli(request)
    async with get_db() as db:
        row = await (await db.execute('SELECT name,content FROM session_files WHERE id=? AND conversation_id=?', (file_id, conv_id))).fetchone()
    if not row:
        raise HTTPException(404, 'File not found')
    return Response(row['content'], media_type='text/plain; charset=utf-8', headers={
        'Content-Disposition': "attachment; filename*=UTF-8''" + quote(row['name'], safe=''),
        'X-Content-Type-Options': 'nosniff',
    })


@router.delete('/{conv_id}/files/{file_id}')
async def delete_file(conv_id: str, file_id: str, request: Request):
    require_local_cli(request)
    async with get_db() as db:
        await db.execute('BEGIN IMMEDIATE')
        await editable_session(db, conv_id)
        cursor = await db.execute('DELETE FROM session_files WHERE id=? AND conversation_id=?', (file_id, conv_id))
        if not cursor.rowcount:
            raise HTTPException(404, 'File not found')
        await db.commit()
    return {'detail': 'deleted'}


# --- Binary file endpoints (images, DWG, DXF, etc.) ---

def validate_binary_name(name: str) -> str:
    if not name or len(name) > 360 or any(ord(c) < 32 for c in name):
        raise HTTPException(400, 'Invalid file name.')
    clean = name.replace(chr(92), '/').split('/')[-1]
    if not clean or clean in ('.', '..'):
        raise HTTPException(400, 'Invalid file name.')
    return clean


@router.post('/{conv_id}/binary-files', response_model=SessionFile)
async def upload_binary_file(conv_id: str, request: Request, name: str):
    """Upload a binary file (image, DWG, DXF, etc.) to a session."""
    require_local_cli(request)
    clean_name = validate_binary_name(name)
    ext = PurePosixPath(clean_name).suffix.lower().lstrip('.')
    mime_type = MIME_MAP.get(ext) or mimetypes.guess_type(clean_name)[0] or 'application/octet-stream'

    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BINARY_FILE_BYTES:
            raise HTTPException(413, f'Binary files must be {MAX_BINARY_FILE_BYTES // (1024*1024)} MB or smaller.')

    file = SessionFile(id=str(uuid4()), name=clean_name, size=len(body), created_at=datetime.now(timezone.utc).isoformat())
    async with get_db() as db:
        await db.execute('BEGIN IMMEDIATE')
        await editable_session(db, conv_id)
        totals = await (await db.execute(
            'SELECT COUNT(*) AS n, COALESCE(SUM(size),0) AS size FROM session_binary_files WHERE conversation_id=?',
            (conv_id,))).fetchone()
        if totals['n'] >= MAX_FILES or totals['size'] + len(body) > MAX_SESSION_BINARY_BYTES:
            raise HTTPException(413, 'Binary file storage limit reached for this session.')
        await db.execute('INSERT INTO session_binary_files VALUES (?,?,?,?,?,?,?)',
                         (file.id, conv_id, clean_name, bytes(body), mime_type, file.size, file.created_at))
        await db.execute('UPDATE conversations SET updated_at=? WHERE id=?', (file.created_at, conv_id))
        await db.commit()
    return file


@router.get('/{conv_id}/binary-files/{file_id}')
async def download_binary_file(conv_id: str, file_id: str, request: Request):
    """Download a binary file from a session."""
    require_local_cli(request)
    async with get_db() as db:
        row = await (await db.execute(
            'SELECT name, data, mime_type FROM session_binary_files WHERE id=? AND conversation_id=?',
            (file_id, conv_id))).fetchone()
    if not row:
        raise HTTPException(404, 'Binary file not found')
    return Response(row['data'], media_type=row['mime_type'], headers={
        'Content-Disposition': "attachment; filename*=UTF-8''" + quote(row['name'], safe=''),
        'X-Content-Type-Options': 'nosniff',
    })


@router.get('/{conv_id}/binary-files')
async def list_binary_files(conv_id: str, request: Request):
    """List all binary files in a session."""
    require_local_cli(request)
    async with get_db() as db:
        rows = await (await db.execute(
            'SELECT id, name, mime_type, size, created_at FROM session_binary_files WHERE conversation_id=? ORDER BY created_at',
            (conv_id,))).fetchall()
    return [{'id': r['id'], 'name': r['name'], 'mime_type': r['mime_type'], 'size': r['size'], 'created_at': r['created_at']} for r in rows]


@router.delete('/{conv_id}/binary-files/{file_id}')
async def delete_binary_file(conv_id: str, file_id: str, request: Request):
    """Delete a binary file from a session."""
    require_local_cli(request)
    async with get_db() as db:
        await db.execute('BEGIN IMMEDIATE')
        await editable_session(db, conv_id)
        cursor = await db.execute('DELETE FROM session_binary_files WHERE id=? AND conversation_id=?', (file_id, conv_id))
        if not cursor.rowcount:
            raise HTTPException(404, 'Binary file not found')
        await db.commit()
    return {'detail': 'deleted'}
