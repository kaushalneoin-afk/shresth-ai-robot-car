"""The hands probe must be able to say what it did not do.

It compares a shipped silhouette counter against a landmark model that is not
installed on this board yet, so its most important behaviour is reporting the
missing half honestly instead of printing a one-column table that looks complete.
"""

from __future__ import annotations

import importlib.util
import json

import pytest

from scripts.vision_hands_probe import cpu_landmark_blocker, landmark_backend, main


class TestCpuLandmarkBlocker:
    """The Pi 4B kills the interpreter over an AES instruction it does not have.

    Measured 2026-10-16: mediapipe 1.1.1 and 1.0.0 install and import, then
    `HandLandmarker.create_from_options` aborts the process with
    `FATAL ERROR: This binary was compiled with aes enabled`. That is not catchable,
    so the probe has to know before it tries - otherwise the geometry half of the
    measurement is lost along with the landmark half.
    """

    def test_the_real_pi4_feature_line_blocks_it(self, tmp_path) -> None:
        cpuinfo = tmp_path / "cpuinfo"
        cpuinfo.write_text("processor\t: 0\nFeatures\t: fp asimd evtstrm crc32 cpuid\n",
                           encoding="utf-8")

        assert "aes" in cpu_landmark_blocker(str(cpuinfo))

    def test_a_cpu_that_has_the_instruction_is_not_blocked(self, tmp_path) -> None:
        cpuinfo = tmp_path / "cpuinfo"
        cpuinfo.write_text("Features\t: fp asimd evtstrm aes pmull sha1 sha2\n",
                           encoding="utf-8")

        assert cpu_landmark_blocker(str(cpuinfo)) == ""

    def test_an_unreadable_cpuinfo_is_not_evidence_of_a_block(self, tmp_path) -> None:
        assert cpu_landmark_blocker(str(tmp_path / "absent")) == ""

    def test_a_blocked_cpu_never_touches_the_landmark_library(self, tmp_path) -> None:
        cpuinfo = tmp_path / "cpuinfo"
        cpuinfo.write_text("Features\t: fp asimd evtstrm crc32 cpuid\n", encoding="utf-8")
        model = tmp_path / "hand_landmarker.task"
        model.write_bytes(b"PK")

        detect, reason = landmark_backend(str(model), cpuinfo_path=str(cpuinfo))

        assert detect is None
        assert "aes" in reason

    def test_a_missing_model_is_reported_before_the_cpu_is_blamed(self, tmp_path) -> None:
        cpuinfo = tmp_path / "cpuinfo"
        cpuinfo.write_text("Features\t: fp asimd evtstrm crc32 cpuid\n", encoding="utf-8")

        detect, reason = landmark_backend(str(tmp_path / "absent.task"),
                                          cpuinfo_path=str(cpuinfo))

        assert detect is None
        assert "no model file" in reason


class TestLandmarkBackend:
    def test_no_model_path_is_reported_as_not_run(self) -> None:
        detect, reason = landmark_backend("")
        assert detect is None
        assert "--model" in reason

    def test_a_missing_model_file_is_named_not_guessed_at(self, tmp_path) -> None:
        detect, reason = landmark_backend(str(tmp_path / "absent.task"))
        assert detect is None
        assert "no model file" in reason


class TestProbeRunsOnAShinyEmptyCorpus:
    def test_a_corpus_of_only_missing_frames_reports_them(self, tmp_path, capsys) -> None:
        record = {
            "case_id": "fin-01-one", "role": "human", "frames": ["fin-01-one-0.png"],
            "simulated": False, "check": {"kind": "fingers", "count": 1},
        }
        (tmp_path / "manifest.jsonl").write_text(json.dumps(record) + "\n",
                                                 encoding="utf-8")

        assert main(["--corpus", str(tmp_path)]) == 0
        printed = capsys.readouterr().out
        assert "NOT RUN" in printed, "no landmark model was given, so it must say so"
        assert "measured(real): 0" in printed

    def test_an_unshot_corpus_is_a_clear_stop(self, tmp_path, capsys) -> None:
        assert main(["--corpus", str(tmp_path)]) == 1
        assert "has not been shot" in capsys.readouterr().out


def test_a_corpus_without_finger_cases_says_so(tmp_path, capsys) -> None:
    record = {"case_id": "obj-01-cup", "role": "human", "frames": [],
              "simulated": False, "check": {"kind": "object_present", "label": "cup"}}
    (tmp_path / "manifest.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")

    assert main(["--corpus", str(tmp_path)]) == 1
    assert "no finger cases" in capsys.readouterr().out


@pytest.mark.skipif(importlib.util.find_spec("cv2") is None,
                   reason="writing a frame the probe can read needs OpenCV")
class TestProbeOverRealFrames:
    """The summary line is where the probe used to crash.

    Every earlier test fed it missing files, so the per-column tally never ran and
    a typo in one of its keys went unnoticed until the probe was run against the
    corpus on the Pi. This writes a frame that exists.
    """

    def _corpus(self, tmp_path, case_id, count) -> str:
        import cv2

        from scripts.vision_hands_probe import draw_hand

        (tmp_path / "human").mkdir(exist_ok=True)
        name = f"{case_id}-0.png"
        cv2.imwrite(str(tmp_path / "human" / name), draw_hand(fingers=count))
        record = {"case_id": case_id, "role": "human", "frames": [name],
                  "simulated": False, "check": {"kind": "fingers", "count": count}}
        (tmp_path / "manifest.jsonl").write_text(json.dumps(record) + "\n",
                                                 encoding="utf-8")
        return str(tmp_path)

    def test_both_columns_are_tallied_over_a_frame_that_exists(self, tmp_path,
                                                               capsys) -> None:
        corpus = self._corpus(tmp_path, "fin-03-three", 3)

        assert main(["--corpus", corpus]) == 0
        printed = capsys.readouterr().out
        assert "measured(real): 1" in printed
        assert "profile: 1/1" in printed
        assert "defects: 1/1" in printed

    def test_a_corpus_of_handless_frames_reports_itself_as_blocked(self, tmp_path,
                                                                   capsys) -> None:
        corpus = self._corpus(tmp_path, "fin-05-no-hand", -1)

        assert main(["--corpus", corpus]) == 0
        printed = capsys.readouterr().out
        assert "BLOCKED" in printed
        assert "NOT accuracy" in printed
