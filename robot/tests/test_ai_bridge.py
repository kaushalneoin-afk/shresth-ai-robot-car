"""The AI/hardware bridge: what the agent may see, and what it must never hold.

`app.ai.bridge` is the only place the advisory agent meets real objects, so these
tests own the two claims that make that safe:

  * the vision path reads the camera controller that exists in EVERY mode, and it
    refuses to describe a frame it did not actually receive;
  * nothing motor-shaped is ever handed to the AI layer.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from app.ai.bridge import (
    BridgeSafetyError,
    RuntimeStateProvider,
    RuntimeVisionAnalyzer,
    assert_no_motor_path,
    build_agent_for_runtime,
)
from app.ai.ollama_client import OllamaClientError
from app.config.models import LlmConfig


def frame_array(seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(0, 255, size=(16, 20, 3), dtype=np.uint8)


class FakeCamera:
    """A camera controller that returns whatever the test needs, or fails."""

    def __init__(self, frame: dict[str, Any] | None = None,
                 raises: Exception | None = None) -> None:
        self.frame = frame
        self.raises = raises
        self.grabs = 0

    def grab(self) -> dict:
        self.grabs += 1
        if self.raises is not None:
            raise self.raises
        return dict(self.frame or {})

    def close(self) -> None:
        return None


class FakeClient:
    """Records the vision requests and returns a scripted JSON object."""

    def __init__(self, reply: dict[str, Any] | None = None,
                 raises: Exception | None = None,
                 text: str | None = None,
                 texts: list[str] | None = None) -> None:
        self.reply = reply if reply is not None else {
            "answer": "A hand with five fingers.", "people_visible": 1,
            "people_boxes": [[1, 2, 3, 4]], "obstacles": "none",
        }
        self.raises = raises
        # What a plain-words model answers when it is not given a JSON contract.
        self.text = ("Three fingers are held up." if text is None else text)
        # Scripted per-request answers, for the models that only answer on a
        # second try (measured with moondream on the Pi).
        self.texts = list(texts) if texts is not None else None
        self.prompts: list[str] = []
        self.images: list[list[str]] = []
        self.options: list[dict[str, Any]] = []
        self.timeouts: list[Any] = []
        self.keep_alives: list[Any] = []
        self.json_calls = 0
        self.text_calls = 0

    def ping(self) -> str | None:
        return "0.35.0"

    def generate_json(self, prompt: str, model: str = "", system: str | None = None,
                      images_b64: list[str] | None = None,
                      options: dict[str, Any] | None = None,
                      timeout_s: Any = None,
                      keep_alive: Any = None) -> Any:
        self.prompts.append(prompt)
        self.images.append(images_b64 or [])
        self.options.append(options or {})
        self.timeouts.append(timeout_s)
        self.keep_alives.append(keep_alive)
        self.json_calls += 1
        if self.raises is not None:
            raise self.raises
        return self.reply

    def generate(self, prompt: str, model: str = "", system: str | None = None,
                 options: dict[str, Any] | None = None,
                 images_b64: list[str] | None = None,
                 timeout_s: Any = None,
                 keep_alive: Any = None) -> str:
        self.prompts.append(prompt)
        self.images.append(images_b64 or [])
        self.options.append(options or {})
        self.timeouts.append(timeout_s)
        self.keep_alives.append(keep_alive)
        self.text_calls += 1
        if self.raises is not None:
            raise self.raises
        if self.texts is not None:
            return self.texts.pop(0) if self.texts else ""
        return self.text


def make_analyzer(camera: FakeCamera, client: FakeClient,
                  **kw: Any) -> RuntimeVisionAnalyzer:
    args: dict[str, Any] = dict(model="qwen2.5vl:3b", timeout_s=12.0)
    args.update(kw)
    return RuntimeVisionAnalyzer(client=client, camera=camera, **args)  # type: ignore[arg-type]


class TestFastTiersWiredIn:
    """The deterministic tiers sit in front of the VLM in the real analyzer."""

    @staticmethod
    def _red_swatch() -> Any:
        image = np.zeros((120, 120, 3), dtype=np.uint8)
        image[:, :] = (20, 30, 210)  # BGR: red
        return image

    def test_a_colour_question_is_answered_without_calling_a_model(self) -> None:
        from app.config.models import VisionConfig

        camera = FakeCamera({"ok": True, "source": "real", "simulated": False,
                             "stale": False, "newest_frame_ms": 40,
                             "data": {"human": self._red_swatch()}})
        client = FakeClient()
        analyzer = make_analyzer(camera, client,
                                 vision_config=VisionConfig(enabled=True))

        answer = analyzer.describe_fast("What colour is this?")

        assert answer is not None and answer["tier"] == "colour"
        assert answer["answer"] == "It looks red."
        assert answer["confident"] is True
        assert client.prompts == []

    def test_the_tiers_can_be_switched_off_and_the_vlm_still_answers(
        self,
    ) -> None:
        from app.config.models import VisionConfig

        camera = FakeCamera({"ok": True, "source": "real", "simulated": False,
                             "data": {"human": self._red_swatch()}})
        analyzer = make_analyzer(
            camera, FakeClient(),
            vision_config=VisionConfig(enabled=True, fast_tiers_enabled=False))

        assert analyzer.describe_fast("What colour is this?") is None

    def test_a_stale_frame_is_refused_by_the_fast_tier_too(self) -> None:
        from app.config.models import VisionConfig

        camera = FakeCamera({"ok": True, "source": "real", "simulated": False,
                             "stale": True, "newest_frame_ms": 5000,
                             "stale_ms": 1500,
                             "data": {"human": self._red_swatch()}})
        analyzer = make_analyzer(camera, FakeClient(),
                                 vision_config=VisionConfig(enabled=True))

        answer = analyzer.describe_fast("What colour is this?")

        assert answer["available"] is False
        assert "5000 ms old" in answer["reason"]


class TestFrameSelection:
    def test_a_person_question_answers_from_the_human_camera(self) -> None:
        camera = FakeCamera({"ok": True, "source": "real", "simulated": False,
                             "data": {"human": frame_array(1),
                                      "ground": frame_array(2)}})
        client = FakeClient()
        result = make_analyzer(camera, client).describe("How many fingers?")
        assert result["camera"] == "human"
        assert "human camera" in client.prompts[0]

    def test_a_floor_question_answers_from_the_ground_camera(self) -> None:
        camera = FakeCamera({"ok": True, "source": "real", "simulated": False,
                             "data": {"human": frame_array(1),
                                      "ground": frame_array(2)}})
        result = make_analyzer(camera, FakeClient()).describe("What is on the floor?")
        assert result["camera"] == "ground"

    def test_the_requested_role_wins_when_the_other_eye_is_dark(self) -> None:
        camera = FakeCamera({"ok": True, "source": "real",
                             "data": {"ground": frame_array(2)}})
        result = make_analyzer(camera, FakeClient()).describe("What are my fingers?")
        assert result["camera"] == "ground"

    def test_a_single_frame_array_is_accepted(self) -> None:
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(3)})
        result = make_analyzer(camera, FakeClient()).describe("What is this?")
        assert result["camera"] == "camera"


class TestNothingToSee:
    """A missing frame is a failure to report, never a picture to describe."""

    def test_a_failed_capture_raises_before_the_model_is_called(self) -> None:
        camera = FakeCamera({"ok": False, "error": "no frame from any camera role",
                             "data": None})
        client = FakeClient()
        with pytest.raises(LookupError, match="no frame from any camera role"):
            make_analyzer(camera, client).describe("What is this?")
        assert client.prompts == []

    def test_no_pixels_at_all_raises(self) -> None:
        camera = FakeCamera({"ok": True, "source": "simulated", "data": None,
                             "note": "SIMULATED frame"})
        with pytest.raises(LookupError, match="no pixels"):
            make_analyzer(camera, FakeClient()).describe("What is this?")

    def test_an_empty_role_dict_raises(self) -> None:
        camera = FakeCamera({"ok": True, "source": "real", "data": {}})
        with pytest.raises(LookupError, match="no pixels"):
            make_analyzer(camera, FakeClient()).describe("What is this?")

    def test_a_grab_that_throws_becomes_a_lookup_error(self) -> None:
        camera = FakeCamera(raises=RuntimeError("libcamera is wedged"))
        with pytest.raises(LookupError, match="libcamera is wedged"):
            make_analyzer(camera, FakeClient()).describe("What is this?")

    def test_an_old_frame_is_refused_not_described_as_now(self) -> None:
        # The shared stream always has *some* last frame; speaking about one the
        # camera stopped supplying would report the past as the present.
        camera = FakeCamera({"ok": True, "source": "real", "stale": True,
                             "newest_frame_ms": 5000, "stale_ms": 1500,
                             "data": {"human": frame_array(4)}})
        client = FakeClient()
        with pytest.raises(LookupError, match="5000 ms old"):
            make_analyzer(camera, client).describe("What is this?")
        assert client.prompts == []

    def test_a_missing_camera_controller_is_reported_not_faked(self) -> None:
        analyzer = make_analyzer(FakeCamera(), FakeClient())
        analyzer._camera = None
        with pytest.raises(LookupError, match="no camera controller"):
            analyzer.describe("What is this?")

    def test_a_dead_model_is_reported_as_a_model_failure(self) -> None:
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(4)})
        client = FakeClient(raises=OllamaClientError("connection refused"))
        with pytest.raises(LookupError, match="vision model unavailable"):
            make_analyzer(camera, client).describe("What is this?")

    def test_a_simulated_frame_is_marked_in_the_result(self) -> None:
        camera = FakeCamera({"ok": True, "source": "simulated", "simulated": True,
                             "data": frame_array(5)})
        result = make_analyzer(camera, FakeClient()).describe("What is this?")
        assert result["simulated"] is True
        assert "SIMULATED" in result["note"]


class TestModelRequest:
    def test_the_frame_is_sent_as_one_image_and_the_question_is_kept(self) -> None:
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(6)})
        client = FakeClient()
        make_analyzer(camera, client).describe("What colour is this?", max_tokens=42)
        assert len(client.images[0]) == 1
        assert client.images[0][0].startswith("iVBOR")  # PNG, base64
        assert "What colour is this?" in client.prompts[0]
        assert client.options[0]["num_predict"] == 42
        assert client.timeouts[0] == 12.0

    def test_the_prompt_demands_only_what_is_visible(self) -> None:
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(7)})
        client = FakeClient()
        make_analyzer(camera, client).describe("What is this?")
        assert "actually visible" in client.prompts[0]

    def test_the_context_window_is_set_not_defaulted(self) -> None:
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(8)})
        client = FakeClient()
        make_analyzer(camera, client, num_ctx=1024).describe("What is this?")
        assert client.options[0]["num_ctx"] == 1024

    def test_a_look_carries_its_own_residency_budget(self) -> None:
        # A look is the rare request and the expensive one to keep loaded, so it
        # must be sent with its own `keep_alive` rather than the server default.
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(8)})
        client = FakeClient()
        make_analyzer(camera, client, keep_alive="10s").describe("What is this?")
        assert client.keep_alives == ["10s"]

    def test_no_vision_override_leaves_residency_to_the_server(self) -> None:
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(8)})
        client = FakeClient()
        make_analyzer(camera, client).describe("What is this?")
        assert client.keep_alives == [None]


class TestPlainVisionModel:
    """Small vision models cannot hold a JSON contract, and must not be faked.

    Measured on the Pi 2026-10-13: moondream - the only vision model small
    enough to load on a 4 GB board - answered the JSON request with a bare
    coordinate list and no text at all. So `describe()` can ask for one plain
    sentence instead, and then the count and boxes genuinely do not exist.
    """

    def _plain(self, text: str = "Three fingers are held up."):
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(9)})
        client = FakeClient(text=text)
        analyzer = make_analyzer(camera, client, structured_output=False)
        return analyzer, client

    def test_plain_mode_uses_the_format_the_model_answers_in(self) -> None:
        analyzer, client = self._plain()
        result = analyzer.describe("How many fingers am I holding up?")
        assert client.text_calls == 1 and client.json_calls == 0
        # Measured on the Pi: moondream answers `<image>\n<question>` and answers
        # nothing at all to an instruction paragraph.
        assert client.prompts[0] == "<image>\nHow many fingers am I holding up?"
        assert "Do not output JSON" not in client.prompts[0]
        assert result["answer"] == "Three fingers are held up."

    def test_plain_mode_reports_no_count_instead_of_inventing_one(self) -> None:
        analyzer, _ = self._plain()
        result = analyzer.describe("What is this?")
        assert result["people_visible"] is None
        assert result["people_boxes"] == []
        assert "no count" in result["note"]

    def test_a_follow_never_starts_on_a_model_that_gives_no_boxes(self) -> None:
        analyzer, _ = self._plain()
        verdict = analyzer.detect_person()
        assert verdict["detected"] is False
        assert verdict["unsupported"] is True
        # The old behaviour: an absent count collapsed to zero and was reported
        # as "no person visible in frame" - a perception fact the model never said.
        assert "no person visible" not in verdict["reason"]

    def test_an_empty_plain_answer_is_a_failure_not_a_blank_spoken_line(self) -> None:
        analyzer, _ = self._plain(text="   ")
        with pytest.raises(LookupError, match="no answer"):
            analyzer.describe("What is this?")

    def test_one_sentence_is_cut_from_a_model_that_does_not_stop(self) -> None:
        # Measured with moondream on the Pi: it opens with a newline and then
        # rambles for the whole token budget, so the sentence is cut here rather
        # than assumed.
        analyzer, _ = self._plain("\nThe image shows three fingers. "
                                  "It also shows a desk and a chair, and the "
                                  "lighting is dim.")
        assert analyzer.describe("What is this?")["answer"] == "The image shows three fingers."

    def test_a_one_word_answer_still_counts_as_an_answer(self) -> None:
        analyzer, _ = self._plain("!!!")
        assert analyzer.describe("What is this?")["answer"] == "!!!"

    def test_a_leading_newline_is_not_treated_as_no_answer(self) -> None:
        analyzer, _ = self._plain("\nA hand.")
        assert analyzer.describe("What is this?")["answer"] == "A hand."

    def test_an_immediate_empty_completion_is_asked_again(self) -> None:
        # Measured on the Pi 2026-10-13: the first look after the model unloaded
        # answered `''` twice in a row in 4.0 s, and the next looks on the same
        # warm model answered in full at 54.9 s and 39.1 s. An empty reply costs
        # about two seconds, so the frame is re-asked rather than given up on.
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(9)})
        client = FakeClient(texts=["", "A hand with four fingers."])
        analyzer = make_analyzer(camera, client, structured_output=False)
        result = analyzer.describe("What is this?")
        assert client.text_calls == 2
        assert result["answer"] == "A hand with four fingers."
        assert result["attempts"] == 2

    def test_a_question_the_model_will_not_answer_falls_back_to_a_description(self) -> None:
        # Measured on the Pi 2026-10-13: "What is in front of you?" answered `''`
        # three times in a row (5.7 s), while the look before it and the look
        # after it - both answered - took 49.2 s and 38.3 s. Repeating the words
        # cannot fix that; the neutral describe-form is the one that answered in
        # every measurement, so it is asked next and labelled as a description.
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(9)})
        client = FakeClient(texts=["", "It shows a hand."])
        analyzer = make_analyzer(camera, client, structured_output=False)
        result = analyzer.describe("What is in front of you?")
        assert client.prompts[1] == "<image>\nDescribe this image."
        assert result["answer"] == "It shows a hand."
        assert result["attempts"] == 2
        assert result["asked_as_description"] is True
        assert "description of the frame instead" in result["note"]
        assert "no count" in result["note"]

    def test_a_plain_look_releases_the_vision_model_when_it_answers(self) -> None:
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(9)})
        client = FakeClient(texts=["A hand."])
        analyzer = make_analyzer(camera, client, structured_output=False,
                                 keep_alive="10s")
        analyzer.describe("What is this?")
        assert client.keep_alives == ["10s"]

    def test_the_description_form_is_asked_before_the_budget_can_run_out(
        self,
    ) -> None:
        # Measured in the live service on the Pi 2026-10-13: a garbled spoken ask
        # spent 285.9 s and 299.1 s repeating the operator's own words and then
        # failed with "vision model returned no answer" - the fallback was never
        # sent, because the old order drained the budget on one form first. The
        # forms are round-robined now, so the proven one is attempt two.
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(9)})
        client = FakeClient(texts=["", "", "", ""])
        analyzer = make_analyzer(camera, client, structured_output=False)
        with pytest.raises(LookupError, match="after 4 attempts"):
            analyzer.describe("What is in front of you?")
        assert client.prompts == [
            "<image>\nWhat is in front of you?",
            "<image>\nDescribe this image.",
            "<image>\nWhat is in front of you?",
            "<image>\nDescribe this image.",
        ]

    def test_a_direct_answer_is_not_labelled_as_a_fallback(self) -> None:
        analyzer, _ = self._plain()
        result = analyzer.describe("What is this?")
        assert result["asked_as_description"] is False
        assert "instead" not in result["note"]

    def test_the_fallback_is_not_asked_twice_when_it_was_already_the_question(
        self,
    ) -> None:
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(9)})
        client = FakeClient(texts=["", ""])
        analyzer = make_analyzer(camera, client, structured_output=False)
        with pytest.raises(LookupError, match="after 2 attempts"):
            analyzer.describe("Describe this image.")
        assert client.text_calls == 2
        assert client.prompts == ["<image>\nDescribe this image."] * 2

    def test_the_retry_reuses_the_frame_it_already_captured(self) -> None:
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(9)})
        client = FakeClient(texts=["", "", "A hand."])
        analyzer = make_analyzer(camera, client, structured_output=False)
        analyzer.describe("What is this?")
        assert camera.grabs == 1

    def test_a_model_that_never_answers_still_fails_honestly(self) -> None:
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(9)})
        client = FakeClient(texts=["", "", "", ""])
        analyzer = make_analyzer(camera, client, structured_output=False)
        with pytest.raises(LookupError, match="after 4 attempts"):
            analyzer.describe("What is this?")
        assert client.text_calls == 4

    def test_repeats_are_given_only_what_the_look_budget_leaves(self) -> None:
        # The budget is what the operator waits for. A retry that starts with no
        # time left would turn one slow model into three of them.
        camera = FakeCamera({"ok": True, "source": "real", "data": frame_array(9)})
        client = FakeClient(texts=["", "", ""])
        analyzer = make_analyzer(camera, client, structured_output=False,
                                 timeout_s=0.001)
        with pytest.raises(LookupError, match="no answer"):
            analyzer.describe("What is this?")
        assert client.text_calls == 1
        assert analyzer._timeout_s == 0.001


def _decode_png(png: bytes) -> tuple[int, int, bytes]:
    """Walk a PNG with the standard library and return (width, height, pixels).

    Verifies every chunk CRC and that the IDAT decompresses to exactly
    height rows of (1 + 3*width) bytes. A writer that mis-orders length/type/
    data/CRC, or that lies about the dimensions, fails here - not in a
    "starts with iVBOR" check that a broken file can also pass.
    """
    import struct
    import zlib

    assert png[:8] == b"\x89PNG\r\n\x1a\n", "missing PNG signature"
    pos, idat, ihdr = 8, b"", None
    while pos < len(png):
        (length,) = struct.unpack(">I", png[pos:pos + 4])
        tag = png[pos + 4:pos + 8]
        data = png[pos + 8:pos + 8 + length]
        (stored_crc,) = struct.unpack(">I", png[pos + 8 + length:pos + 12 + length])
        assert stored_crc == zlib.crc32(tag + data) & 0xFFFFFFFF, f"{tag} CRC wrong"
        if tag == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", data)
        elif tag == b"IDAT":
            idat += data
        elif tag == b"IEND":
            assert data == b""
        pos += 12 + length
    assert ihdr is not None, "no IHDR"
    width, height, depth, colour = ihdr[0], ihdr[1], ihdr[2], ihdr[3]
    assert (depth, colour) == (8, 2), "not 8-bit RGB"
    raw = zlib.decompress(idat)
    stride = 1 + 3 * width
    assert len(raw) == stride * height, "IDAT does not match IHDR size"
    rows = bytearray()
    for row in range(height):
        block = raw[row * stride:(row + 1) * stride]
        assert block[0] == 0, "only filter 0 rows are written"
        rows += block[1:]
    return width, height, bytes(rows)


class TestPngEncoding:
    """The encoder is the only thing between a frame and the model's eyes.

    On 2026-10-13 the chunk writer put the CRC before the data. The bytes began
    with a valid PNG signature, so a prefix check passed while Ollama answered
    every vision request with "Failed to load image" - the robot would have been
    blind with a green test suite. These tests decode what is written.
    """

    def test_the_encoded_png_decodes_back_to_the_same_pixels(self) -> None:
        from app.ai.bridge import _encode_png

        array = frame_array(3)
        width, height, pixels = _decode_png(_encode_png(array))
        assert (width, height) == (array.shape[1], array.shape[0])
        assert pixels == array.tobytes()

    def test_a_wide_array_is_not_made_square_by_the_encoder(self) -> None:
        from app.ai.bridge import _encode_png

        array = frame_array(4)  # 16 rows x 20 columns
        width, height, _ = _decode_png(_encode_png(array))
        assert (width, height) == (20, 16)

    def test_extra_channels_are_dropped_before_encoding(self) -> None:
        from app.ai.bridge import _encode_png

        rgb = frame_array(5)
        rgba = np.dstack([rgb, np.full(rgb.shape[:2], 255, dtype=np.uint8)])
        width, height, pixels = _decode_png(_encode_png(rgba))
        assert (width, height) == (rgb.shape[1], rgb.shape[0])
        assert pixels == rgb.tobytes()



class TestAgentWiring:
    """`build_agent_for_runtime` must hand the agent a camera that exists."""

    def _runtime(self, camera: Any) -> Any:
        return SimpleNamespace(
            config=SimpleNamespace(llm=LlmConfig(enabled=True, vision_enabled=True)),
            registry=SimpleNamespace(camera=camera, vision=None, mission=None,
                                     navigation=None, simulated=True),
            status=None,
        )

    def test_the_camera_controller_is_used_when_there_is_no_vision_controller(
        self,
    ) -> None:
        # This is hardware-test mode: `registry.vision` is None by design and the
        # camera is live. Wiring this to the vision controller is what made the
        # robot claim it had no camera in front of two real ones.
        camera = FakeCamera()
        agent = build_agent_for_runtime(self._runtime(camera), log=None)
        assert agent._vision is not None
        assert agent._vision._camera is camera

    def test_no_camera_means_no_analyzer_and_no_crash(self) -> None:
        agent = build_agent_for_runtime(self._runtime(None), log=None)
        assert agent._vision is None

    def test_no_vlm_and_no_tiers_builds_no_analyzer(self) -> None:
        # Neither capability is configured: no VLM, and no vision section for the
        # tiers to read their detector model from.
        runtime = self._runtime(FakeCamera())
        runtime.config.llm = LlmConfig(enabled=True, vision_enabled=False)
        agent = build_agent_for_runtime(runtime, log=None)
        assert agent._vision is None


class TestFastTiersWithoutVlm:
    """The deterministic tiers are not the vision model's subscriber.

    `llm.vision_enabled: false` is how this bench keeps moondream's ~1.3 GB and
    its measured 320-406 s looks off a 4 GB board. Gating the whole analyzer on
    that flag also switched the ONNX detector off, and the turn fell through to a
    text model that has no camera: measured on the Pi 2026-10-16 it answered
    "what objects are in front of me?" with "I am in front of you."
    """

    def _runtime(self, camera: Any, *, vision_enabled: bool,
                 fast_tiers: bool = True) -> Any:
        from app.config.models import VisionConfig

        return SimpleNamespace(
            config=SimpleNamespace(
                llm=LlmConfig(enabled=True, vision_enabled=vision_enabled),
                vision=VisionConfig(
                    enabled=True, fast_tiers_enabled=fast_tiers,
                    detection_model="onnx",
                    onnx_model_path="/tmp/yolo11n-does-not-exist.onnx"),
            ),
            registry=SimpleNamespace(camera=camera, vision=None, mission=None,
                                     navigation=None, simulated=False),
            status=None,
        )

    def test_the_tiers_are_wired_even_with_the_vision_model_off(self) -> None:
        agent = build_agent_for_runtime(
            self._runtime(FakeCamera(), vision_enabled=False), log=None)
        assert agent._vision is not None
        assert agent._vision._fast is not None

    def test_a_tier_only_analyzer_never_calls_the_vlm(self) -> None:
        from app.config.models import VisionConfig

        client = FakeClient()
        analyzer = RuntimeVisionAnalyzer(
            client=client, camera=FakeCamera(frame={"ok": True, "source": "real",
                                                    "data": {"human": frame_array(2)}}),
            model="moondream",
            vision_config=VisionConfig(enabled=True, detection_model="onnx",
                                       onnx_model_path="/tmp/none.onnx"),
            vlm_enabled=False)
        with pytest.raises(LookupError, match="vision model is switched off"):
            analyzer.describe("what is this?")
        assert client.json_calls == 0
        assert client.text_calls == 0
        # Refusing the model does not refuse the tiers.
        assert analyzer.detector_status()["enabled"] is True

    def test_the_detector_is_reported_as_configured_with_the_vlm_off(self) -> None:
        # The screen must be able to tell "the detector is here" from "the vision
        # model is off". Both are true here, and neither is a fault.
        agent = build_agent_for_runtime(
            self._runtime(FakeCamera(), vision_enabled=False), log=None)
        status = agent.detector_facts()
        assert status["enabled"] is True
        assert status["configured"] is True

    def test_turning_the_tiers_off_with_no_vlm_wires_nothing(self) -> None:
        agent = build_agent_for_runtime(
            self._runtime(FakeCamera(), vision_enabled=False, fast_tiers=False),
            log=None)
        assert agent._vision is None


class _FakeScan:
    def __init__(self, distances: dict[str, float | None]) -> None:
        self._distances = distances

    def distance(self, label: str) -> float | None:
        return self._distances.get(label)


class _FakeUltrasonic:
    def __init__(self, error: Exception | None = None) -> None:
        self._error = error
        self.calls: list[str] = []

    def scan(self) -> _FakeScan:
        self.calls.append("scan")
        if self._error is not None:
            raise self._error
        return _FakeScan({"front_left": 42.0, "front_right": 30.0})


class _FakeBattery:
    def __init__(self, error: Exception | None = None) -> None:
        self._error = error
        self.calls: list[str] = []

    def read_mv(self) -> int:
        self.calls.append("read_mv")
        if self._error is not None:
            raise self._error
        return 8_100

    def ok(self) -> bool:
        self.calls.append("ok")
        return True


class _FakeMotors:
    def gate_state(self) -> Any:
        return SimpleNamespace(value="disarmed")


class _FakeMission:
    def __init__(self, running: bool = False) -> None:
        self._running = running

    def records(self) -> list[Any]:
        if not self._running:
            return []
        return [SimpleNamespace(mission_id="m-1", mission="patrol",
                                status="running", retries=0)]


def _runtime(*, simulated: bool = False, sonar_error: Exception | None = None,
             battery_error: Exception | None = None, facts: Any = ...,
             mission: bool = False, state: str = "ready",
             sonar: Any = ..., battery_mv: Any = ...,
             battery_health: str = "ok") -> Any:
    """A runtime shaped like the service: a status board that publishes telemetry.

    `facts=None` removes the board entirely, which is the bench-script case where
    the provider has to read the controllers itself.
    """
    if facts is ...:
        facts = SimpleNamespace(
            camera_frame_ok=True,
            camera_frame_source="ground:ov5647, human:USB2.0 PC CAMERA",
            camera_error="",
        )
    if sonar is ...:
        sonar = {"front_left": 42.0, "front_right": 30.0}
    if battery_mv is ...:
        battery_mv = 8_100
    registry = SimpleNamespace(
        ultrasonic=_FakeUltrasonic(sonar_error),
        battery=_FakeBattery(battery_error),
        motors=_FakeMotors(),
        mission=_FakeMission(mission),
        simulated=simulated,
    )
    status = None if facts is None else SimpleNamespace(
        facts=facts, sonar_channels=sonar, battery_mv=battery_mv,
        battery_health=battery_health,
    )
    return SimpleNamespace(
        registry=registry,
        state=SimpleNamespace(state=SimpleNamespace(value=state)),
        mode=SimpleNamespace(value="hardware-test"),
        status=status,
    )


def _view(**kw: Any) -> Any:
    return RuntimeStateProvider(_runtime(**kw))()


class TestRuntimeStateProvider:
    """The one path from live telemetry into the prompt.

    Nothing constructed a `RobotStateView` through the provider until
    2026-10-13, so an argument the dataclass does not accept stayed invisible: on
    the real robot every spoken question died in 0.1 s with
    `TypeError: RobotStateView.__init__() got an unexpected keyword 'simulated'`
    and the operator only ever heard the deterministic fallback.
    """

    def test_live_telemetry_becomes_a_state_view(self) -> None:
        view = RuntimeStateProvider(_runtime())()
        assert view.lifecycle_state == "ready"
        assert view.mode == "hardware-test"
        assert view.gate_state == "disarmed"
        assert view.estop_latched is False
        assert view.battery_volts == 8.1
        assert view.battery_ok is True
        assert view.clearances_cm == {
            "front_left": 42.0, "front_center": None,
            "front_right": 30.0, "rear": None,
        }
        assert view.simulated is False

    def test_the_summary_labels_whether_the_data_is_hardware(self) -> None:
        # A prompt must never let simulated telemetry read as verified hardware.
        assert _view(simulated=True).summary()["simulated"] is True
        assert _view(simulated=False).summary()["simulated"] is False

    def test_a_failing_sensor_gives_unknown_not_a_crash(self) -> None:
        # Each source fails on its own: a dead sonar must not silence the
        # battery, and a dead battery must not silence the sonar.
        view = RuntimeStateProvider(_runtime(sonar={}))()
        assert all(v is None for v in view.clearances_cm.values())
        assert view.battery_volts == 8.1

        view = RuntimeStateProvider(
            _runtime(battery_mv=None, battery_health="unknown")
        )()
        assert view.battery_volts is None
        assert view.battery_ok is False
        assert view.clearances_cm["front_left"] == 42.0

    def test_a_low_pack_is_never_reported_as_healthy(self) -> None:
        view = RuntimeStateProvider(_runtime(battery_health="low"))()
        assert view.battery_volts == 8.1
        assert view.battery_ok is False

    def test_answering_a_question_costs_no_serial_frames(self) -> None:
        """The provider must read the board, never the link.

        On 2026-10-13 19:24:51 the Pi logged `ProtocolError: crc mismatch` from
        `registry.ultrasonic.scan()` inside this provider: the ai-worker thread
        wrote a SONAR_ALL frame while the control loop was mid-heartbeat on the
        same `/dev/ttyACM0`, and the two readers consumed each other's replies.
        `app.ui.feed` documents the rule the provider broke - the runtime tick is
        the only thing that may touch the link.
        """
        runtime = _runtime()
        view = RuntimeStateProvider(runtime)()
        assert view.battery_volts == 8.1
        assert view.clearances_cm["front_left"] == 42.0
        assert view.gate_state == "disarmed"
        assert runtime.registry.ultrasonic.calls == []
        assert runtime.registry.battery.calls == []

    def test_without_a_board_the_controllers_are_the_source(self) -> None:
        runtime = _runtime(facts=None)
        view = RuntimeStateProvider(runtime)()
        assert view.clearances_cm["front_left"] == 42.0
        assert view.battery_volts == 8.1
        assert view.battery_ok is True
        assert runtime.registry.ultrasonic.calls == ["scan"]
        assert runtime.registry.battery.calls == ["read_mv", "ok"]

    def test_a_controller_that_throws_on_the_fallback_path_is_still_unknown(self) -> None:
        runtime = _runtime(facts=None, sonar_error=RuntimeError("crc mismatch"),
                           battery_error=RuntimeError("adc fault"))
        view = RuntimeStateProvider(runtime)()
        assert all(v is None for v in view.clearances_cm.values())
        assert view.battery_volts is None
        assert view.battery_ok is False

    def test_the_camera_facts_come_from_the_status_board(self) -> None:
        # `registry.vision` only exists in simulation, so the provider reads the
        # board's cached probe instead - that is what lets a real frame reach the
        # model description in hardware-test mode.
        view = RuntimeStateProvider(_runtime())()
        assert view.camera["enabled"] is True
        assert view.camera["frame_ok"] is True
        assert view.camera["simulated"] is False
        assert view.camera["source"] == "ground:ov5647, human:USB2.0 PC CAMERA"

    def test_a_missing_status_board_does_not_invent_a_camera(self) -> None:
        view = RuntimeStateProvider(_runtime(facts=None))()
        assert view.camera == {"enabled": False, "simulated": False}

    def test_a_running_mission_is_carried_into_the_view(self) -> None:
        view = RuntimeStateProvider(_runtime(mission=True))()
        assert view.active_mission == {
            "mission_id": "m-1", "mission": "patrol", "status": "running",
            "retries": 0,
        }

    def test_an_estop_latches_in_the_view(self) -> None:
        view = RuntimeStateProvider(_runtime(state="estop"))()
        assert view.estop_latched is True


class TestSafetyBoundary:
    def test_a_motor_service_instance_is_refused(self) -> None:
        from app.safety.service import MotorService

        service = MotorService.__new__(MotorService)  # the check is about the type
        with pytest.raises(BridgeSafetyError):
            assert_no_motor_path(object(), service)

    def test_a_gate_instance_is_refused(self) -> None:
        from app.config.models import RobotConfig
        from app.safety.gate import SafetyGate

        with pytest.raises(BridgeSafetyError):
            assert_no_motor_path(SafetyGate(RobotConfig()))

    def test_a_link_client_is_refused(self) -> None:
        from app.communication.link import Esp32LinkClient

        with pytest.raises(BridgeSafetyError):
            assert_no_motor_path(Esp32LinkClient.__new__(Esp32LinkClient))

    def test_read_only_objects_pass(self) -> None:
        assert_no_motor_path(FakeClient(), FakeCamera(), None)

    def test_the_ai_layer_holds_no_forbidden_module(self) -> None:
        import app.ai.agent as agent_module
        import app.ai.bridge as bridge_module

        for module in (agent_module, bridge_module):
            for value in vars(module).values():
                origin = getattr(value, "__module__", "") or ""
                assert "app.safety" not in origin, (module.__name__, value)
                assert "app.communication" not in origin, (module.__name__, value)


__all__ = ["TestAgentWiring", "TestFrameSelection", "TestModelRequest",
           "TestNothingToSee", "TestRuntimeStateProvider",
           "TestSafetyBoundary"]
