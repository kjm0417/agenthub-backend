"""AutoCAD COM automation service for AgentHub.

Provides functions to:
- Connect to a running AutoCAD instance or launch one
- Open DWG/DXF files
- Extract entity data (lines, polylines, coordinates)
- Insert raster images (satellite maps) as background
- Overlay alignment/linear data on satellite imagery
- Export the result as an image (PNG/JPG)
"""

import os
import time
import tempfile
import json
from pathlib import Path
from typing import Any

# ezdxf for reading DXF files without AutoCAD
import ezdxf

AUTOCAD_PROGID = "AutoCAD.Application"
EXPORT_DIR = Path(tempfile.gettempdir()) / "agenthub_autocad_output"
EXPORT_DIR.mkdir(parents=True, exist_ok=True)


def _get_autocad():
    """Connect to running AutoCAD or launch a new instance."""
    import win32com.client
    try:
        acad = win32com.client.GetActiveObject(AUTOCAD_PROGID)
    except Exception:
        acad = win32com.client.Dispatch(AUTOCAD_PROGID)
        acad.Visible = True
        time.sleep(3)
    return acad


def get_autocad_info() -> dict:
    """Return AutoCAD version and status."""
    try:
        acad = _get_autocad()
        version = acad.Version
        full_name = acad.FullName
        active_doc = None
        try:
            doc = acad.ActiveDocument
            if doc:
                active_doc = doc.Name
        except Exception:
            pass
        return {
            "connected": True,
            "version": version,
            "full_name": full_name,
            "active_document": active_doc,
        }
    except Exception as e:
        return {"connected": False, "error": str(e)}


def open_dwg(file_path: str) -> dict:
    """Open a DWG file in AutoCAD and return document info."""
    acad = _get_autocad()
    abs_path = os.path.abspath(file_path)
    if not os.path.isfile(abs_path):
        return {"error": f"File not found: {abs_path}"}
    doc = acad.Documents.Open(abs_path)
    return {
        "name": doc.Name,
        "path": doc.FullName,
        "layer_count": doc.Layers.Count,
        "entity_count": doc.ModelSpace.Count,
    }


def extract_entities(file_path: str | None = None) -> dict:
    """Extract entities from the active AutoCAD document or a DXF file via ezdxf.

    Returns layer names, entity types, and coordinates.
    """
    if file_path and file_path.lower().endswith(('.dxf', '.dwg')):
        return _extract_with_ezdxf(file_path)
    return _extract_with_com(file_path)


def _extract_with_ezdxf(file_path: str) -> dict:
    """Read DXF file directly with ezdxf (no AutoCAD needed for DXF)."""
    try:
        doc = ezdxf.readfile(file_path)
    except Exception as e:
        return {"error": f"Cannot read file: {e}"}

    msp = doc.modelspace()
    layers = [layer.dxf.name for layer in doc.layers]
    entities = []

    for entity in msp:
        entry: dict[str, Any] = {
            "type": entity.dxftype(),
            "layer": entity.dxf.layer,
        }
        if entity.dxftype() == "LINE":
            entry["start"] = list(entity.dxf.start)
            entry["end"] = list(entity.dxf.end)
        elif entity.dxftype() == "LWPOLYLINE":
            entry["points"] = [list(p) for p in entity.get_points(format="xy")]
            entry["closed"] = entity.closed
        elif entity.dxftype() == "POLYLINE":
            entry["points"] = [list(v.dxf.location) for v in entity.vertices]
        elif entity.dxftype() == "CIRCLE":
            entry["center"] = list(entity.dxf.center)
            entry["radius"] = entity.dxf.radius
        elif entity.dxftype() == "ARC":
            entry["center"] = list(entity.dxf.center)
            entry["radius"] = entity.dxf.radius
            entry["start_angle"] = entity.dxf.start_angle
            entry["end_angle"] = entity.dxf.end_angle
        elif entity.dxftype() == "TEXT":
            entry["text"] = entity.dxf.text
            entry["insert"] = list(entity.dxf.insert)
        elif entity.dxftype() == "MTEXT":
            entry["text"] = entity.text
            entry["insert"] = list(entity.dxf.insert)
        elif entity.dxftype() == "INSERT":
            entry["block_name"] = entity.dxf.name
            entry["insert"] = list(entity.dxf.insert)
        entities.append(entry)

    return {
        "source": "ezdxf",
        "file": file_path,
        "layers": layers,
        "entity_count": len(entities),
        "entities": entities[:500],  # Limit for large files
        "truncated": len(entities) > 500,
    }


def _extract_with_com(file_path: str | None) -> dict:
    """Extract entities from AutoCAD via COM."""
    acad = _get_autocad()
    if file_path:
        open_dwg(file_path)
    doc = acad.ActiveDocument
    if not doc:
        return {"error": "No document open in AutoCAD"}

    layers = [doc.Layers.Item(i).Name for i in range(doc.Layers.Count)]
    entities = []
    ms = doc.ModelSpace

    for i in range(ms.Count):
        ent = ms.Item(i)
        entry: dict[str, Any] = {
            "type": ent.ObjectName,
            "layer": ent.Layer,
        }
        try:
            if ent.ObjectName in ("AcDbLine",):
                entry["start"] = list(ent.StartPoint)
                entry["end"] = list(ent.EndPoint)
            elif ent.ObjectName in ("AcDbPolyline", "AcDb2dPolyline", "AcDb3dPolyline"):
                coords = list(ent.Coordinates)
                # Coordinates come as flat array [x1,y1,x2,y2,...] or [x1,y1,z1,...]
                entry["coordinates"] = coords
            elif ent.ObjectName == "AcDbCircle":
                entry["center"] = list(ent.Center)
                entry["radius"] = ent.Radius
            elif ent.ObjectName == "AcDbText":
                entry["text"] = ent.TextString
                entry["insert"] = list(ent.InsertionPoint)
        except Exception:
            pass
        entities.append(entry)
        if len(entities) >= 500:
            break

    return {
        "source": "com",
        "document": doc.Name,
        "layers": layers,
        "entity_count": ms.Count,
        "entities": entities,
        "truncated": ms.Count > 500,
    }


def insert_raster_image(image_path: str, insertion_point: tuple = (0, 0, 0),
                        scale: float = 1.0) -> dict:
    """Insert a raster image (satellite map) into the active AutoCAD document."""
    acad = _get_autocad()
    doc = acad.ActiveDocument
    if not doc:
        return {"error": "No document open in AutoCAD"}

    abs_path = os.path.abspath(image_path)
    if not os.path.isfile(abs_path):
        return {"error": f"Image not found: {abs_path}"}

    import win32com.client
    pt = win32com.client.VARIANT(0x2005, insertion_point)  # VT_ARRAY | VT_R8

    try:
        raster = doc.ModelSpace.AddRaster(abs_path, pt, scale, 0.0)
        return {
            "inserted": True,
            "name": os.path.basename(abs_path),
            "object_name": raster.ObjectName,
        }
    except Exception as e:
        return {"error": f"Failed to insert raster: {e}"}


def export_image(output_name: str = "result.png", width: int = 3840, height: int = 2160) -> dict:
    """Export the current AutoCAD view as a raster image."""
    acad = _get_autocad()
    doc = acad.ActiveDocument
    if not doc:
        return {"error": "No document open in AutoCAD"}

    out_path = str(EXPORT_DIR / output_name)

    try:
        # Zoom extents first
        acad.ZoomExtents()

        # Use Export or plot to raster
        config = doc.ActiveLayout.ConfigName
        doc.ActiveLayout.ConfigName = "PublishToWeb PNG.pc3"

        # Set custom paper size for resolution
        doc.SetVariable("BACKGROUNDPLOT", 0)
        doc.Plot.PlotToFile(out_path)

        doc.ActiveLayout.ConfigName = config
        return {"exported": True, "path": out_path, "width": width, "height": height}
    except Exception:
        # Fallback: use SendCommand for PNGOUT or screenshot
        try:
            doc.SendCommand(f'-EXPORT\nPNG\n{out_path}\n\n')
            time.sleep(2)
            if os.path.isfile(out_path):
                return {"exported": True, "path": out_path}
            return {"error": "Export command sent but file not created yet. Check AutoCAD."}
        except Exception as e2:
            return {"error": f"Export failed: {e2}"}


def create_overlay(dwg_path: str, satellite_image_path: str,
                   output_name: str = "overlay_result.png") -> dict:
    """Full pipeline: open DWG, insert satellite image, export overlay.

    This is the main function for the analysis workflow.
    """
    results = {"steps": []}

    # Step 1: Open DWG
    step1 = open_dwg(dwg_path)
    results["steps"].append({"action": "open_dwg", "result": step1})
    if "error" in step1:
        results["error"] = step1["error"]
        return results

    # Step 2: Insert satellite image
    step2 = insert_raster_image(satellite_image_path)
    results["steps"].append({"action": "insert_satellite", "result": step2})

    # Step 3: Extract entity data for AI analysis
    step3 = _extract_with_com(None)
    results["steps"].append({"action": "extract_entities", "result": step3})

    # Step 4: Export as image
    step4 = export_image(output_name)
    results["steps"].append({"action": "export_image", "result": step4})

    results["output_path"] = step4.get("path")
    return results


def render_dxf_to_image(file_path: str, output_name: str = "dxf_render.png",
                        width: int = 3840, height: int = 2160) -> dict:
    """Render a DXF file to a PNG image using ezdxf + matplotlib (no AutoCAD needed)."""
    try:
        from ezdxf.addons.drawing import matplotlib as ezdxf_mpl

        doc = ezdxf.readfile(file_path)
        out_path = str(EXPORT_DIR / output_name)

        fig = ezdxf_mpl.figure(doc.modelspace())
        fig.savefig(out_path, dpi=300)
        fig.close()

        return {"rendered": True, "path": out_path}
    except ImportError:
        return {"error": "matplotlib is required for DXF rendering. Install with: pip install matplotlib"}
    except Exception as e:
        return {"error": f"DXF render failed: {e}"}


def overlay_on_satellite(dxf_path: str, satellite_path: str,
                         output_name: str = "overlay.png",
                         bounds: dict | None = None) -> dict:
    """Overlay DXF line data onto a satellite image using Pillow (no AutoCAD needed).

    Args:
        dxf_path: Path to DXF file with alignment/linear data
        satellite_path: Path to satellite image (PNG/JPG)
        output_name: Output file name
        bounds: Optional geo-bounds mapping {min_x, min_y, max_x, max_y} for coordinate alignment
    """
    from PIL import Image, ImageDraw

    try:
        sat_img = Image.open(satellite_path).convert("RGBA")
        overlay = Image.new("RGBA", sat_img.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)

        doc = ezdxf.readfile(dxf_path)
        msp = doc.modelspace()

        # Collect all points to determine DXF bounds
        all_points = []
        lines_data = []
        for entity in msp:
            if entity.dxftype() == "LINE":
                s, e = entity.dxf.start, entity.dxf.end
                all_points.extend([(s.x, s.y), (e.x, e.y)])
                lines_data.append(((s.x, s.y), (e.x, e.y)))
            elif entity.dxftype() == "LWPOLYLINE":
                pts = list(entity.get_points(format="xy"))
                all_points.extend(pts)
                for i in range(len(pts) - 1):
                    lines_data.append((pts[i], pts[i + 1]))
                if entity.closed and len(pts) > 1:
                    lines_data.append((pts[-1], pts[0]))

        if not all_points:
            return {"error": "No line/polyline entities found in DXF"}

        xs = [p[0] for p in all_points]
        ys = [p[1] for p in all_points]
        dxf_bounds = bounds or {"min_x": min(xs), "min_y": min(ys), "max_x": max(xs), "max_y": max(ys)}

        margin = 20
        img_w, img_h = sat_img.size
        w = img_w - 2 * margin
        h = img_h - 2 * margin
        dx = dxf_bounds["max_x"] - dxf_bounds["min_x"] or 1
        dy = dxf_bounds["max_y"] - dxf_bounds["min_y"] or 1

        def to_pixel(x: float, y: float) -> tuple[int, int]:
            px = margin + int((x - dxf_bounds["min_x"]) / dx * w)
            py = margin + int((dxf_bounds["max_y"] - y) / dy * h)  # flip Y
            return (px, py)

        for start, end in lines_data:
            p1 = to_pixel(*start)
            p2 = to_pixel(*end)
            draw.line([p1, p2], fill=(255, 50, 50, 200), width=3)

        result = Image.alpha_composite(sat_img, overlay)
        out_path = str(EXPORT_DIR / output_name)
        result.convert("RGB").save(out_path, "PNG")

        return {
            "rendered": True,
            "path": out_path,
            "line_count": len(lines_data),
            "dxf_bounds": dxf_bounds,
            "image_size": list(sat_img.size),
        }
    except Exception as e:
        return {"error": f"Overlay failed: {e}"}
