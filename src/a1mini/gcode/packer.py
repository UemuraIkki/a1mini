"""Build and read the print-ready OPC container used for Bambu G-code."""

from hashlib import md5
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from PIL import Image, ImageDraw

from a1mini.config import BUILD_VOLUME_X, BUILD_VOLUME_Y
from a1mini.models import FilamentSpec, GCodeAnalysis, StockSettings, ToolpathLayer

from .parser import parse_gcode

STOCK_SETTINGS_MEMBER = "Metadata/a1mini_stock_settings.json"

CONTENT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
MODEL_NS = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
MODEL_REL = "http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"
THUMBNAIL_REL = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"


def render_preview(layers: list[ToolpathLayer], *, top: bool = False, size: int = 480) -> bytes:
    scale = 2
    margin = 32 * scale
    width = size * scale
    span = width - 2 * margin
    paper, bed, grid, stroke = (
        ("#edf1f4", "#ffffff", "#d7dfe5", "#126268")
        if top
        else (
            "#162422",
            "#233734",
            "#405451",
            "#94e3be",
        )
    )
    image = Image.new("RGB", (width, width), paper)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        (margin, margin, width - margin, width - margin), radius=8 * scale, fill=bed
    )
    for index in range(1, 9):
        offset = margin + span * index / 9
        draw.line((offset, margin, offset, width - margin), fill=grid, width=scale)
        draw.line((margin, offset, width - margin, offset), fill=grid, width=scale)

    def project(x: float, y: float) -> tuple[float, float]:
        return (
            margin + span * min(1, max(0, x / BUILD_VOLUME_X)),
            width - margin - span * min(1, max(0, y / BUILD_VOLUME_Y)),
        )

    for layer in layers:
        for segment in layer.segments:
            if segment.extruding:
                start = project(segment.x1, segment.y1)
                end = project(segment.x2, segment.y2)
                draw.line((*start, *end), fill=stroke, width=2 * scale)
    result = BytesIO()
    image.resize((size, size), Image.Resampling.LANCZOS).save(result, format="PNG", optimize=True)
    return result.getvalue()


def _xml(root: ET.Element) -> bytes:
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _content_types(stock_settings: bool = False) -> bytes:
    root = ET.Element("Types", xmlns=CONTENT_NS)
    for extension, content_type in (
        ("rels", "application/vnd.openxmlformats-package.relationships+xml"),
        ("model", "application/vnd.ms-package.3dmanufacturing-3dmodel+xml"),
        ("gcode", "text/plain"),
        ("md5", "text/plain"),
        ("config", "application/xml"),
        ("png", "image/png"),
    ):
        ET.SubElement(root, "Default", Extension=extension, ContentType=content_type)
    if stock_settings:
        ET.SubElement(root, "Default", Extension="json", ContentType="application/json")
    return _xml(root)


def _root_relationships() -> bytes:
    root = ET.Element("Relationships", xmlns=RELS_NS)
    ET.SubElement(root, "Relationship", Id="rel0", Type=MODEL_REL, Target="/3D/3dmodel.model")
    ET.SubElement(
        root,
        "Relationship",
        Id="rel1",
        Type=THUMBNAIL_REL,
        Target="/Metadata/plate_1.png",
    )
    return _xml(root)


def _model() -> bytes:
    root = ET.Element("model", xmlns=MODEL_NS, unit="millimeter", attrib={"xml:lang": "en-US"})
    ET.SubElement(root, "resources")
    ET.SubElement(root, "build")
    return _xml(root)


def _slice_info(analysis: GCodeAnalysis, filament: FilamentSpec) -> bytes:
    root = ET.Element("config")
    header = ET.SubElement(root, "header")
    ET.SubElement(header, "header_item", key="X-BBL-Client-Type", value="slicer")
    plate = ET.SubElement(root, "plate")
    for key, value in (
        ("index", "1"),
        ("printer_model_id", "N1"),
        ("nozzle_diameters", "0.4"),
        ("prediction", str(round(analysis.estimated_print_time_s))),
        ("weight", f"{analysis.estimated_weight_g:.5f}"),
    ):
        ET.SubElement(plate, "metadata", key=key, value=value)
    ET.SubElement(
        plate,
        "filament",
        id="1",
        type=filament.material,
        color=filament.color,
        used_m=f"{analysis.total_extruded_mm / 1000:.6f}",
        used_g=f"{analysis.estimated_weight_g:.5f}",
    )
    return _xml(root)


def pack_gcode_to_3mf(
    gcode: str | list[str],
    output_path: str | Path,
    *,
    analysis: GCodeAnalysis | None = None,
    layers: list[ToolpathLayer] | None = None,
    filament: FilamentSpec | None = None,
    preview_png: bytes | None = None,
    stock_settings: StockSettings | None = None,
) -> Path:
    text = gcode if isinstance(gcode, str) else "\n".join(line.rstrip("\r\n") for line in gcode)
    if text and not text.endswith("\n"):
        text += "\n"
    body = text.encode("utf-8")
    filament = filament or FilamentSpec()
    if analysis is None or layers is None:
        parsed, sampled = parse_gcode(text.splitlines(), filament=filament)
        analysis = parsed if analysis is None else analysis
        layers = sampled if layers is None else layers
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, suffix=".3mf", delete=False) as temporary:
        temp_path = Path(temporary.name)
    try:
        with ZipFile(temp_path, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", _content_types(stock_settings is not None))
            archive.writestr("_rels/.rels", _root_relationships())
            archive.writestr("3D/3dmodel.model", _model())
            archive.writestr("Metadata/plate_1.gcode", body)
            archive.writestr(
                "Metadata/plate_1.gcode.md5",
                md5(body, usedforsecurity=False).hexdigest().upper(),
            )
            archive.writestr("Metadata/slice_info.config", _slice_info(analysis, filament))
            archive.writestr("Metadata/plate_1.png", preview_png or render_preview(layers))
            archive.writestr("Metadata/top_plate_1.png", render_preview(layers, top=True))
            if stock_settings is not None:
                archive.writestr(STOCK_SETTINGS_MEMBER, stock_settings.model_dump_json())
        temp_path.replace(output)
    finally:
        temp_path.unlink(missing_ok=True)
    return output


def unpack_gcode_from_3mf(path_3mf: str | Path, plate: int = 1) -> str:
    if plate < 1:
        raise ValueError("A 3MF plate number must be at least 1")
    filename = f"Metadata/plate_{plate}.gcode"
    try:
        with ZipFile(path_3mf) as archive:
            return archive.read(filename).decode("utf-8-sig")
    except KeyError:
        raise ValueError(f"3MF contains no {filename}") from None
    except (BadZipFile, UnicodeError, RuntimeError, NotImplementedError):
        raise ValueError("Cannot read the archived G-code") from None
