"""AutoCAD integration endpoints for AgentHub."""

import os
import tempfile
from pathlib import Path
from uuid import uuid4
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from database import get_db
from services.cli_service import require_local_cli
from services.autocad_service import (
    get_autocad_info,
    open_dwg,
    extract_entities,
    insert_raster_image,
    export_image,
    create_overlay,
    render_dxf_to_image,
    overlay_on_satellite,
    EXPORT_DIR,
)

router = APIRouter(prefix="/api/autocad", tags=["AutoCAD"])

TEMP_UPLOAD = Path(tempfile.gettempdir()) / "agenthub_autocad_input"
TEMP_UPLOAD.mkdir(parents=True, exist_ok=True)


@router.get("/status")
async def autocad_status(request: Request):
    """Check whether AutoCAD is reachable."""
    require_local_cli(request)
    return get_autocad_info()


@router.post("/open")
async def autocad_open(request: Request, file_id: str, conv_id: str):
    """Open a binary file (DWG) from a session in AutoCAD."""
    require_local_cli(request)
    async with get_db() as db:
        row = await (await db.execute(
            "SELECT name, data FROM session_binary_files WHERE id=? AND conversation_id=?",
            (file_id, conv_id))).fetchone()
    if not row:
        raise HTTPException(404, "Binary file not found in session")

    # Write to temp file for AutoCAD
    tmp_path = TEMP_UPLOAD / row["name"]
    tmp_path.write_bytes(row["data"])
    result = open_dwg(str(tmp_path))
    if "error" in result:
        raise HTTPException(400, result["error"])
    return result


@router.post("/extract")
async def autocad_extract(request: Request, file_id: str | None = None, conv_id: str | None = None):
    """Extract entities from a session file or the active AutoCAD document."""
    require_local_cli(request)
    file_path = None
    if file_id and conv_id:
        async with get_db() as db:
            row = await (await db.execute(
                "SELECT name, data FROM session_binary_files WHERE id=? AND conversation_id=?",
                (file_id, conv_id))).fetchone()
        if not row:
            raise HTTPException(404, "Binary file not found")
        tmp_path = TEMP_UPLOAD / row["name"]
        tmp_path.write_bytes(row["data"])
        file_path = str(tmp_path)

    result = extract_entities(file_path)
    if "error" in result:
        raise HTTPException(400, result["error"])
    return result


class OverlayRequest(BaseModel):
    conv_id: str
    dwg_file_id: str
    satellite_file_id: str
    use_autocad: bool = False
    output_name: str = "overlay_result.png"


@router.post("/overlay")
async def autocad_overlay(request: Request, data: OverlayRequest):
    """Create an overlay of DXF/DWG data on a satellite image.

    If use_autocad=True, uses AutoCAD COM. Otherwise uses ezdxf+Pillow.
    """
    require_local_cli(request)

    async with get_db() as db:
        dwg_row = await (await db.execute(
            "SELECT name, data FROM session_binary_files WHERE id=? AND conversation_id=?",
            (data.dwg_file_id, data.conv_id))).fetchone()
        sat_row = await (await db.execute(
            "SELECT name, data FROM session_binary_files WHERE id=? AND conversation_id=?",
            (data.satellite_file_id, data.conv_id))).fetchone()

    if not dwg_row:
        raise HTTPException(404, "DWG/DXF file not found in session")
    if not sat_row:
        raise HTTPException(404, "Satellite image not found in session")

    # Write to temp files
    dwg_path = TEMP_UPLOAD / dwg_row["name"]
    dwg_path.write_bytes(dwg_row["data"])
    sat_path = TEMP_UPLOAD / sat_row["name"]
    sat_path.write_bytes(sat_row["data"])

    if data.use_autocad:
        result = create_overlay(str(dwg_path), str(sat_path), data.output_name)
    else:
        result = overlay_on_satellite(str(dwg_path), str(sat_path), data.output_name)

    if "error" in result:
        raise HTTPException(400, result["error"])

    # Save output back to session as binary file
    output_path = result.get("output_path") or result.get("path")
    if output_path and os.path.isfile(output_path):
        with open(output_path, "rb") as f:
            img_data = f.read()
        file_id = str(uuid4())
        now = datetime.now(timezone.utc).isoformat()
        async with get_db() as db:
            await db.execute(
                "INSERT INTO session_binary_files VALUES (?,?,?,?,?,?,?)",
                (file_id, data.conv_id, data.output_name, img_data, "image/png", len(img_data), now))
            await db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, data.conv_id))
            await db.commit()
        result["saved_file_id"] = file_id

    return result


@router.post("/render-dxf")
async def render_dxf(request: Request, file_id: str, conv_id: str, output_name: str = "render.png"):
    """Render a DXF file to PNG using ezdxf (no AutoCAD required)."""
    require_local_cli(request)

    async with get_db() as db:
        row = await (await db.execute(
            "SELECT name, data FROM session_binary_files WHERE id=? AND conversation_id=?",
            (file_id, conv_id))).fetchone()
    if not row:
        raise HTTPException(404, "File not found")

    tmp_path = TEMP_UPLOAD / row["name"]
    tmp_path.write_bytes(row["data"])

    result = render_dxf_to_image(str(tmp_path), output_name)
    if "error" in result:
        raise HTTPException(400, result["error"])

    # Save to session
    out_path = result.get("path")
    if out_path and os.path.isfile(out_path):
        with open(out_path, "rb") as f:
            img_data = f.read()
        new_id = str(uuid4())
        now = datetime.now(timezone.utc).isoformat()
        async with get_db() as db:
            await db.execute(
                "INSERT INTO session_binary_files VALUES (?,?,?,?,?,?,?)",
                (new_id, conv_id, output_name, img_data, "image/png", len(img_data), now))
            await db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id))
            await db.commit()
        result["saved_file_id"] = new_id

    return result


@router.post("/export")
async def autocad_export(request: Request, conv_id: str, output_name: str = "export.png"):
    """Export the current AutoCAD view as an image and save to session."""
    require_local_cli(request)

    result = export_image(output_name)
    if "error" in result:
        raise HTTPException(400, result["error"])

    out_path = result.get("path")
    if out_path and os.path.isfile(out_path):
        with open(out_path, "rb") as f:
            img_data = f.read()
        new_id = str(uuid4())
        now = datetime.now(timezone.utc).isoformat()
        async with get_db() as db:
            await db.execute(
                "INSERT INTO session_binary_files VALUES (?,?,?,?,?,?,?)",
                (new_id, conv_id, output_name, img_data, "image/png", len(img_data), now))
            await db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id))
            await db.commit()
        result["saved_file_id"] = new_id

    return result


@router.get("/output/{filename}")
async def get_output_file(filename: str, request: Request):
    """Serve a generated output file directly."""
    require_local_cli(request)
    file_path = EXPORT_DIR / filename
    if not file_path.is_file():
        raise HTTPException(404, "Output file not found")
    return FileResponse(str(file_path))
