"""The two filename rules `enrol_faces.py` must not get wrong.

Both decide where a photograph lands on disk, so a bug here either overwrites a
person's existing enrolment or splits one person into two identities. The camera
capture itself is bench work and is recorded in docs/VISION_BENCH.md.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "enrol_faces.py"
_spec = importlib.util.spec_from_file_location("enrol_faces", _MODULE_PATH)
enrol_faces = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(enrol_faces)


def test_a_display_name_becomes_a_filename_stem():
    assert enrol_faces.slug("Kaushal") == "kaushal"
    assert enrol_faces.slug("  Aman Sir ") == "aman_sir"
    assert enrol_faces.slug("O'Brien") == "o_brien"
    assert enrol_faces.slug("...") == "", "nothing to build a filename from"


def test_frames_of_one_person_number_up_rather_than_collide(tmp_path):
    assert enrol_faces.next_index(tmp_path, "kaushal") == 1
    (tmp_path / "kaushal_1.jpg").write_bytes(b"x")
    (tmp_path / "kaushal_2.jpg").write_bytes(b"x")
    assert enrol_faces.next_index(tmp_path, "kaushal") == 3, "never overwrite"


def test_another_persons_number_does_not_leak(tmp_path):
    (tmp_path / "ram_7.jpg").write_bytes(b"x")
    assert enrol_faces.next_index(tmp_path, "kaushal") == 1


def test_a_png_frame_still_counts(tmp_path):
    (tmp_path / "kaushal_4.png").write_bytes(b"x")
    assert enrol_faces.next_index(tmp_path, "kaushal") == 5
