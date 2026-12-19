"""Learned objects: when a name he gave the robot may be spoken again.

`app.perception/vision/learned.py` answers a different question from the
detector. The detector has 80 fixed class slots and can only ever say one of
them (docs/VISION_BENCH.md part J), so the honest route for `box`, `lock`, `pen`
is to enrol a photograph of THIS thing under the name he gave it and match later
looks against it with local features. These tests pin the one property that
makes that safe to speak: a name may only be reported when enough of the
region's OWN keypoints agree with the enrolled crop, and a region with nothing in
it must produce silence rather than a name.

SIMULATED / UNVERIFIED (AGENTS.md rule 2): every frame in this file is drawn by
numpy and OpenCV on a dev host. No number here is a bench measurement, and none
of them may be quoted as proof that the feature can name a real object - that
proof is the on-board silence test in `scripts/learn_objects.py`, which is why
`vision.learned_objects.enabled` stays false until it has been run. What these
tests CAN pin is the arithmetic that test depends on: the same code path must
return exact zero for a frame with no keypoints, must refuse untrustworthy
enrolments instead of trusting them, and must keep one filename and one identity
per object.

The matcher itself is never mocked: an assertion about agreement counts is only
worth anything if the real ORB extractor and the real Hamming matcher produced
it. Where a number could plausibly be re-tuned on the bench (the threshold, the
keypoint floors, the crop fractions) the tests assert the RELATION between the
present and absent scores, not the absolute value, so tuning the tunables does
not silently retire the safety property.
"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from app.perception.vision.learned import (
    DEFAULT_REGIONS,
    LearnedMatch,
    LearnedObjects,
    _Template,
    centre_region,
    crop_region,
    identity,
    load_learned,
    slug,
)

# The bench's own frame size, so a look here costs what a look there costs.
FRAME_SHAPE = (480, 640)
GREY = 128


def object_frame(seed: int, *, shift: int = 0) -> np.ndarray:
    """A synthetic "thing on the bench": one fixed, heavily textured centre.

    Deterministic per seed (a failure must be reproducible), and everything
    happens inside the middle half of the view because that is where
    `centre_region(0.5)` looks and where a held-up object actually is. The
    surround is flat, so a region that drifts off the object loses its evidence
    instead of finding it in the wall.

    The dense core is drawn inside the middle tenth as well: a look is tested at
    every shipped region, and a fixture that only had texture at 0.5 would make
    the 0.3 crop's silence a fact about the drawing rather than about the
    matcher.
    """
    rng = np.random.default_rng(seed)
    height, width = FRAME_SHAPE
    image = np.full((height, width, 3), 118, dtype=np.uint8)
    for _ in range(25):
        left = int(rng.integers(170, 400))
        top = int(rng.integers(130, 310))
        corner = (left + int(rng.integers(12, 60)), top + int(rng.integers(12, 60)))
        colour = tuple(int(value) for value in rng.integers(0, 256, 3))
        cv2.rectangle(image, (left, top), corner, colour, -1)
    for _ in range(15):
        centre = (int(rng.integers(180, 400)), int(rng.integers(140, 300)))
        colour = tuple(int(value) for value in rng.integers(0, 256, 3))
        cv2.circle(image, centre, int(rng.integers(5, 20)), colour, 2)
    for _ in range(40):
        left = int(rng.integers(250, 370))
        top = int(rng.integers(200, 270))
        colour = tuple(int(value) for value in rng.integers(0, 256, 3))
        cv2.rectangle(image, (left, top), (left + 7, top + 7), colour, -1)
    return np.roll(image, shift, axis=1)


def flat_grey() -> np.ndarray:
    """The frame an empty bench and a covered lens both produce: no texture."""
    return np.full((*FRAME_SHAPE, 3), GREY, dtype=np.uint8)


def unrelated_texture(seed: int) -> np.ndarray:
    """Noise: a region full of keypoints that has nothing to do with any object.

    This is the case a fraction-only matcher is weak on - there is plenty of
    texture to count, so the denominator is honest and only the agreement is not.
    """
    rng = np.random.default_rng(seed)
    return rng.integers(0, 256, (*FRAME_SHAPE, 3), dtype=np.uint8)


def enrolled(tmp_path: Path, name: str = "My Water Bottle", *, seed: int = 11,
             looks: int = 1, options: dict | None = None) -> LearnedObjects:
    """A registry holding `looks` photographs of one named object, loaded."""
    registry = LearnedObjects(tmp_path / "objects_live", **(options or {}))
    for index in range(looks):
        registry.enrol(object_frame(seed, shift=index * 2), name, centre_region(0.5))
    registry.load()
    return registry


def learned_config(**overrides) -> SimpleNamespace:
    """Just enough of `VisionConfig` for `load_learned`, without a config file.

    The real class is pydantic and imports cheaply, so `TestTheConfigSwitch`
    also runs against it; this one exists so a test can point the feature at a
    `tmp_path` folder without editing the shipped config on disk.
    """
    values = {"enabled": True, "directory": "", "threshold": 0.35, "orb_count": 400,
              "min_keypoints": 40, "min_agreements": 40, "regions": [0.5, 0.3]}
    values.update(overrides)
    return SimpleNamespace(learned_objects=SimpleNamespace(**values))


# -- a name needs evidence, and only evidence -------------------------------- #

class TestANameNeedsEvidence:
    """The whole feature is gated on this: agreement, or silence.

    Every wide-vocabulary route tried on this board (YOLO-World, MobileCLIP) died
    because it produced a confident-sounding answer for pixels that contained
    nothing. A learned name is only safe if it cannot survive the absence of the
    thing it names, and these are the four cases that say so.
    """

    def test_a_look_at_the_enrolled_object_is_a_confident_match(self, tmp_path) -> None:
        registry = enrolled(tmp_path, looks=3)
        assert registry.ready is True

        match = registry.best(object_frame(11), budget_s=5.0)

        assert match is not None
        assert match.name == "my_water_bottle"
        # `confident` is the only gate a caller may speak through, so the test
        # goes through it rather than comparing to a hand-picked number.
        assert match.confident is True
        # A deliberate floor of 0.5, not the measured 0.8: the relation that
        # matters is "a look at the thing scores far higher than a look at
        # nothing", and this keeps that true if ORB's own count moves.
        assert match.score >= 0.5
        assert match.agreements >= registry.min_agreements
        # The crop was pointed at the centre of the view, which is the region the
        # object was enrolled from; a different region is a different claim.
        assert match.region == centre_region(0.5)

    def test_a_flat_grey_view_is_not_evidence_for_any_name(self, tmp_path) -> None:
        """THE important test in the file: a region with no keypoints cannot be
        evidence for a name, so it must not be able to carry one.

        `best()` answers `None`. It used to hand back a truthy match scored
        0.0/0/0, which was inert only because `confident` gated on both bars - and
        a truthy zero is a trap for any caller that writes `if registry.best(f)`,
        which would then speak a name for a blank bench. Both halves stay pinned:
        the numbers say nothing was found, and the gate says nothing may be said.
        """
        registry = enrolled(tmp_path, looks=3)

        match = registry.best(flat_grey(), budget_s=5.0)

        assert registry.stats()["ready"] is True, "the silence is not an empty folder"
        assert match is None
        # The same statement at the level the tier reads it: no name, no evidence.
        assert registry.score(crop_region(flat_grey(), centre_region(0.5)),
                              registry._templates[0]) == (0.0, 0, 0)

    @pytest.mark.parametrize("absent_frame", [
        lambda: unrelated_texture(7),
        lambda: unrelated_texture(1),
        lambda: object_frame(99),          # a different object, never enrolled
    ])
    def test_textured_pixels_the_robot_was_never_shown_stay_below_the_bar(
        self, tmp_path, absent_frame
    ) -> None:
        # Unenrolled texture that still yields hundreds of keypoints is what the
        # bench clutter produced on the board (a phantom `oven` at 0.71 from a
        # desk with nothing on it). A keypoint floor alone does not stop that;
        # this asserts the matcher itself refuses it.
        registry = enrolled(tmp_path, looks=3)
        present = registry.best(object_frame(11), budget_s=5.0)

        match = registry.best(absent_frame(), budget_s=5.0)

        # Either nothing agreed at all, or it agreed too little to be a name.
        assert match is None or (match.confident is False
                                 and match.score < registry.threshold
                                 and match.agreements < registry.min_agreements)
        # Relation, not absolute: the enrolled thing must dominate any look that
        # is not it, by more than a rounding error.
        assert (match.score if match is not None else 0.0) * 10.0 < present.score

    def test_nothing_enrolled_is_none_rather_than_a_zero_score_name(
        self, tmp_path
    ) -> None:
        # `None` means "I have nothing to compare this with", and only that. A
        # caller must be able to tell an unarmed registry from an empty bench.
        empty = LearnedObjects(tmp_path / "objects_live")
        assert empty.load()["ready"] is False

        assert empty.best(object_frame(11)) is None
        assert empty.ready is False
        assert empty.stats()["ready"] is False

    def test_a_folder_that_does_not_exist_is_none_too(self, tmp_path) -> None:
        registry = LearnedObjects(tmp_path / "never-created")

        stats = registry.load()

        assert registry.best(object_frame(11)) is None
        assert stats["ready"] is False
        assert "no enrolment folder" in stats["load_error"]

    def test_a_high_fraction_of_a_handful_of_keypoints_is_still_not_a_name(self) -> None:
        # The rule the second bar exists for: three keypoints that agree score
        # 1.000 and would outrank a real look at 0.34. A fraction of almost
        # nothing is not evidence for speaking a name out loud.
        thin = LearnedMatch(name="pen", score=0.99, region=centre_region(0.5),
                            templates=3, keypoints=3, elapsed_ms=12.0, threshold=0.35,
                            agreements=3, min_agreements=40)
        assert thin.score >= thin.threshold
        assert thin.confident is False

        # And the same numbers with the agreement count behind the bar: confident.
        real = LearnedMatch(name="pen", score=0.40, region=centre_region(0.5),
                            templates=300, keypoints=300, elapsed_ms=12.0,
                            threshold=0.35, agreements=120, min_agreements=40)
        assert real.confident is True
        # The journal record has to carry the evidence, not just the verdict.
        assert real.as_dict()["agreements"] == 120
        assert real.as_dict()["confident"] is True

    def test_a_template_below_the_keypoint_floor_can_never_agree(
        self, tmp_path
    ) -> None:
        # The mirror of the query rule, asserted on the real class: a thin
        # ENROLMENT is refused even by a rich query, so he cannot smuggle a
        # three-blob photograph into the registry and get a name out of it.
        registry = enrolled(tmp_path, looks=1)
        thin = _Template(name="rubbish", file="rubbish_1.jpg", keypoints=(),
                         descriptors=np.zeros((3, 32), dtype=np.uint8))

        score, keypoints, agreements = registry.score(
            crop_region(object_frame(11), centre_region(0.5)), thin)

        assert keypoints >= registry.min_keypoints
        assert score == 0.0
        assert agreements == 0


# -- the name lives in the filename ----------------------------------------- #

class TestIdentityComesFromTheFilename:
    """One object, one name, several looks - and never two names for one file.

    The face registry set this convention and the object registry has to keep it:
    the trailing number is which look it is, not part of what the thing is
    called. Getting this wrong is how five photographs of one bottle become five
    half-names the robot cannot tell apart.
    """

    @pytest.mark.parametrize(("spoken", "stem"), [
        ("My Water Bottle!", "my_water_bottle"),
        ("  pen  ", "pen"),
        ("Charger Cable", "charger_cable"),
        ("LOCK (big)", "lock_big"),
        ("Bottle 2", "bottle_2"),
    ])
    def test_a_spoken_name_becomes_a_file_stem(self, spoken: str, stem: str) -> None:
        assert slug(spoken) == stem

    @pytest.mark.parametrize(("filename", "name"), [
        ("my_water_bottle_2.jpg", "my_water_bottle"),
        ("pen_03.png", "pen"),
        ("bottle.jpg", "bottle"),
        ("aman_sir_1.jpg", "aman_sir"),
        ("_2.jpg", "2"),          # the fallback, so the file cannot vanish silently
    ])
    def test_the_trailing_number_is_a_look_index_not_a_name(
        self, filename: str, name: str
    ) -> None:
        assert identity(Path(filename)) == name

    def test_five_crops_are_one_object_with_five_templates(self, tmp_path) -> None:
        registry = enrolled(tmp_path, "My Water Bottle", looks=5)

        stats = registry.stats()

        assert stats["names"] == ["my_water_bottle"], "five files, not five objects"
        assert stats["templates"] == 5
        assert stats["files"] == 5
        # And all five look indices survived as distinct files.
        written = sorted(p.name for p in registry.directory.glob("*"))
        assert written == [f"my_water_bottle_{index}.jpg" for index in range(1, 6)]

    def test_a_match_reports_the_templates_behind_the_name_not_a_keypoint_count(
        self, tmp_path
    ) -> None:
        # Journal evidence has to be readable: `templates` used to carry
        # `len(descriptors)` (the winning crop's keypoint count, ~300) instead of
        # the number of photographs behind the name, so a report that said
        # "matched on 317 templates" was simply false.
        registry = enrolled(tmp_path, "my bottle", looks=3)

        match = registry.best(object_frame(11), budget_s=5.0)

        assert match is not None and match.templates == 3

    def test_the_per_name_cap_limits_looks_not_names(self, tmp_path) -> None:
        # The cap is a budget rule (~78 ms of ORB per template inside a 2.5 s
        # tier), so it must hold per name: five looks at one pen is four too many,
        # and five different objects must all survive.
        registry = enrolled(tmp_path, "my bottle", looks=5,
                            options={"max_templates_per_name": 2})
        assert registry.stats()["templates"] == 2
        assert registry.stats()["skipped"] == 3

        for seed, name in ((99, "other pen"), (173, "third thing")):
            registry.enrol(object_frame(seed), name, centre_region(0.5))
        registry.load()

        assert len(registry.stats()["names"]) == 3
        # Two capped looks for the bottle plus one each for the two new objects:
        # the cap trimmed a repeat, never a name.
        assert registry.stats()["templates"] == 4

    def test_enrolment_never_overwrites_a_look_he_already_gave(self, tmp_path) -> None:
        # Losing an enrolment silently is the worst failure here: the folder is
        # the only record of what he named, and a registry that quietly dropped
        # the first look would report a trained object that is not in it.
        registry = enrolled(tmp_path, "my bottle", looks=1)
        first_path = registry.directory / "my_bottle_1.jpg"
        first_bytes = first_path.read_bytes()

        second = registry.enrol(object_frame(11, shift=6), "my bottle", centre_region(0.5))

        assert second["index"] == 2
        assert Path(second["file"]).name == "my_bottle_2.jpg"
        assert first_path.read_bytes() == first_bytes, "the first look is untouched"

        third = registry.enrol(object_frame(11, shift=12), "my bottle", centre_region(0.5))
        assert third["index"] == 3
        assert third["name"] == second["name"] == "my_bottle"
        # A second look is a NEW photograph, not a copy of the first one.
        assert (registry.directory / "my_bottle_2.jpg").read_bytes() != first_bytes
        assert registry.load()["templates"] == 3

    @pytest.mark.parametrize("unspeakable", ["!!!", "   ", "...", "—"])
    def test_a_name_with_nothing_letters_or_digits_in_it_is_refused(
        self, tmp_path, unspeakable: str
    ) -> None:
        # A crop written as `_1.jpg` would belong to no object at all, so
        # enrolment refuses instead of filing an anonymous photograph he can
        # never name, delete by name, or audit.
        registry = LearnedObjects(tmp_path / "objects_live")
        with pytest.raises(ValueError, match="no letters or digits"):
            registry.enrol(object_frame(11), unspeakable, centre_region(0.5))
        # Refused means refused: nothing was filed, so the folder cannot fill up
        # with photographs no name can ever point at.
        assert not (tmp_path / "objects_live").exists()


# -- a template that cannot be trusted must be refused ----------------------- #

class TestATemplateThatCannotBeTrustedIsRefused:
    """Bad enrolments are counted out loud, never quietly accepted.

    The folder is written by a human at a bench with a camera, so half-read JPEGs
    and blank frames are expected input, not exceptional input. The rule is that
    they may not become evidence for a name - and the operator has to be told how
    many were dropped, because a registry of one is not a registry of four.
    """

    def test_an_unreadable_crop_is_skipped_and_counted(self, tmp_path) -> None:
        registry = enrolled(tmp_path, "my bottle", looks=1)
        (registry.directory / "my_bottle_2.jpg").write_bytes(b"not a jpeg at all")

        stats = registry.load()

        assert stats["files"] == 2
        assert stats["skipped"] == 1
        assert stats["templates"] == 1
        assert stats["ready"] is True, "one good crop is still a usable registry"

    def test_a_blank_enrolment_is_refused_for_the_same_reason_the_query_gives(
        self, tmp_path
    ) -> None:
        registry = enrolled(tmp_path, "my bottle", looks=1)
        cv2.imwrite(str(registry.directory / "flat_1.png"), flat_grey()[:300, :320])

        stats = registry.load()

        assert stats["skipped"] == 1
        assert "flat" not in stats["names"]

    def test_a_folder_of_only_untrustworthy_crops_says_so(self, tmp_path) -> None:
        directory = tmp_path / "objects_live"
        directory.mkdir()
        cv2.imwrite(str(directory / "flat_1.png"), flat_grey()[:300, :320])
        (directory / "broken_1.jpg").write_bytes(b"\x00\x01\x02")
        registry = LearnedObjects(directory)

        stats = registry.load()

        assert stats["ready"] is False
        assert stats["templates"] == 0
        assert stats["skipped"] == 2
        # A non-empty folder that produced nothing must not read as an empty
        # folder: the operator needs to know the crops were rejected, not absent.
        assert "none with enough texture" in stats["load_error"]
        assert registry.best(object_frame(11)) is None

    def test_a_good_folder_clears_the_previous_load_error(self, tmp_path) -> None:
        directory = tmp_path / "objects_live"
        registry = LearnedObjects(directory)
        assert registry.load()["load_error"].startswith("no enrolment folder")

        registry.enrol(object_frame(11), "my bottle", centre_region(0.5))
        stats = registry.load()

        assert stats["load_error"] == ""
        assert stats["ready"] is True

    def test_a_reload_replaces_templates_instead_of_doubling_them(self, tmp_path) -> None:
        # He edits the folder and restarts; a second `load()` on the same
        # registry must not leave the deleted crop in memory, because the robot
        # would then speak a name for a photograph it removed on purpose.
        registry = enrolled(tmp_path, "my bottle", looks=3)
        assert registry.load()["templates"] == 3

        (registry.directory / "my_bottle_1.jpg").unlink()

        stats = registry.load()
        assert stats["templates"] == 2
        assert stats["files"] == 2


# -- the fast tier's deadline is a real constraint --------------------------- #

class TestTheBudgetIsReal:
    """A 2.5 s tier, a detector that already eats 0.8-1.6 s of it.

    The learned pass is a guest in somebody else's deadline (`tiers.py` hands it
    the leftover, ~0.45 s), so it must bound itself, report what it spent, and
    never be the reason an answer is late.
    """

    def test_a_look_on_a_640x480_frame_reports_its_cost_and_obeys_the_tier(
        self, tmp_path
    ) -> None:
        registry = enrolled(tmp_path, "my bottle", looks=5)
        frame = object_frame(11)

        started = time.perf_counter()
        match = registry.best(frame, budget_s=0.45)
        wall_ms = (time.perf_counter() - started) * 1000.0

        assert match is not None
        assert isinstance(match.elapsed_ms, float)
        assert 0.0 <= match.elapsed_ms <= wall_ms, "the report cannot beat the clock"
        # A generous multiple of the board's own measured cost (~78 ms per ORB
        # extraction, two crops, five templates) and still well under the 2.5 s
        # promise the tier makes out loud.
        assert wall_ms < 2500.0

    def test_an_absurd_budget_returns_an_answer_instead_of_raising(
        self, tmp_path
    ) -> None:
        # The tier can hand over a budget so small the first template has already
        # spent it. The answer then is a partial look or nothing, never an
        # exception in the middle of a spoken question.
        registry = enrolled(tmp_path, "my bottle", looks=5)
        frame = object_frame(11)

        match = registry.best(frame, budget_s=0.0001)

        assert match is None or isinstance(match, LearnedMatch)

    def test_a_smaller_budget_never_claims_more_agreement_than_a_bigger_one(
        self, tmp_path
    ) -> None:
        # If a truncated look could score HIGHER than a complete one, the answer
        # would depend on how busy the board happened to be - and the confidence
        # would be an artefact of timing. It may only ever be an underclaim.
        registry = enrolled(tmp_path, "my bottle", looks=5)
        frame = object_frame(11)

        cut = registry.best(frame, budget_s=0.0)
        full = registry.best(frame, budget_s=5.0)

        assert full is not None and full.confident is True
        assert (cut.agreements if cut is not None else 0) <= full.agreements

    def test_the_shipped_region_list_is_the_two_crops_the_budget_allows(
        self, tmp_path
    ) -> None:
        # "Two, not six" is a budget statement, not a tuning preference; a third
        # crop would triple the cost inside a tier that has ~0.45 s to spare.
        assert len(DEFAULT_REGIONS) <= 3
        assert all(0.0 < fraction <= 0.98 for fraction in DEFAULT_REGIONS)
        registry = enrolled(tmp_path, "my bottle", looks=1)
        assert registry.regions == DEFAULT_REGIONS

        for fraction in DEFAULT_REGIONS:
            assert registry.score(crop_region(object_frame(11), centre_region(fraction)),
                                  registry._templates[0])[1] >= registry.min_keypoints


# -- the silence test's arithmetic ------------------------------------------- #

class TestTheSilenceAudit:
    """`audit()` is what the enrolment script reports its verdict from.

    It answers "for each thing he named, how close did any of these frames get?"
    On frames that provably do not contain the object, the only acceptable answer
    is zero. That number, measured on the bench, is what gates the feature; this
    pins the maths that produces it.
    """

    def test_flat_grey_frames_are_exactly_silent_for_every_enrolled_name(
        self, tmp_path
    ) -> None:
        registry = enrolled(tmp_path, "my bottle", looks=3)
        registry.enrol(object_frame(99), "other pen", centre_region(0.5))
        registry.load()

        report = registry.audit([flat_grey(), flat_grey(), flat_grey()])

        # A blank bench is not a low score, it is no score: no name appears in
        # the report at all, which is the strongest thing the silence test can
        # say, and the enrolment script reads an absent name as 0.0.
        assert report["per_name_max"] == {}
        assert report["per_name_agreements"] == {}
        assert report["looks"] == 3
        assert report["keypoints"] == 0
        assert isinstance(report["elapsed_ms"], float)
        assert report["threshold"] == registry.threshold

    def test_the_object_scores_higher_than_the_bench_without_it(self, tmp_path) -> None:
        # The separation band `scripts/learn_objects.py` computes: present minus
        # the worst absent look. Asserted as a relation so re-tuning the ORB
        # count cannot retire it.
        registry = enrolled(tmp_path, "my bottle", looks=3)

        present = registry.audit([object_frame(11)])
        absent = registry.audit([flat_grey(), unrelated_texture(7), object_frame(99)])

        assert present["per_name_max"]["my_bottle"] > absent["per_name_max"].get(
            "my_bottle", 0.0)
        assert present["per_name_agreements"]["my_bottle"] > 0
        assert absent["per_name_agreements"].get("my_bottle", 0) < registry.min_agreements

    def test_each_enrolled_name_is_judged_on_its_own_terms(self, tmp_path) -> None:
        # Two objects in one folder is the case the operator actually ends up
        # with. A frame showing one of them must not read as agreement for the
        # other, or the robot has one appearance and two names for it.
        registry = enrolled(tmp_path, "my bottle", looks=2)
        registry.enrol(object_frame(99), "other pen", centre_region(0.5))
        registry.load()

        pen = registry.best(object_frame(99), budget_s=5.0)

        assert pen is not None
        assert pen.name == "other_pen"
        assert pen.confident is True

    def test_no_looks_is_a_zero_look_audit_not_an_error(self, tmp_path) -> None:
        # The script calls this with whatever frames it managed to grab; an empty
        # list must report "I looked at nothing", never a confident verdict.
        registry = enrolled(tmp_path, "my bottle", looks=1)

        report = registry.audit([])

        assert report["per_name_max"] == {}
        assert report["per_name_agreements"] == {}
        assert report["looks"] == 0
        assert report["keypoints"] == 0
        assert report["threshold"] == registry.threshold


# -- the switch, and what it must not do ------------------------------------- #

class TestTheConfigSwitch:
    """`vision.learned_objects` off must mean no work, no folder, no claim."""

    def test_disabled_is_none_before_it_touches_the_filesystem(self, tmp_path) -> None:
        assert load_learned(learned_config(enabled=False,
                                           directory=str(tmp_path / "absent"))) is None

    def test_a_config_without_the_section_at_all_is_none(self) -> None:
        # The tier reads whatever object it was handed; a missing section is "not
        # a feature I have", not a crash mid-answer.
        assert load_learned(SimpleNamespace()) is None

    def test_enabled_loads_the_folder_the_config_names(self, tmp_path) -> None:
        directory = tmp_path / "objects_live"
        registry = LearnedObjects(directory)
        registry.enrol(object_frame(11), "My Water Bottle", centre_region(0.5))

        loaded = load_learned(learned_config(directory=str(directory), threshold=0.41,
                                             orb_count=300, min_keypoints=60,
                                             min_agreements=50, regions=[0.7]))

        assert loaded is not None
        assert loaded.ready is True
        assert loaded.stats()["names"] == ["my_water_bottle"]
        # The settings reach the matcher instead of being decoration.
        assert loaded.threshold == pytest.approx(0.41)
        assert loaded.min_keypoints == 60
        assert loaded.min_agreements == 50
        assert loaded.regions == (0.7,)

    def test_enabled_with_no_folder_is_a_quiet_registry(self, tmp_path) -> None:
        loaded = load_learned(learned_config(directory=str(tmp_path / "nothing-here")))

        assert loaded is not None
        assert loaded.ready is False
        assert loaded.best(object_frame(11)) is None, "the tier keeps the detector"

    def test_the_shipped_learned_defaults_are_off_and_conservative(self) -> None:
        # Asserted on the model, not `load_robot_config()`: the file on disk
        # belongs to whichever bench is running the suite, and an operator who
        # turned the feature on must not read as a failed test.
        from app.config.models import LearnedObjectConfig, VisionConfig

        default = LearnedObjectConfig()
        assert default.enabled is False
        assert VisionConfig().learned_objects.enabled is False
        # Enrolments the robot took itself, in the repo, never a download.
        assert default.directory == "objects_live"
        assert 0.0 < default.threshold < 1.0
        # The two floors the safety of a spoken name rests on, mirrored in the
        # module so config and code cannot disagree about what "enough" means.
        assert default.min_keypoints >= 40
        assert default.min_agreements >= 40
        assert default.min_keypoints == LearnedObjects(Path("x")).min_keypoints
        assert default.min_agreements == LearnedObjects(Path("x")).min_agreements
        assert len(default.regions) <= 3


# -- regions are pixels the eye was actually pointed at ---------------------- #

class TestRegions:
    """The crop helpers are shared by enrolment and lookup, so they must agree.

    A region that clamps differently on the two sides means he enrolled one patch
    and the robot compares another, which is a silent mismatch no score can show.
    """

    def test_a_centre_region_is_a_normalised_box_inside_the_view(self) -> None:
        for fraction in (0.3, 0.5, 0.9):
            x_min, y_min, x_max, y_max = centre_region(fraction)
            assert 0.0 <= x_min < x_max <= 1.0
            assert 0.0 <= y_min < y_max <= 1.0
            # Centred, so "in the middle of my view" means the same in both
            # cameras; the symmetric box is what makes that checkable.
            assert x_min == pytest.approx(1.0 - x_max)
            assert y_min == pytest.approx(1.0 - y_max)

    def test_the_whole_frame_is_the_whole_frame(self) -> None:
        frame = object_frame(11)
        assert crop_region(frame, (0.0, 0.0, 1.0, 1.0)).shape == frame.shape

    def test_a_region_off_the_edge_is_clamped_not_crashing(self) -> None:
        # A half-seen object at the frame edge is the normal case on the narrow
        # USB eye; a look must degrade to a smaller crop, never to an exception
        # the tier would have to swallow.
        tiny = np.zeros((10, 10, 3), dtype=np.uint8)
        crop = crop_region(tiny, (0.9, 0.9, 1.9, 1.9))
        assert crop.size > 0
        assert crop.shape[0] >= 1 and crop.shape[1] >= 1

    def test_enrolment_and_lookup_use_the_same_box(self, tmp_path) -> None:
        # The point of sharing `centre_region`: the crop he named is the crop the
        # robot compares, byte for byte at the same coordinates.
        registry = enrolled(tmp_path, "my bottle", looks=1)
        saved = cv2.imread(str(registry.directory / "my_bottle_1.jpg"))
        expected = crop_region(object_frame(11), centre_region(0.5))
        assert saved.shape == expected.shape
        assert registry.best(object_frame(11), budget_s=5.0).region == centre_region(0.5)
