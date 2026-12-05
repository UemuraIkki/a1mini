from hashlib import md5
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from PIL import Image

from a1mini.gcode.packer import pack_gcode_to_3mf, unpack_gcode_from_3mf
from a1mini.gcode.parser import parse_gcode
from a1mini.models import FilamentSpec


def test_opc_structure_checksum_slice_metadata_and_preview(tmp_path):
    lines = ["G90", "M83", "G1 X20 Y20 Z.2", "G1 X100 E1000 F1200"]
    analysis, layers = parse_gcode(lines)
    path = pack_gcode_to_3mf(
        lines,
        tmp_path / "job.gcode.3mf",
        analysis=analysis,
        layers=layers,
        filament=FilamentSpec(material="PETG", color="#123456"),
    )
    expected = "\n".join(lines) + "\n"
    with ZipFile(path) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == {
            "[Content_Types].xml",
            "_rels/.rels",
            "3D/3dmodel.model",
            "Metadata/plate_1.gcode",
            "Metadata/plate_1.gcode.md5",
            "Metadata/slice_info.config",
            "Metadata/plate_1.png",
            "Metadata/top_plate_1.png",
        }
        for filename in ("[Content_Types].xml", "_rels/.rels", "3D/3dmodel.model"):
            ET.fromstring(archive.read(filename))
        assert archive.read("Metadata/plate_1.gcode.md5").decode() == (
            md5(expected.encode(), usedforsecurity=False).hexdigest().upper()
        )
        root = ET.fromstring(archive.read("Metadata/slice_info.config"))
        assert root.find("header") is not None
        filament = root.find("plate/filament")
        assert filament.attrib["id"] == "1"
        assert filament.attrib["type"] == "PETG"
        assert filament.attrib["color"] == "#123456"
        assert float(filament.attrib["used_m"]) == 1
        assert float(filament.attrib["used_g"]) == pytest.approx(3.0, rel=0.01)
        for filename in ("Metadata/plate_1.png", "Metadata/top_plate_1.png"):
            with Image.open(BytesIO(archive.read(filename))) as image:
                assert image.format == "PNG"
                assert image.width >= 128
                image.verify()
    assert unpack_gcode_from_3mf(path) == expected


def test_unpack_can_select_a_different_plate(tmp_path):
    path = tmp_path / "plates.3mf"
    with ZipFile(path, "w") as archive:
        archive.writestr("Metadata/plate_2.gcode", "G90\n")
    assert unpack_gcode_from_3mf(path, plate=2) == "G90\n"
    with pytest.raises(ValueError, match="plate_1.gcode"):
        unpack_gcode_from_3mf(path)
