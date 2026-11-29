"""The pass/fail rule of a build, without SolidWorks anywhere near it."""

from types import SimpleNamespace

import pytest

from swforge import parts
from swforge.generate import (
    BBOX_SLACK_MM,
    AssemblyResult,
    BuildResult,
    _bbox_errors,
    build_assembly,
    generate,
)
from swforge.session import SwError
from swforge.spec import PartSpec
from swforge.stack import AssemblySpec, Placement


def make_spec(tolerance=0.01, kind="washer", name="washer_M8"):
    return SimpleNamespace(tolerance=tolerance, kind=kind, name=name)


def make_result(**overrides):
    base = dict(
        spec=make_spec(),
        expected=SimpleNamespace(volume_mm3=1000.0),
        measured_volume_mm3=1000.0,
        measured_bbox_mm=(20.0, 20.0, 2.0),
        volume_error=0.0,
        bbox_errors={"x": 0.0, "y": 0.0, "z": 0.0},
        files={},
        notes=[],
    )
    base.update(overrides)
    return BuildResult(**base)


def test_a_body_without_a_measurement_is_an_error_on_every_axis():
    errors = _bbox_errors((20.0, 20.0, 2.0), None)
    assert errors == {"x": float("inf"), "y": float("inf"), "z": float("inf")}, (
        "a part that produced no body must fail, not slip through as zero error"
    )


def test_the_slack_is_forgiven_but_nothing_beyond_it():
    assert BBOX_SLACK_MM == 0.05
    errors = _bbox_errors((20.0, 20.0, 2.0), (20.04, 20.06, 2.0))
    assert errors["x"] == 0.0, "4 hundredths of a millimetre is tessellation noise"
    assert errors["y"] == pytest.approx(0.01), (
        "the slack is subtracted once, not compounded: 20.06 - 20 - 0.05"
    )
    assert errors["z"] == 0.0


def test_a_volume_inside_tolerance_passes_and_reports_numbers():
    result = make_result(volume_error=0.009)
    assert result.ok
    summary = result.summary()
    assert summary.startswith("[PASS] washer/washer_M8: volume 1000.0 mm3")
    assert "err 0.900%" in summary


def test_a_volume_outside_tolerance_fails():
    assert not make_result(volume_error=0.02).ok
    assert make_result(volume_error=0.02).summary().startswith("[FAIL]")


def test_a_bbox_error_fails_even_when_the_volume_matches():
    result = make_result(bbox_errors={"x": 0.0, "y": 1e-6 + 1e-9, "z": 0.0})
    assert not result.ok, (
        "a bolt with the right volume in the wrong place is still wrong"
    )


def test_a_failed_build_says_so_when_there_is_no_body():
    result = make_result(
        measured_bbox_mm=None,
        bbox_errors={"x": float("inf"), "y": float("inf"), "z": float("inf")},
    )
    assert not result.ok
    assert result.summary().endswith("bbox no body"), (
        "a blank bbox field reads like a formatting bug, not like a missing body"
    )


def test_an_assembly_summary_counts_its_mates():
    result = AssemblyResult(
        spec=make_spec(kind="l_bracket", name="bracket"),
        expected=SimpleNamespace(volume_mm3=500.0),
        measured_volume_mm3=500.0,
        measured_bbox_mm=(10.0, 10.0, 10.0),
        volume_error=0.0,
        bbox_errors={"x": 0.0, "y": 0.0, "z": 0.0},
        files={},
        notes=[],
        mates=["base", "upright"],
    )
    assert result.ok
    summary = result.summary()
    assert summary.startswith("[PASS] assembly/bracket:")
    assert summary.endswith("2 mates")

class FakeAssembly:
    """Just enough of an assembly to watch what build_assembly does with it."""

    def __init__(self):
        self.inserted: list[str] = []
        self.mates: list[str] = []
        self.closed = False
        self.saved = None

    def add_component(self, path, x, y, z, instance=None):
        self.inserted.append(instance)
        return SimpleNamespace(name=instance)

    def find(self, name):
        if name in self.inserted:
            return SimpleNamespace(name=name)
        raise SwError(f"no component named {name!r}")

    def mate_planes(self, first, second, **kwargs):
        label = f"{first.name}-{second.name}"
        self.mates.append(label)
        return label

    def measure(self):
        return 1000.0, 1000.0

    def save(self, path):
        self.saved = str(path)
        return path

    def export_step(self, path):
        return path

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self):
        self.assembly = None

    def new_assembly(self):
        self.assembly = FakeAssembly()
        return self.assembly


def make_assembly_spec():
    parts = {
        "plate": SimpleNamespace(kind="plate"),
        "bolt": SimpleNamespace(kind="hex_bolt"),
    }
    placements = [
        SimpleNamespace(part="plate", instance="plate-1", x_mm=0.0, y_mm=0.0, z_mm=0.0),
        SimpleNamespace(part="bolt", instance="bolt-1", x_mm=10.0, y_mm=0.0, z_mm=10.0),
    ]
    mates = [
        SimpleNamespace(
            first="plate-1",
            second="bolt-1",
            plane="top",
            kind="coincident",
            distance_mm=0.0,
            flip=False,
        ),
        # Nothing ever places this component, so the mate can only fail.
        SimpleNamespace(
            first="plate-1",
            second="post-1",
            plane="top",
            kind="coincident",
            distance_mm=0.0,
            flip=False,
        ),
    ]
    predict = lambda: SimpleNamespace(volume_mm3=1000.0, bbox_mm=(20.0, 20.0, 2.0))  # noqa: E731
    return SimpleNamespace(
        name="bracket",
        tolerance=0.01,
        parts=parts,
        placements=placements,
        mates=mates,
        predict=predict,
        validate=lambda: None,
    )


def test_one_failed_part_does_not_take_the_assembly_with_it(monkeypatch):
    def fake_generate(session, part_spec, **kwargs):
        if part_spec.kind == "hex_bolt":
            raise SwError("FeatureCut4 returned Nothing")
        return SimpleNamespace(files={"part": r"C:\out\plate.sldprt"})

    monkeypatch.setattr("swforge.generate.generate", fake_generate)
    monkeypatch.setattr("swforge.generate._assembly_bbox", lambda assembly: (20.0, 20.0, 2.0))

    session = FakeSession()
    result = build_assembly(session, make_assembly_spec())

    assert result.failures == {"bolt": "SwError: FeatureCut4 returned Nothing"}
    assert session.assembly.inserted == ["plate-1"], (
        "the survivor is still inserted; only the failed part is skipped"
    )
    assert session.assembly.mates == [], (
        "both mates name the component that is missing, so neither can be made -- "
        "and neither is allowed to stop the run"
    )
    joined = " | ".join(result.notes)
    assert "mate 'plate-1'-'bolt-1' skipped" in joined
    assert "part 'bolt' failed: SwError: FeatureCut4 returned Nothing" in joined
    assert "instance 'bolt-1' skipped: part 'bolt' failed to build" in joined
    assert "mate 'plate-1'-'post-1' skipped" in joined
    assert not result.ok
    assert result.summary().endswith("0 mates, 1 failed")
    assert "assembly" in result.files, "the assembly still gets written from what survived"
    assert session.assembly.closed


def test_a_batch_that_loses_every_part_never_asks_for_an_assembly(monkeypatch):
    def fake_generate(session, part_spec, **kwargs):
        raise SwError("no part template")

    monkeypatch.setattr("swforge.generate.generate", fake_generate)

    class ExplodingSession:
        def new_assembly(self):
            raise AssertionError("an assembly of nothing is not worth opening")

    result = build_assembly(ExplodingSession(), make_assembly_spec())

    assert result.failures == {
        "plate": "SwError: no part template",
        "bolt": "SwError: no part template",
    }
    assert result.files == {}
    assert result.measured_volume_mm3 == 0.0
    assert result.measured_bbox_mm is None
    assert result.volume_error == float("inf")
    assert result.notes[-1] == "no part was built, so no assembly was created"
    assert not result.ok

def test_an_assembly_with_nothing_placed_never_opens_a_document():
    class ExplodingSession:
        def new_assembly(self):
            raise AssertionError("an assembly with nothing in it is not worth opening")

    spec = AssemblySpec(
        name="empty", parts={"w": PartSpec("washer", "w", {"size": "M8"})}
    )
    with pytest.raises(ValueError, match="has no placements"):
        build_assembly(ExplodingSession(), spec)


def test_a_part_that_no_placement_uses_is_rejected_before_the_batch(monkeypatch):
    # build_assembly() walked spec.parts, so a declared part nothing inserts
    # was written to disk and then dropped, and its parameters were never read.
    def refuse(*args, **kwargs):
        raise AssertionError("a part that no placement uses was built anyway")

    monkeypatch.setattr("swforge.generate.generate", refuse)
    spec = AssemblySpec(
        name="spare",
        parts={
            "w": PartSpec("washer", "w", {"size": "M8"}),
            "spare": PartSpec("washer", "spare", {"size": "M8"}),
        },
        placements=[Placement("w-1", "w")],
    )
    with pytest.raises(ValueError, match="part 'spare' is never placed"):
        build_assembly(SimpleNamespace(), spec)


def test_an_assembly_whose_parts_all_build_still_passes(monkeypatch):
    def fake_generate(session, part_spec, **kwargs):
        return SimpleNamespace(files={"part": rf"C:\out\{part_spec.kind}.sldprt"})

    monkeypatch.setattr("swforge.generate.generate", fake_generate)
    monkeypatch.setattr("swforge.generate._assembly_bbox", lambda assembly: (20.0, 20.0, 2.0))

    session = FakeSession()
    result = build_assembly(session, make_assembly_spec())

    assert result.failures == {}
    assert result.ok
    assert session.assembly.inserted == ["plate-1", "bolt-1"]
    assert session.assembly.mates == ["plate-1-bolt-1"]
    assert "mate 'plate-1'-'post-1' skipped" in " | ".join(result.notes), (
        "a mate naming a component that was never placed is reported, not raised"
    )


def test_the_assembly_reports_every_phase_it_enters(monkeypatch):
    """A ten-part assembly is silent for minutes if only parts are reported."""

    def fake_generate(session, part_spec, **kwargs):
        return SimpleNamespace(files={"part": rf"C:\out\{part_spec.kind}.sldprt"})

    monkeypatch.setattr("swforge.generate.generate", fake_generate)
    monkeypatch.setattr("swforge.generate._assembly_bbox", lambda assembly: (20.0, 20.0, 2.0))

    seen = []
    result = build_assembly(
        FakeSession(), make_assembly_spec(), on_progress=lambda s, p: seen.append((s, p))
    )

    assert result.ok
    assert [stage for stage, _ in seen] == [
        "assembly.parts",
        "assembly.inserting",
        "assembly.mating",
        "assembly.saving",
        "assembly.closed",
    ], "the phases are reported in the order they run, and closing comes last"
    assert seen[0][1] == {"built": 2, "failed": 0}
    assert seen[1][1] == {"components": 2}
    assert seen[2][1] == {"mates": 2}, (
        "two mates were declared; one of them is skipped later, and the event "
        "reports what was attempted so that the wait is explainable"
    )
    assert seen[4][1] == {"name": "bracket", "files": 2}, (
        "the .sldasm and its STEP are both on disk by the time the assembly closes"
    )


def test_progress_is_optional_and_absent_by_default(monkeypatch):
    def fake_generate(session, part_spec, **kwargs):
        return SimpleNamespace(files={"part": rf"C:\out\{part_spec.kind}.sldprt"})

    monkeypatch.setattr("swforge.generate.generate", fake_generate)
    monkeypatch.setattr("swforge.generate._assembly_bbox", lambda assembly: (20.0, 20.0, 2.0))

    result = build_assembly(FakeSession(), make_assembly_spec())
    assert result.ok, "a caller that never asked to watch still gets the build"

def _disk_part(tmp_path, kind="washer", name="washer_M8"):
    stem = tmp_path / f"{kind}_{name}"
    part = stem.with_suffix(".sldprt")
    part.write_bytes(b"stand-in for a saved document")
    return part


class FakePartModel:
    """The three calls reuse_part makes on an opened document."""

    def __init__(self, volume_mm3=1000.0, box=(20.0, 20.0, 2.0)):
        self.volume_mm3 = volume_mm3
        self.box = box
        self.closed = False

    def measure(self):
        return SimpleNamespace(volume_mm3=self.volume_mm3)

    def bbox_mm(self):
        return self.box

    def close(self):
        self.closed = True


def test_a_part_already_on_disk_is_measured_and_reported_as_reused(
    tmp_path, monkeypatch
):
    """The whole point of --resume: read the file, re-derive the verdict, say so."""
    from swforge import generate

    spec = SimpleNamespace(tolerance=0.01, kind="washer", name="washer_M8", params={})
    part = _disk_part(tmp_path)
    (tmp_path / "washer_washer_M8.step").write_bytes(b"step")

    monkeypatch.setattr(
        generate.parts,
        "analytic",
        lambda kind, params: SimpleNamespace(volume_mm3=1000.0, bbox_mm=(20.0, 20.0, 2.0)),
    )

    model = FakePartModel()

    class Session:
        def open_part(self, path):
            assert path == part, "resume_part opens the file it just found"
            return model

    events = []
    result = generate.reuse_part(
        Session(), spec, out_dir=str(tmp_path), on_progress=lambda s, p: events.append((s, p))
    )

    assert result is not None
    assert model.closed, "the document is closed even when the measurement disagrees"
    assert result.ok
    assert result.volume_error == 0.0
    assert result.files["part"] == str(part)
    assert result.files["step"] == str(tmp_path / "washer_washer_M8.step")
    assert result.notes == ["verified from disk, not rebuilt"]
    assert events == [
        (
            "part.reused",
            {"kind": "washer", "name": "washer_M8", "volume_mm3": 1000.0, "ok": True},
        )
    ], "a resumed part must announce itself instead of going quiet"


def test_a_hand_edited_part_still_has_to_survive_the_check(tmp_path, monkeypatch):
    """Resume re-measures; it never trusts the numbers from the earlier run."""
    from swforge import generate

    spec = SimpleNamespace(tolerance=0.01, kind="washer", name="washer_M8", params={})
    _disk_part(tmp_path)
    monkeypatch.setattr(
        generate.parts,
        "analytic",
        lambda kind, params: SimpleNamespace(volume_mm3=1000.0, bbox_mm=(20.0, 20.0, 2.0)),
    )

    events = []

    class Session:
        def open_part(self, path):
            return FakePartModel(volume_mm3=1500.0)

    result = generate.reuse_part(
        Session(), spec, out_dir=str(tmp_path), on_progress=lambda s, p: events.append((s, p))
    )

    assert not result.ok, "a file that no longer matches its spec is not reusable as-is"
    assert result.measured_volume_mm3 == 1500.0
    assert events[0][1]["ok"] is False


class FakeDrawModel:
    """The document draw() opens, shows the four orientations on, and closes."""

    def __init__(self):
        self.named_views: list[str] = []
        self.closed = False

    def ShowNamedView2(self, name, view_id):
        self.shown = getattr(self, "shown", []) + [view_id]

    def NameView(self, name):
        self.named_views.append(name)

    def GetTitle(self):
        return "plate"

    def ClearSelection2(self, all_):
        return True


class FakeDrawingDoc:
    """A drawing that grows one view per add_named_view, then dimension it.

    *log* records the documents closed, in the order they were closed, so a
    test can see that a failed draw still closes the drawing and the model --
    and that it closes the drawing first.  The three ``*_error`` hooks make a
    stage of the write fail the way SolidWorks does.
    """

    def __init__(self, gain=2, log=None, view_error=None, save_error=None,
                 export_error=None, close_error=None):
        self.gain = gain
        self.log = [] if log is None else log
        self.view_error = view_error
        self.save_error = save_error
        self.export_error = export_error
        self.close_error = close_error
        self.calls: list[tuple[str, int]] = []
        self.dimensioned: list[str] = []
        self.saved = None
        self.exported = None
        self.closed = False

    def add_named_view(self, model_path, view_name, x_mm, y_mm):
        if self.view_error is not None:
            raise self.view_error
        placed = f"Drawing View{len(self.calls) + 1}"
        self.calls.append((placed, 0))
        return placed

    def auto_dimension(self, view_name, **kwargs):
        self.dimensioned.append(view_name)
        for index, (name, count) in enumerate(self.calls):
            if name == view_name:
                self.calls[index] = (name, count + self.gain)
                return self.gain
        raise AssertionError(f"dimensioned a view that is not there: {view_name}")

    def save(self, path):
        if self.save_error is not None:
            raise self.save_error
        self.saved = path
        return path

    def export_pdf(self, path):
        if self.export_error is not None:
            raise self.export_error
        self.exported = path
        return path

    def close(self):
        self.log.append("drawing")
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


def _draw_model(tmp_path, name="plate.sldprt"):
    """A model file that exists, so a draw test fails on what it is testing."""
    path = tmp_path / name
    path.write_bytes(b"")
    return path


def _draw_session(drawing, model=None, new_drawing=None):
    events = []
    session = SimpleNamespace(
        open_document=lambda path, doctype: (
            FakeDrawModel() if model is None else model
        ),
        activate=lambda model: events.append("activate"),
        new_drawing=new_drawing
        if new_drawing is not None
        else (lambda sheet=None: drawing),
        app=None,
    )
    return session


def test_draw_dimensions_each_view_as_it_is_placed(tmp_path, monkeypatch):
    """AutoDimension only reaches the active view, so the order here is the feature.

    Placing all four views and dimensioning them afterwards puts every
    dimension on the last view and leaves the other three at zero (measured:
    front/top/right 0, iso 9).  Interleaving is what produces four annotated
    views, so the fake records the interleaving, not just the totals.
    """
    from swforge import generate

    drawing = FakeDrawingDoc(gain=2)
    monkeypatch.setattr(
        generate, "SwModel", lambda model, app: SimpleNamespace(close=lambda: None)
    )

    files = generate.draw(
        _draw_session(drawing), _draw_model(tmp_path), out_dir=str(tmp_path)
    )

    assert len(drawing.calls) == 4, "four views, none of them skipped"
    assert drawing.calls == [
        ("Drawing View1", 2),
        ("Drawing View2", 2),
        ("Drawing View3", 2),
        ("Drawing View4", 2),
    ], "every view was dimensioned, and each view got its own dimensions"
    assert files["dimensions"] == "8"
    assert files["views"] == (
        "Drawing View1, Drawing View2, Drawing View3, Drawing View4"
    )
    assert drawing.closed


def test_draw_can_leave_the_views_unannotated(tmp_path, monkeypatch):
    from swforge import generate

    drawing = FakeDrawingDoc()
    monkeypatch.setattr(
        generate, "SwModel", lambda model, app: SimpleNamespace(close=lambda: None)
    )

    files = generate.draw(
        _draw_session(drawing),
        _draw_model(tmp_path),
        out_dir=str(tmp_path),
        dimensions=False,
    )

    assert drawing.dimensioned == [], "--no-dimensions must not dimension"
    assert files["dimensions"] == "0"

# -- the view names are checked before anything is opened -------------------
#
# draw() looks each orientation up in a table, and the names arrive from a
# comma-separated flag, so a typo is a user error that has to leave as a
# SpecError -- one sentence, exit code 2.  Before this check existed the typo
# surfaced as a KeyError traceback from four frames down and an empty flag
# produced a drawing with no views on it at all.


def test_a_misspelled_view_names_the_views_that_exist():
    from swforge import generate
    from swforge.spec import SpecError

    with pytest.raises(SpecError) as error:
        generate.drawing_views(["frnt"])

    message = str(error.value)
    assert "unknown drawing view 'frnt'" in message, message
    assert "known views: front, top, right, iso" in message, message


def test_the_view_flag_is_one_comma_separated_string():
    from swforge import generate

    assert generate.drawing_views("iso, front") == ("iso", "front")


def test_an_empty_view_flag_is_refused_rather_than_drawing_a_blank_sheet():
    from swforge import generate
    from swforge.spec import SpecError

    with pytest.raises(SpecError) as error:
        generate.drawing_views("  ,  ,")

    assert "no drawing views to place" in str(error.value), str(error.value)


def test_view_names_are_case_insensitive_and_repeatable():
    from swforge import generate

    assert generate.drawing_views(["TOP", " Top "]) == ("top", "top")


def test_draw_refuses_a_bad_view_before_it_opens_the_model(tmp_path, monkeypatch):
    from swforge import generate
    from swforge.spec import SpecError

    opened = []

    def fake_open(path, doctype):
        opened.append(path)
        raise AssertionError("the model must not be opened for a bad view name")

    session = SimpleNamespace(
        open_document=fake_open,
        activate=lambda model: None,
        new_drawing=lambda sheet=None: None,
        app=None,
    )

    with pytest.raises(SpecError):
        generate.draw(session, _draw_model(tmp_path), views=["frnt"])

    assert opened == [], "nothing was opened, so no document is left half made"




# -- the documents go back even when the write fails ------------------------
#
# draw() opens the model and creates a drawing, and both have to be closed.
# The closes used to sit after the return-value assembly, so a save refused
# because the file was locked -- or a PDF export SolidWorks would not do --
# sent the error back to the caller and left both documents loaded.  On a
# session that keeps building, that is how nineteen documents end up open.


def _record_closes(monkeypatch, log):
    """Let draw() build its SwModel wrapper, but only record the close."""
    from swforge import generate

    def fake_sw_model(model, app):
        def close():
            log.append("model")
            model.closed = True

        return SimpleNamespace(close=close)

    monkeypatch.setattr(generate, "SwModel", fake_sw_model)


def test_draw_closes_the_drawing_before_the_model_it_draws(tmp_path, monkeypatch):
    from swforge import generate

    log = []
    _record_closes(monkeypatch, log)
    drawing = FakeDrawingDoc(log=log)
    model = FakeDrawModel()

    generate.draw(
        _draw_session(drawing, model=model),
        _draw_model(tmp_path),
        out_dir=str(tmp_path),
    )

    assert log == ["drawing", "model"], "the drawing holds the model open, so it goes first"
    assert model.closed
    assert drawing.exported is not None, "both files were written before anything closed"


def test_a_failed_save_still_closes_both_documents(tmp_path, monkeypatch):
    from swforge import generate

    log = []
    _record_closes(monkeypatch, log)
    drawing = FakeDrawingDoc(
        log=log,
        save_error=SwError(
            "save failed, the file is locked by an open document: "
            "drawing_plate.slddrw (errors=1, warnings=0)"
        ),
    )
    model = FakeDrawModel()

    with pytest.raises(SwError) as error:
        generate.draw(
            _draw_session(drawing, model=model),
            _draw_model(tmp_path),
            out_dir=str(tmp_path),
        )

    assert "locked by an open document" in str(error.value)
    assert log == ["drawing", "model"], "a failed save must not leak two documents"
    assert drawing.closed and model.closed


def test_a_failed_pdf_export_still_closes_both_documents(tmp_path, monkeypatch):
    from swforge import generate

    log = []
    _record_closes(monkeypatch, log)
    drawing = FakeDrawingDoc(
        log=log,
        export_error=SwError("PDF export failed: drawing_plate.pdf"),
    )
    model = FakeDrawModel()

    with pytest.raises(SwError) as error:
        generate.draw(
            _draw_session(drawing, model=model),
            _draw_model(tmp_path),
            out_dir=str(tmp_path),
        )

    assert "PDF export failed" in str(error.value)
    assert log == ["drawing", "model"]
    assert drawing.saved is not None, "the .slddrw was written before the export failed"
    assert model.closed


def test_a_view_that_will_not_place_still_closes_both_documents(tmp_path, monkeypatch):
    from swforge import generate

    log = []
    _record_closes(monkeypatch, log)
    drawing = FakeDrawingDoc(
        log=log,
        view_error=SwError("cannot activate drawing view 'Drawing View1'"),
    )
    model = FakeDrawModel()

    with pytest.raises(SwError):
        generate.draw(
            _draw_session(drawing, model=model),
            _draw_model(tmp_path),
            out_dir=str(tmp_path),
        )

    assert log == ["drawing", "model"], "nothing was written, and nothing is left open"


def test_a_drawing_that_refuses_to_close_does_not_strand_the_model(tmp_path, monkeypatch):
    from swforge import generate

    log = []
    _record_closes(monkeypatch, log)
    drawing = FakeDrawingDoc(log=log, close_error=SwError("the drawing is busy"))
    model = FakeDrawModel()

    with pytest.raises(SwError) as error:
        generate.draw(
            _draw_session(drawing, model=model),
            _draw_model(tmp_path),
            out_dir=str(tmp_path),
        )

    assert "busy" in str(error.value)
    assert log == ["drawing", "model"], "the model is closed even when the drawing will not"
    assert model.closed


def test_a_session_that_cannot_make_a_drawing_still_closes_the_model(tmp_path, monkeypatch):
    from swforge import generate

    log = []
    _record_closes(monkeypatch, log)
    model = FakeDrawModel()

    def no_drawing(sheet=None):
        raise SwError("SolidWorks refused to create a new drawing")

    session = _draw_session(None, model=model, new_drawing=no_drawing)

    with pytest.raises(SwError):
        generate.draw(session, _draw_model(tmp_path), out_dir=str(tmp_path))

    assert log == ["model"], "there was no drawing to close, and the model still goes back"
    assert model.closed

def test_a_missing_part_is_not_an_error_and_says_nothing(tmp_path):
    """None is the signal to build it; a resumed run must not report a stage for it."""
    from swforge import generate

    spec = SimpleNamespace(tolerance=0.01, kind="washer", name="washer_M8", params={})
    events = []

    class Session:
        def open_part(self, path):  # pragma: no cover - must not be reached
            raise AssertionError("a missing file is not opened")

    result = generate.reuse_part(
        Session(), spec, out_dir=str(tmp_path), on_progress=lambda s, p: events.append((s, p))
    )

    assert result is None
    assert events == []


class CountingPartModel:
    """A part document that remembers how many times it was closed."""

    def __init__(self):
        self.closes = 0
        self.saved: str | None = None
        self.events: list[str] = []

    def measure(self):
        return SimpleNamespace(volume_mm3=1000.0)

    def bbox_mm(self):
        return (20.0, 20.0, 2.0)

    def save(self, path):
        self.saved = str(path)
        self.events.append("save")
        return path

    def export_step(self, path):
        self.events.append("export_step")
        return path

    def close(self):
        self.closes += 1
        self.events.append("close")


def _part_spec():
    return SimpleNamespace(
        tolerance=0.01, kind="washer", name="washer_M8", params={"size": "M8"}
    )


def _counting_session():
    models = []

    class Session:
        def new_part(self):
            model = CountingPartModel()
            models.append(model)
            return model

    return Session(), models


def _stub_part_build(monkeypatch, expected_volume=1000.0):
    from swforge import generate

    monkeypatch.setattr(generate.parts, "build", lambda model, kind, params: None)
    monkeypatch.setattr(
        generate.parts,
        "analytic",
        lambda kind, params: SimpleNamespace(
            volume_mm3=expected_volume, bbox_mm=(20.0, 20.0, 2.0)
        ),
    )


def test_a_step_only_build_still_closes_the_document_it_created(tmp_path, monkeypatch):
    """save_part=False skips the .sldprt, not the cleanup.

    A caller exporting STEP alone kept one document per part resident in the
    user's SolidWorks session, and close_opened() could not mop up because its
    ledger only knows the documents the session itself opened.
    """
    from swforge.generate import generate

    _stub_part_build(monkeypatch)
    session, models = _counting_session()

    result = generate(session, _part_spec(), out_dir=str(tmp_path), save_part=False)

    assert "part" not in result.files, "no .sldprt was asked for"
    assert "step" in result.files
    assert models[0].closes == 1, "the document the STEP export left behind is closed"


def test_a_build_that_saves_the_part_closes_it_exactly_once(tmp_path, monkeypatch):
    """The guard was the only thing keeping the count at one; it is now the close."""
    from swforge.generate import generate

    _stub_part_build(monkeypatch)
    session, models = _counting_session()

    generate(session, _part_spec(), out_dir=str(tmp_path))

    assert models[0].saved is not None
    assert models[0].closes == 1


def test_a_build_that_never_reaches_the_save_still_closes(tmp_path, monkeypatch):
    """The close lives in a finally, so a refused build cannot leak the document."""
    from swforge import generate

    _stub_part_build(monkeypatch)

    def refuse(model, kind, params):
        raise SwError("FeatureExtrusion3 returned Nothing")

    monkeypatch.setattr(generate.parts, "build", refuse)
    session, models = _counting_session()

    with pytest.raises(SwError):
        generate.generate(session, _part_spec(), out_dir=str(tmp_path))

    assert models[0].closes == 1

def test_the_document_is_closed_after_the_files_are_written(tmp_path, monkeypatch):
    """Closing first would pull the document out from under an export in flight."""
    from swforge.generate import generate

    _stub_part_build(monkeypatch)
    session, models = _counting_session()

    generate(session, _part_spec(), out_dir=str(tmp_path))

    assert models[0].events == ["save", "export_step", "close"], models[0].events


def test_a_step_only_export_writes_before_it_closes(tmp_path, monkeypatch):
    """The same order holds when the only file asked for is the STEP."""
    from swforge.generate import generate

    _stub_part_build(monkeypatch)
    session, models = _counting_session()

    generate(session, _part_spec(), out_dir=str(tmp_path), save_part=False)

    assert models[0].events == ["export_step", "close"], models[0].events

def test_an_assembly_forwards_save_parts_to_every_part_it_builds(monkeypatch):
    """The issue's leak is reachable from the library: this is the call that passes it on."""
    seen = []

    def fake_generate(session, part_spec, **kwargs):
        seen.append((part_spec.kind, kwargs.get("save_part")))
        return SimpleNamespace(files={"part": rf"C:\out\{part_spec.kind}.sldprt"})

    monkeypatch.setattr("swforge.generate.generate", fake_generate)
    monkeypatch.setattr("swforge.generate._assembly_bbox", lambda assembly: (20.0, 20.0, 2.0))

    build_assembly(FakeSession(), make_assembly_spec(), save_parts=False)

    assert seen == [("plate", False), ("hex_bolt", False)], seen

def test_a_part_only_build_closes_even_with_the_step_turned_off(tmp_path, monkeypatch):
    """The close answers to neither flag: both exports are optional, the cleanup is not."""
    from swforge.generate import generate

    _stub_part_build(monkeypatch)
    session, models = _counting_session()

    result = generate(session, _part_spec(), out_dir=str(tmp_path), export_step=False)

    assert list(result.files) == ["part"]
    assert models[0].closes == 1, "no export at all still leaves a document to close"

# -- the model a drawing is made from is checked before a document is opened --


def test_a_model_path_that_is_not_there_is_named_not_handed_to_com(tmp_path):
    from swforge.generate import draw, model_file
    from swforge.spec import SpecError

    missing = tmp_path / "nope.sldprt"

    with pytest.raises(SpecError) as raised:
        model_file(missing)
    assert str(raised.value) == f"model file not found: {missing.resolve()}"

    # draw() reaches the same gate, so a library caller gets the sentence too --
    # the bare object() would raise AttributeError if COM were touched first.
    with pytest.raises(SpecError, match="model file not found"):
        draw(object(), missing)


def test_a_step_export_is_not_a_drawing_source(tmp_path):
    from swforge.generate import model_file
    from swforge.spec import SpecError

    exported = tmp_path / "plate.step"
    exported.write_text("ISO-10303-21;", encoding="utf-8")

    with pytest.raises(SpecError) as raised:
        model_file(exported)

    assert str(raised.value).startswith(f"model file {exported.resolve()} is not a")
    assert ".sldprt or .sldasm" in str(raised.value)


def test_a_directory_named_like_a_model_is_refused(tmp_path):
    from swforge.generate import model_file
    from swforge.spec import SpecError

    directory = tmp_path / "flange.sldprt"
    directory.mkdir()

    with pytest.raises(SpecError) as raised:
        model_file(directory)

    assert str(raised.value) == f"model path is not a file: {directory.resolve()}"


def test_both_model_suffixes_are_accepted_in_any_case(tmp_path):
    from swforge.generate import model_file

    for name in ("Plate.SLDPRT", "assembly.SLDASM"):
        model = tmp_path / name
        model.write_bytes(b"")

        assert model_file(model) == model.resolve()


def test_generate_refuses_a_nan_dimension_before_asking_for_a_document(tmp_path):
    # parts.analytic runs before session.new_part, so the guard keeps a NaN
    # length away from SolidWorks entirely.
    class NoSession:
        def new_part(self):
            raise AssertionError("a NaN length must never reach SolidWorks")

    spec = PartSpec("hex_bolt", "b", {"size": "M8", "length": float("nan")})
    with pytest.raises(parts.ParamError):
        generate(NoSession(), spec, tmp_path)
