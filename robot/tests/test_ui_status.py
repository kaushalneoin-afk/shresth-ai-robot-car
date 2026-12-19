"""Status board, socket transport and the kiosk's display model.

The socket tests need AF_UNIX, so they are skipped on the Windows dev host and
run on the Pi.
"""

from __future__ import annotations

import json
import socket
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from app.ui.facegrid import Pose
from app.ui.kiosk import (
    ANIMATION_DT_MAX_S,
    KioskView,
    animation_dt_s,
    estop_box,
    face_report,
    newest_snapshot,
    row_geometry,
    row_text_px,
)
from app.ui.portrait import Portrait
from app.ui.preflight import COMPONENTS, PreflightFacts, evaluate
from app.ui.status import (
    PERSON_STALE_S,
    PROTOCOL_VERSION,
    SAY_MAX_CHARS,
    StatusBoard,
    StatusClient,
    StatusServer,
    listener_alive,
    resolve_socket_path,
)

needs_unix = pytest.mark.skipif(
    sys.platform == "win32" or not hasattr(socket, "AF_UNIX"),
    reason="AF_UNIX status socket is only available on the Pi/Linux dev host",
)


def _board(mode: str = "hardware-test", simulated: bool = False) -> StatusBoard:
    board = StatusBoard()
    board.mode = mode
    board.simulated = simulated
    board.robot_state = "ready"
    board.gate_state = "ARMED"
    board.watchdog_armed = True
    # A robot that has finished reporting also has drive states filled in. Leaving
    # them None would make this fixture's banner read "unmeasured", not "healthy".
    board.facts.navigation_enabled = False
    board.facts.route_loaded = False
    board.facts.route_configured = False
    board.boot_phase = "ready"
    board.heartbeat_ok = True
    board.sonar_channels = {"front_left": 50.0, "front_center": 60.0,
                           "front_right": 55.0, "rear": 40.0}
    board.battery_mv = 7_800
    board.battery_health = "ok"
    board.facts.esp32_ping_ok = True
    board.facts.esp32_heartbeat_ok = True
    board.facts.esp32_flag_names = ["POWERED_ON"]
    board.facts.esp32_uptime_ms = 8_000
    board.facts.mic_devices = ["USB PnP Sound Device"]
    board.facts.speaker_devices = ["bcm2835 Headphones"]
    board.facts.mic_capture_ok = True
    board.facts.camera_devices = ["video0"]
    board.facts.camera_frame_ok = True
    board.facts.camera_frame_source = "real"
    board.facts.llm_enabled = True
    board.facts.llm_model = "qwen2.5vl:3b"
    board.facts.ollama_reachable = True
    board.facts.ollama_version = "0.9.4"
    board.updated_at = time.time()
    board.reevaluate()
    return board


class TestStatusBoard:
    def test_snapshot_reports_every_boot_component_without_gaps(self) -> None:
        snapshot = _board().snapshot()
        assert snapshot["protocol"] == PROTOCOL_VERSION
        assert set(snapshot["components"]) == set(COMPONENTS)
        for name, row in snapshot["components"].items():
            assert row["status"], f"{name} has no verdict"
            assert row["detail"], f"{name} has no evidence text"

    def test_unmeasured_component_is_unknown_not_ok(self) -> None:
        board = StatusBoard()
        snapshot = board.snapshot()
        assert snapshot["components"]["Sensors"]["status"] == "unknown"
        assert snapshot["face_state"] == "booting"

    def test_estop_state_drives_the_face(self) -> None:
        board = _board()
        board.robot_state = "estop"
        board.reevaluate()
        assert board.snapshot()["face_state"] == "error"

    def test_simulated_backends_label_the_face_inputs(self) -> None:
        board = _board(mode="simulation", simulated=True)
        board.reevaluate()
        snapshot = board.snapshot()
        assert snapshot["simulated"] is True
        assert snapshot["components"]["Sensors"]["status"] == "simulated"

    def test_degraded_sonar_shows_a_warning_face_not_idle(self) -> None:
        board = _board()
        board.sonar_channels["front_left"] = None
        board.reevaluate()
        assert board.snapshot()["face_state"] == "degraded"

    def test_queued_commands_survive_until_the_main_loop_drains_them(self) -> None:
        board = StatusBoard()
        board.push_command({"cmd": "estop", "source": "ui"})
        assert board.pop_commands() == [{"cmd": "estop", "source": "ui"}]
        assert board.pop_commands() == []

    def test_apply_slow_facts_merges_only_what_was_probed(self) -> None:
        board = StatusBoard()
        board.apply_slow_facts(mic_devices=["USB PnP Sound Device"])
        assert board.facts.mic_devices == ["USB PnP Sound Device"]
        assert board.facts.camera_devices == []


class TestPersonTracking:
    """The animated eyes may only follow somebody the eye system actually reported.

    Both halves are load-bearing: without the `None` the face keeps staring at a
    person who walked away, and without the expiry a greeter thread that died leaves
    the whole panel tracking an empty room forever. AGENTS.md rule 2, in pixels.
    """

    def test_a_reported_position_reaches_the_snapshot(self) -> None:
        board = _board()
        board.set_person((0.2, -0.1))
        assert board.snapshot()["person"] == [0.2, -0.1]

    def test_an_empty_room_is_published_as_none(self) -> None:
        board = _board()
        board.set_person((0.2, -0.1))
        board.set_person(None)
        assert board.snapshot()["person"] is None
        assert board.person is None

    def test_a_detection_older_than_a_few_looks_expires(self) -> None:
        board = _board()
        board.set_person((0.2, -0.1))
        board.person_at = time.time() - PERSON_STALE_S - 1.0
        assert board.snapshot()["person"] is None

    def test_the_kiosk_carries_the_position_into_the_face_clock(self) -> None:
        board = _board()
        board.set_person((-0.6, 0.2))
        view = KioskView.from_snapshot(board.snapshot(), now=time.time())
        assert view.person == (-0.6, 0.2)

    def test_a_stale_feed_drops_the_person_with_everything_else(self) -> None:
        board = _board()
        board.set_person((-0.6, 0.2))
        snapshot = board.snapshot()
        snapshot["updated_at"] = time.time() - 60.0
        assert KioskView.from_snapshot(snapshot, now=time.time()).person is None

    def test_a_malformed_position_is_nobody_rather_than_a_guess(self) -> None:
        for raw in ([0.5], "left", [1, 2, 3], None, {"x": 1}):
            snapshot = _board().snapshot()
            snapshot["person"] = raw
            view = KioskView.from_snapshot(snapshot, now=time.time())
            assert view.person is None, raw


@needs_unix
class TestStatusSocket:
    def test_client_receives_live_snapshots(self, tmp_path: Path) -> None:
        board = _board()
        path = tmp_path / "status.sock"
        server = StatusServer(board, path, interval_s=0.05).start()
        client = StatusClient(path, timeout_s=1.0)
        try:
            assert client.connect() is True
            snapshot = None
            deadline = time.monotonic() + 2.0
            while snapshot is None and time.monotonic() < deadline:
                snapshot = client.poll()
            assert snapshot is not None
            assert snapshot["robot_state"] == "ready"
            assert json.dumps(snapshot)  # must always be JSON-serialisable
        finally:
            client.close()
            server.stop()

    def test_a_live_socket_is_never_taken_over(self, tmp_path: Path) -> None:
        # Measured on the Pi: running the test suite as krptech started a second
        # runtime on the appliance's own path, unlinked it, and the touchscreen
        # spent the run watching a test process instead of the robot.
        board = _board()
        path = tmp_path / "live.sock"
        first = StatusServer(board, path, interval_s=0.05).start()
        interloper_board = StatusBoard()
        interloper_board.robot_state = "booting"
        interloper = StatusServer(interloper_board, path, interval_s=0.05)
        try:
            assert listener_alive(path) is True
            interloper.start()
            assert interloper._thread is None  # refused: it never bound

            client = StatusClient(path, timeout_s=1.0)
            try:
                assert client.connect() is True
                snapshot = None
                deadline = time.monotonic() + 2.0
                while snapshot is None and time.monotonic() < deadline:
                    snapshot = client.poll()
                assert snapshot is not None
                assert snapshot["robot_state"] == "ready"  # still the real board
            finally:
                client.close()

            interloper.stop()
            assert listener_alive(path) is True  # it must not delete what it lost
        finally:
            first.stop()

    def test_a_stale_socket_file_is_replaced(self, tmp_path: Path) -> None:
        # The other half: a leftover file from a dead run must not wedge boot.
        path = tmp_path / "stale.sock"
        path.write_text("")  # not a socket, nothing listening
        assert listener_alive(path) is False
        server = StatusServer(_board(), path, interval_s=0.05).start()
        try:
            assert server._thread is not None
            assert listener_alive(path) is True
        finally:
            server.stop()

    def test_estop_from_a_client_is_queued_never_executed_here(
        self, tmp_path: Path
    ) -> None:
        board = StatusBoard()
        executed: list[dict] = []
        path = tmp_path / "cmd.sock"
        server = StatusServer(board, path, interval_s=0.05,
                              on_command=executed.append).start()
        client = StatusClient(path, timeout_s=1.0)
        try:
            assert client.send({"cmd": "estop"}) is True
            deadline = time.monotonic() + 2.0
            while not executed and time.monotonic() < deadline:
                time.sleep(0.02)
            assert executed == [{"cmd": "estop", "source": "ui"}]
        finally:
            client.close()
            server.stop()

    def test_malformed_lines_are_ignored_not_fatal(self, tmp_path: Path) -> None:
        board = _board()
        path = tmp_path / "junk.sock"
        server = StatusServer(board, path, interval_s=0.05).start()
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            conn.connect(str(path))
            conn.settimeout(2.0)
            conn.sendall(b"not json\n\n")
            line = conn.recv(4096).split(b"\n")[0]
            assert json.loads(line.decode())["robot_state"] == "ready"
            assert server._thread is not None and server._thread.is_alive()
        finally:
            conn.close()
            server.stop()

    def test_socket_path_prefers_config_then_env_then_xdg(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("PIEBOT_STATUS_SOCKET", raising=False)
        assert resolve_socket_path(str(tmp_path / "cfg.sock")) == tmp_path / "cfg.sock"
        monkeypatch.setenv("PIEBOT_STATUS_SOCKET", str(tmp_path / "env.sock"))
        assert resolve_socket_path("") == tmp_path / "env.sock"
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
        assert resolve_socket_path("") == tmp_path / "env.sock"
        monkeypatch.delenv("PIEBOT_STATUS_SOCKET")
        assert resolve_socket_path("") == tmp_path / "shresth-status.sock"

    def test_reconnecting_clears_the_previous_link_error(
        self, tmp_path: Path
    ) -> None:
        # The kiosk wins the boot race against the robot process, so its first
        # connect always fails. If that error survived the reconnect the screen
        # would report a live feed as stale forever.
        path = tmp_path / "late.sock"
        client = StatusClient(path, timeout_s=1.0)
        assert client.connect() is False
        assert client.last_error
        server = StatusServer(_board(), path, interval_s=0.05).start()
        try:
            assert client.connect() is True
            assert client.last_error == ""
            snapshot = None
            deadline = time.monotonic() + 2.0
            while snapshot is None and time.monotonic() < deadline:
                snapshot = client.poll()
            assert snapshot is not None
            assert KioskView.from_snapshot(snapshot, client_error="").headline \
                != "STATUS STALE"
        finally:
            client.close()
            server.stop()


class TestSayCommand:
    """The panel can ask for one utterance, and only for one utterance.

    Lip-sync cannot be tested without something being said, and requiring a
    spoken question first makes every run depend on somebody standing at the
    bench. It is capped and whitelisted here because the same socket already
    carries e-stops: what arrives on it has to be provably speech-only.
    """

    def _board(self) -> StatusBoard:
        return StatusBoard()

    def _server(self, board: StatusBoard) -> StatusServer:
        return StatusServer(board, "/tmp/does-not-matter.sock")

    def test_text_is_queued_for_the_runtime_to_speak(self) -> None:
        board = self._board()
        self._server(board)._handle_line(b'{"cmd": "say", "text": "Hello there"}')
        assert board.commands == [{"cmd": "say", "text": "Hello there",
                                   "source": "ui"}]

    def test_blank_text_queues_nothing(self) -> None:
        board = self._board()
        server = self._server(board)
        for text in ("", "   ", None):
            server._handle_line(json.dumps({"cmd": "say", "text": text}).encode())
        assert board.commands == []

    def test_a_paragraph_is_cut_to_one_sentence(self) -> None:
        board = self._board()
        self._server(board)._handle_line(
            json.dumps({"cmd": "say", "text": "x" * (SAY_MAX_CHARS + 500)}).encode())
        assert len(board.commands[0]["text"]) == SAY_MAX_CHARS

    def test_say_reaches_the_voice_and_nothing_else(self) -> None:
        from types import SimpleNamespace

        from app.main import RobotRuntime

        spoken: list[str] = []

        class _Motors:
            def __getattr__(self, name: str):
                raise AssertionError(f"`say` must never touch the motors ({name})")

        runtime = SimpleNamespace(
            status_feed=SimpleNamespace(drain_commands=lambda: [
                {"cmd": "say", "text": "That is a bottle.", "source": "ui"}]),
            voice_service=SimpleNamespace(announce=spoken.append),
            registry=SimpleNamespace(motors=_Motors()),
            last_ui_action="",
        )
        RobotRuntime._handle_ui_commands(runtime)
        assert spoken == ["That is a bottle."]
        assert "bottle" in runtime.last_ui_action

    def test_a_say_with_no_voice_reports_that_instead_of_lying(self) -> None:
        from types import SimpleNamespace

        from app.main import RobotRuntime

        runtime = SimpleNamespace(
            status_feed=SimpleNamespace(drain_commands=lambda: [
                {"cmd": "say", "text": "Anything", "source": "ui"}]),
            voice_service=None,
            registry=SimpleNamespace(),
            last_ui_action="",
        )
        RobotRuntime._handle_ui_commands(runtime)
        assert "unavailable" in runtime.last_ui_action.lower()


class TestKioskView:
    def test_missing_snapshot_never_invents_ok(self) -> None:
        view = KioskView.from_snapshot(None)
        assert view.connected is False
        assert {row.status for row in view.rows} == {"unknown"}
        assert "waiting" in view.rows[0].detail

    def test_view_renders_all_eight_rows_with_evidence(self) -> None:
        view = KioskView.from_snapshot(_board().snapshot())
        assert [row.name for row in view.rows] == list(COMPONENTS)
        assert view.headline == "READY"
        assert view.banner_color == "good"

    def test_vision_only_never_presents_itself_as_fully_ready(self) -> None:
        # The rows can all be green in this mode while the drive system does not
        # exist, which is exactly the moment a bare "READY" becomes a lie.
        board = _board(mode="vision-only")
        board.motion_available = False
        board.watchdog_armed = False
        board.gate_state = "disarmed"
        board.facts.esp32_ping_ok = False
        board.facts.esp32_heartbeat_ok = False
        board.facts.esp32_flag_names = []
        board.sonar_channels = {}
        board.reevaluate()
        view = KioskView.from_snapshot(board.snapshot())

        assert view.headline == "VISION ONLY"
        assert "motors" in view.banner and "ESP32" in view.banner
        assert view.banner_color == "warn"
        rows = {row.name: row for row in view.rows}
        assert rows["ESP32"].status == "disabled"
        assert rows["Cameras"].status == "ok"

    def test_stale_feed_is_called_out_instead_of_showing_old_truth(self) -> None:
        snapshot = _board().snapshot()
        snapshot["updated_at"] = time.time() - 60.0
        view = KioskView.from_snapshot(snapshot, now=time.time())
        assert view.headline == "STATUS STALE"
        assert view.banner_color == "bad"

    def test_simulated_runs_are_banners_on_screen(self) -> None:
        view = KioskView.from_snapshot(_board(mode="simulation",
                                              simulated=True).snapshot())
        assert "SIMULATED" in view.banner
        assert view.banner_color == "warn"

    def test_text_mode_carries_the_same_verdicts_as_the_gui(self) -> None:
        snapshot = _board().snapshot()
        text = KioskView.from_snapshot(snapshot).format_text()
        for name in COMPONENTS:
            assert name in text
        assert "SHRESTH AI" in text

    def test_blind_flank_reaches_the_text_rendering(self) -> None:
        board = _board()
        board.sonar_channels = {"front_left": None, "front_center": 20.0,
                               "front_right": 20.0, "rear": 20.0}
        board.reevaluate()
        text = KioskView.from_snapshot(board.snapshot()).format_text()
        assert "degraded" in text and "front_left" in text


    def test_the_last_voice_turn_reaches_both_renderings(self) -> None:
        # The jack is the only sink on the Pi, so the screen is the only place a
        # spoken answer exists unless something is plugged in.
        board = _board()
        board.last_heard = "how many fingers"
        board.last_spoken = "Three fingers."
        snapshot = board.snapshot()
        assert snapshot["last_heard"] == "how many fingers"
        assert snapshot["last_spoken"] == "Three fingers."
        view = KioskView.from_snapshot(snapshot)
        assert (view.last_heard, view.last_spoken) == ("how many fingers",
                                                       "Three fingers.")
        text = view.format_text()
        assert "heard    how many fingers" in text
        assert "answer   Three fingers." in text

    def test_a_turn_that_got_no_answer_says_so(self) -> None:
        board = _board()
        board.last_heard = "huh"
        view = KioskView.from_snapshot(board.snapshot())
        assert view.last_spoken == ""
        assert "answer   no answer came" in view.format_text()

    def test_an_answer_without_a_question_is_not_shown_as_one(self) -> None:
        board = _board()
        board.last_spoken = "stale answer"
        view = KioskView.from_snapshot(board.snapshot())
        assert "stale answer" not in view.format_text()

    def test_a_board_with_no_voice_turn_shows_no_transcript(self) -> None:
        view = KioskView.from_snapshot(_board().snapshot())
        assert view.last_heard == "" and view.last_spoken == ""
        assert "heard    " not in view.format_text()


class TestKioskRendering:
    """`_draw` runs on the panel every frame, so a wrong attribute is a black screen.

    Skipped on a dev host without pygame; on the Pi it renders the same code the
    kiosk service runs, through SDL's dummy driver so no display is needed.
    """

    def _kiosk(self, view: KioskView, monkeypatch: pytest.MonkeyPatch) -> Any:
        monkeypatch.setenv("SDL_VIDEODRIVER", "dummy")
        pygame = pytest.importorskip("pygame")
        from app.ui.kiosk import PygameKiosk

        pygame.init()
        kiosk = PygameKiosk(client=None, width=1024, height=600, fullscreen=False)
        kiosk.screen = pygame.display.set_mode((1024, 600))
        kiosk.width, kiosk.height = kiosk.screen.get_size()
        kiosk._view = view
        return kiosk

    def _lit_pixels(self, kiosk: Any) -> int:
        """Pixels in the strip under the face - empty background sums below 120."""
        arr = kiosk.pg.surfarray.array3d(kiosk.screen)
        top = int(kiosk.height * 0.72)
        region = arr[28:int(kiosk.width * 0.44), top:top + 76]
        return int((region.sum(axis=2) > 120).sum())

    def test_a_spoken_answer_is_painted_under_the_face(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        view = KioskView.from_snapshot(_board().snapshot())
        view.last_heard = "how many fingers"
        view.last_spoken = "Three fingers."
        kiosk = self._kiosk(view, monkeypatch)
        try:
            kiosk._draw()
            with_words = self._lit_pixels(kiosk)
            view.last_heard = ""
            kiosk._draw()
            assert with_words > self._lit_pixels(kiosk)
        finally:
            kiosk.pg.display.quit()

    def test_a_turn_with_no_answer_still_paints_a_line(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        view = KioskView.from_snapshot(_board().snapshot())
        view.last_heard = "huh"
        kiosk = self._kiosk(view, monkeypatch)
        try:
            kiosk._draw()
            with_line = self._lit_pixels(kiosk)
            view.last_heard = ""
            kiosk._draw()
            assert with_line > self._lit_pixels(kiosk)
        finally:
            kiosk.pg.display.quit()

    def test_the_real_font_still_fits_beside_the_button(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Geometry is only honest if the measured text respects it too."""
        view = KioskView.from_snapshot(_board(mode="vision-only").snapshot())
        view.rows[-1].detail = ("motion disabled (vision-only): no drive system "
                                "exists, so the watchdog has nothing to watch")
        kiosk = self._kiosk(view, monkeypatch)
        try:
            font = kiosk.font(15)
            _y, text_left, band_top = row_geometry(kiosk.width, kiosk.height,
                                                   len(view.rows))[-1]
            px = row_text_px(width=kiosk.width, height=kiosk.height,
                             text_left=text_left, band_top=band_top,
                             band_bottom=band_top + font.get_height())
            text = kiosk._fit("DISABLED  " + view.rows[-1].detail, font, px)
            e_left, _t, _r, _b = estop_box(kiosk.width, kiosk.height)
            assert text.endswith("..."), "the string was made to overflow on purpose"
            assert text_left + font.size(text)[0] <= e_left
        finally:
            kiosk.pg.display.quit()


class TestKioskLayout:
    """Geometry only, so it runs on a dev host with no pygame.

    The E-STOP button is painted after the rows. Before this clamp existed the
    Safety verdict on a 1024x600 panel ran underneath it, which is the one row a
    vision-only robot most needs to make readable.
    """

    DETAIL_PX = 18      # height of the 15pt detail font actually used on the panel

    def test_every_row_that_shares_a_band_with_the_button_stops_short_of_it(self) -> None:
        width, height = 1024, 600
        e_left, e_top, _e_right, e_bottom = estop_box(width, height)
        rows = row_geometry(width, height, len(COMPONENTS))
        assert len(rows) == len(COMPONENTS)
        checked = 0
        for _name_y, text_left, band_top in rows:
            band_bottom = band_top + self.DETAIL_PX
            px = row_text_px(width=width, height=height, text_left=text_left,
                             band_top=band_top, band_bottom=band_bottom)
            assert text_left + px <= width - 58
            if band_bottom > e_top and band_top < e_bottom:
                assert text_left + px <= e_left - 8
                checked += 1
        # Without this the test would pass vacuously on a layout that moved.
        assert checked >= 2

    def test_the_bottom_row_is_the_one_the_button_used_to_cover(self) -> None:
        width, height = 1024, 600
        _e_left, e_top, _e_right, _e_bottom = estop_box(width, height)
        _name_y, text_left, band_top = row_geometry(width, height, len(COMPONENTS))[-1]
        assert band_top + self.DETAIL_PX > e_top
        assert row_text_px(width=width, height=height, text_left=text_left,
                           band_top=band_top,
                           band_bottom=band_top + self.DETAIL_PX) < width - text_left - 58

    def test_the_last_row_stays_on_the_panel(self) -> None:
        # Adding the drive row made eight verdicts, and at the pitch that was in
        # use the eighth one's detail text sat at y=629 on a 600 px panel: the
        # drive state simply did not exist on screen. Rows must end inside the
        # panel, not run past its bottom edge.
        width, height = 1024, 600
        rows = row_geometry(width, height, len(COMPONENTS))
        assert len(rows) == len(COMPONENTS)
        for name_y, text_left, band_top in rows:
            assert 0 <= name_y < band_top
            assert 0 <= text_left < width
            assert band_top + self.DETAIL_PX <= height

    def test_a_panel_with_no_room_left_still_reports_zero_not_negative(self) -> None:
        assert row_text_px(width=200, height=600, text_left=999,
                           band_top=520, band_bottom=538) == 0


class TestDriveRow:
    """The row that answers "why won't it drive itself", on the screen.

    Autonomy has two switches the operator owns - `navigation.enabled` and
    `navigation.patrol_route` - and until this row existed, a patrol that refused
    to arm left no trace on the panel: the wheels stayed still and the reason was
    only in the log. Each case below pins one of the four states a real robot can
    be in, and the two lies this row must never tell: reading an unmeasured state
    as "off", and reading a placeholder route as an armed one.
    """

    def test_an_unreported_state_is_unknown_not_switched_off(self) -> None:
        # `None` means the loop has not filled the facts in yet. Saying "autonomy
        # off" would be a claim about a switch nobody read.
        row = evaluate(PreflightFacts(motion_available=True))["Drive"]
        assert row.status == "unknown"

    def test_a_robot_with_no_drive_system_says_so_rather_than_failing_one(
        self,
    ) -> None:
        row = evaluate(PreflightFacts(motion_available=False))["Drive"]
        assert row.status == "disabled"
        assert "vision-only" in row.detail

    def test_autonomy_off_is_a_choice_not_a_fault(self) -> None:
        # `disabled` scores 0 in SEVERITY, so the banner still reads pre-flight ok
        # on a robot whose owner simply has not switched autonomy on.
        row = evaluate(PreflightFacts(motion_available=True, navigation_enabled=False,
                                      route_loaded=False, route_configured=False))["Drive"]
        assert row.status == "disabled"
        assert "autonomy off" in row.detail

    def test_autonomy_on_with_no_map_names_the_empty_switch(self) -> None:
        row = evaluate(PreflightFacts(motion_available=True, navigation_enabled=True,
                                      route_loaded=False, route_configured=False))["Drive"]
        assert row.status == "disabled"
        assert "patrol_route empty" in row.detail

    def test_only_an_operator_configured_route_arms(self) -> None:
        row = evaluate(PreflightFacts(motion_available=True, navigation_enabled=True,
                                      route_loaded=True, route_configured=True))["Drive"]
        assert row.status == "ok"
        assert row.detail == "patrol route armed"

    def test_a_running_mission_shows_on_the_armed_row(self) -> None:
        row = evaluate(PreflightFacts(motion_available=True, navigation_enabled=True,
                                      route_loaded=True, route_configured=True,
                                      mission_running=True))["Drive"]
        assert row.status == "ok"
        assert row.detail == "patrol route armed, mission running"

    def test_a_placeholder_route_loaded_on_a_real_robot_is_a_warning(self) -> None:
        # The planner's built-in coordinates are SIMULATED and were never
        # measured on a floor. If one is still loaded, something is wrong, and a
        # degraded row is the honest reading - not "armed".
        row = evaluate(PreflightFacts(motion_available=True, navigation_enabled=True,
                                      route_loaded=True, route_configured=False))["Drive"]
        assert row.status == "degraded"
        assert "will not be driven" in row.detail

    def test_the_row_never_presents_a_simulated_value_as_hardware(self) -> None:
        row = evaluate(PreflightFacts(mode="dev", simulated_backends=True,
                                      motion_available=True, navigation_enabled=True,
                                      route_loaded=True, route_configured=True))["Drive"]
        assert row.simulated is True


def test_evaluate_is_a_pure_function_of_facts() -> None:
    facts = PreflightFacts(mode="hardware-test", simulated_backends=False,
                           watchdog_armed=True, gate_state="ARMED")
    first = evaluate(facts)["Safety"].status
    facts.watchdog_armed = False
    assert evaluate(facts)["Safety"].status != first


class TestMicrophoneProbe:
    def test_uses_the_named_device_and_reports_success(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import subprocess

        from app.ui import feed as feed_mod

        seen: list[list[str]] = []

        def run(command, *args, **kwargs):
            seen.append(list(command))
            spec = command[command.index("-D") + 1]
            # The first device is the live microphone; the second is dead.
            data = b"\x01\x00" * 32000 if spec == "plughw:3,0" else b""
            return subprocess.CompletedProcess(command, 0, stdout=data, stderr=b"")

        monkeypatch.setattr(feed_mod.subprocess, "run", run)
        assert feed_mod.microphone_capture_ok(["plughw:3,0", "plughw:4,0"]) is True
        assert seen[0][seen[0].index("-D") + 1] == "plughw:3,0"

    def test_silent_or_short_buffers_fail_closed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import subprocess

        from app.ui import feed as feed_mod

        def run(command, *args, **kwargs):
            # A full-length buffer of zeros is a live device in a quiet room;
            # a truncated buffer is a device that is not really capturing.
            return subprocess.CompletedProcess(command, 0, stdout=b"\x00\x00" * 40,
                                               stderr=b"")

        monkeypatch.setattr(feed_mod.subprocess, "run", run)
        assert feed_mod.microphone_capture_ok(["plughw:3,0"]) is False

    def test_all_devices_failing_is_false(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.ui import feed as feed_mod

        def run(command, *args, **kwargs):
            raise OSError("arecord: device busy")

        monkeypatch.setattr(feed_mod.subprocess, "run", run)
        assert feed_mod.microphone_capture_ok(["plughw:3,0", "plughw:4,0"]) is False

    def test_duration_argument_is_whole_seconds(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # arecord rejects "-d 2.0" and exits 1 before it touches the device, so
        # a fractional duration reads as a dead microphone on a working board.
        import subprocess

        from app.ui import feed as feed_mod

        seen: list[list[str]] = []

        def run(command, *args, **kwargs):
            seen.append(list(command))
            return subprocess.CompletedProcess(command, 0, stdout=b"\x01\x00" * 32000,
                                               stderr=b"")

        monkeypatch.setattr(feed_mod.subprocess, "run", run)
        assert feed_mod.microphone_capture_ok(["plughw:3,0"], duration_s=2.0) is True
        assert seen[0][seen[0].index("-d") + 1].isdigit()


class _ProbeCamera:
    def __init__(self, frame: Any = None, raises: Exception | None = None) -> None:
        self._frame = frame
        self._raises = raises

    def grab(self) -> Any:
        if self._raises is not None:
            raise self._raises
        return self._frame


def _feed_with(frame: Any):
    from app.ui.feed import StatusFeed

    runtime = type("R", (), {"registry": type("G", (), {"camera": _ProbeCamera(frame),
                                                        "vision": None})()})()
    return StatusFeed._probe_camera(type("F", (), {"runtime": runtime})())


def test_the_screen_never_calls_a_stale_frame_live() -> None:
    # The backend refreshes before handing a frame over, so `stale` here means
    # the sensor stopped producing. Showing that as a live picture would lie.
    verdict = _feed_with({"ok": True, "source": "real", "stale": True,
                          "newest_frame_ms": 6000, "stale_ms": 1500,
                          "data": {"human": object()}})

    assert verdict["camera_frame_ok"] is False
    assert "6000 ms old" in verdict["camera_error"]


def test_a_fresh_real_frame_is_reported_live() -> None:
    verdict = _feed_with({"ok": True, "source": "real", "stale": False,
                          "newest_frame_ms": 120, "stale_ms": 1500,
                          "data": {"human": object()}})

    assert verdict["camera_frame_ok"] is True
    assert verdict["camera_frame_source"] == "real"


class _FakeAgent:
    """Stands in for `AIAgent`, counting how often the screen asks it to warm up."""

    def __init__(self, status: dict[str, Any], *, raises: Exception | None = None) -> None:
        self._status = dict(status)
        self._raises = raises
        self.facts_calls = 0
        self.warm_calls = 0

    def detector_facts(self) -> dict[str, Any]:
        self.facts_calls += 1
        if self._raises is not None:
            raise self._raises
        return dict(self._status)

    def warm_up_detector(self) -> dict[str, Any]:
        self.warm_calls += 1
        # A detector that already reported why it cannot run stays unable to run;
        # warming is a no-op there, not a second chance.
        if self._status.get("error"):
            return dict(self._status)
        warmed = {**self._status, "loaded": True, "warmed": True, "error": ""}
        self._status = warmed
        return dict(warmed)


def _detector_verdict(agent: Any) -> dict[str, Any]:
    from app.ui.feed import StatusFeed

    runtime = type("R", (), {"agent": agent})()
    return StatusFeed._probe_detector(type("F", (), {"runtime": runtime})())


def test_the_screen_warms_the_detector_off_the_question_path() -> None:
    # Measured on the Pi 2026-10-16: the first ONNX inference costs 4.1-4.4 s.
    # Paid on this thread it is invisible; paid inside a question it is the robot
    # going silent for four seconds after promising to look.
    agent = _FakeAgent({"enabled": True, "configured": True, "loaded": False,
                        "warmed": False, "error": ""})

    verdict = _detector_verdict(agent)

    assert agent.warm_calls == 1
    assert verdict["detector_loaded"] is True
    assert verdict["detector_enabled"] is True


def test_a_warmed_detector_is_never_warmed_again() -> None:
    agent = _FakeAgent({"enabled": True, "configured": True, "loaded": True,
                        "warmed": True, "error": ""})

    _detector_verdict(agent)

    assert agent.warm_calls == 0
    assert agent.facts_calls == 1


def test_no_agent_is_reported_as_no_fast_tiers_not_a_fault() -> None:
    verdict = _detector_verdict(None)

    assert verdict["detector_enabled"] is False
    assert verdict["detector_error"] == ""


def test_a_detector_that_cannot_run_reaches_the_screen_with_its_reason() -> None:
    agent = _FakeAgent({"enabled": True, "configured": True, "loaded": False,
                        "warmed": False, "error": "onnxruntime not importable"})

    verdict = _detector_verdict(agent)

    assert verdict["detector_loaded"] is False
    assert "onnxruntime" in verdict["detector_error"]


def test_a_failing_agent_probe_is_shown_as_a_fault_not_swallowed() -> None:
    agent = _FakeAgent({}, raises=RuntimeError("boom"))

    verdict = _detector_verdict(agent)

    assert verdict["detector_loaded"] is False
    assert "boom" in verdict["detector_error"]


class TestFaceReport:
    """The journal line the animation brief's live tests are proved by.

    Section 7 asks for blinking, gaze and lip-sync to be demonstrated, and a
    screenshot demonstrates none of them. These are the numbers the kiosk prints
    every five seconds, so what is checked here is what the log will be read for.
    """

    def _pose(self, **overrides: Any) -> Pose:
        return Pose(**{**{"gaze": (0.0, 0.0)}, **overrides})

    def test_the_line_counts_the_window_not_since_boot(self) -> None:
        line = face_report(blinks=5, doubles=1, seen_blinks=3, seen_doubles=0,
                           pose=self._pose(), speaking=False)

        assert "+2 blinks" in line
        assert "(+1 doubles)" in line
        assert "5 blinks" not in line

    def test_a_wink_is_visible_as_text(self) -> None:
        # One lid shut and one open is the failure the per-lid lag could introduce.
        # It has to be distinguishable in the journal, not only on the panel.
        line = face_report(blinks=1, doubles=0, seen_blinks=0, seen_doubles=0,
                           pose=self._pose(blink_left=1.0, blink_right=0.0),
                           speaking=False)

        assert "lids 1.00/0.00" in line

    def test_the_gaze_and_the_mouth_are_printed_with_their_signs(self) -> None:
        line = face_report(blinks=0, doubles=0, seen_blinks=0, seen_doubles=0,
                           pose=self._pose(gaze=(-0.31, 0.04), jaw=0.62),
                           speaking=True)

        assert "gaze -0.31/+0.04" in line
        assert "jaw 0.62" in line
        assert "speaking" in line

    def test_the_quiet_state_is_named(self) -> None:
        line = face_report(blinks=0, doubles=0, seen_blinks=0, seen_doubles=0,
                           pose=self._pose(), speaking=False)

        assert "quiet" in line

    def test_the_line_agrees_with_the_clock_it_is_describing(self) -> None:
        # The real contract: the numbers printed are the numbers the animation
        # clock actually produced, read off its own pose rather than retyped.
        portrait = Portrait(object())
        pose = portrait.update(1 / 30, state="idle",
                               look=(0.5, -0.25))

        line = face_report(blinks=portrait.blinks, doubles=portrait.doubles,
                           seen_blinks=0, seen_doubles=0, pose=pose,
                           speaking=False)

        assert f"gaze {pose.gaze[0]:+.2f}/{pose.gaze[1]:+.2f}" in line
        assert f"lids {pose.blink_left:.2f}/{pose.blink_right:.2f}" in line


class TestFrameLoopModel:
    """The two rules that let the face run at its own rate instead of the feed's.

    Measured on the Pi: waiting on the status socket made every frame 500 ms, and
    a clock advanced by one nominal tick per frame then blinked at a fifteenth of
    real speed. These are the functions the render loop uses to stop that.
    """

    def test_a_frame_with_nothing_new_keeps_the_snapshot_it_already_had(self) -> None:
        live = {"robot_state": "ready", "ts": 100.0}

        assert newest_snapshot(live, None) is live
        assert newest_snapshot(live, {"robot_state": "thinking"})["robot_state"] \
            == "thinking"

    def test_no_snapshot_yet_is_still_reported_as_none(self) -> None:
        # The boot case has to stay distinguishable: nothing received yet is what
        # the screen is allowed to call "waiting for the robot process".
        assert newest_snapshot(None, None) is None

    def test_the_clock_advances_by_the_time_the_frame_actually_took(self) -> None:
        assert animation_dt_s(1 / 30) == pytest.approx(1 / 30)
        assert animation_dt_s(1 / 6) == pytest.approx(1 / 6)

    def test_a_stall_is_not_paid_out_as_a_long_frame(self) -> None:
        # A half-second hiccup must not drive the face through the blinks it
        # missed; the clock stops at one deliberate maximum and no further.
        assert animation_dt_s(5.0) == ANIMATION_DT_MAX_S
        assert animation_dt_s(-1.0) == 0.0


@needs_unix
class TestPollWithoutWaiting:
    def test_an_empty_socket_does_not_hold_the_frame(self, tmp_path: Path) -> None:
        board = _board()
        path = tmp_path / "nonblocking.sock"
        server = StatusServer(board, path, interval_s=10.0).start()
        client = StatusClient(path, timeout_s=3.0)
        try:
            assert client.connect() is True
            started = time.perf_counter()
            client.poll(0.0)
            waited = time.perf_counter() - started

            assert waited < 0.2, f"poll(0.0) blocked the frame for {waited:.3f} s"
            assert client.last_error == ""
        finally:
            client.close()
            server.stop()

    def test_a_push_still_arrives_without_being_waited_for(self, tmp_path: Path) -> None:
        board = _board()
        path = tmp_path / "pushed.sock"
        server = StatusServer(board, path, interval_s=0.05).start()
        client = StatusClient(path, timeout_s=3.0)
        try:
            snapshot = None
            deadline = time.monotonic() + 2.0
            while snapshot is None and time.monotonic() < deadline:
                snapshot = client.poll(0.0)
                time.sleep(0.02)
            assert snapshot is not None
            assert snapshot["robot_state"] == "ready"
        finally:
            client.close()
            server.stop()

    def test_the_e_stop_still_goes_out_after_a_frame_that_read_nothing(
        self, tmp_path: Path
    ) -> None:
        # The render loop deliberately leaves the socket non-blocking. A send that
        # then failed would be a screen that cannot stop the motors, so the client
        # puts the blocking mode back before it writes.
        commands: list[dict[str, Any]] = []
        board = _board()
        path = tmp_path / "estop-after-drain.sock"
        server = StatusServer(board, path, interval_s=10.0,
                              on_command=commands.append).start()
        client = StatusClient(path, timeout_s=1.0)
        try:
            assert client.connect() is True
            client.poll(0.0)
            assert client.send({"cmd": "estop"}) is True
            deadline = time.monotonic() + 2.0
            while not commands and time.monotonic() < deadline:
                time.sleep(0.02)
            assert commands and commands[0]["cmd"] == "estop"
        finally:
            client.close()
            server.stop()
