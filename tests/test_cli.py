import json
import re

from swforge.cli import main
from swforge.demo import bolt_stack, showcase
from swforge.spec import PartSpec, dump_specs
from swforge.stack import dump_assembly


def test_catalog_prints_the_tables(capsys):
    assert main(["catalog"]) == 0
    assert "GB/T 5783" in capsys.readouterr().out


def test_verify_prints_a_plan_without_solidworks(tmp_path, capsys):
    path = tmp_path / "showcase.json"
    dump_specs(showcase(), path)
    assert main(["verify", str(path)]) == 0
    out = capsys.readouterr().out
    assert "hex_bolt" in out
    assert "bbox=" in out


def test_verify_refuses_a_fastener_with_no_shank(tmp_path, capsys):
    """verify used to print V=775.7 mm3 for length 0 and exit 0.

    That is the head on its own, which is not a bolt: the build path would have
    opened a document and failed halfway through the shank sketch.
    """
    path = tmp_path / "short.json"
    dump_specs([PartSpec("hex_bolt", "short", {"size": "M8", "length": 0})], path)
    assert main(["verify", str(path)]) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("error: spec 'short': length must be positive")
    assert "V=" not in captured.out


def test_demo_writes_the_showcase_file(tmp_path):
    target = tmp_path / "showcase.json"
    assert main(["demo", str(target)]) == 0
    specs = json.loads(target.read_text(encoding="utf-8"))
    assert len(specs) == 8

def test_stack_writes_the_assembly_file(tmp_path, capsys):
    target = tmp_path / "bolt_stack.json"
    assert main(["stack", str(target)]) == 0
    assert "assembly bolt_stack: 5 instances, 4 mates" in capsys.readouterr().out
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["name"] == "bolt_stack"
    assert len(payload["placements"]) == 5


def test_verify_assembly_prints_the_prediction(tmp_path, capsys):
    target = tmp_path / "bolt_stack.json"
    dump_assembly(bolt_stack(), target)
    assert main(["verify", str(target), "--assembly"]) == 0
    out = capsys.readouterr().out
    assert "volume" in out
    assert "envelope 120.00x45.30x80.00 mm" in out


def test_assemble_dry_run_does_not_touch_solidworks(tmp_path, capsys):
    target = tmp_path / "bolt_stack.json"
    dump_assembly(bolt_stack(), target)
    assert main(["assemble", str(target), "--dry-run"]) == 0
    assert "bolt-4" in capsys.readouterr().out

def test_one_bad_spec_does_not_stop_the_batch(monkeypatch, tmp_path, capsys):
    from types import SimpleNamespace

    from swforge import cli
    from swforge.session import SwError

    specs = [
        SimpleNamespace(kind="plate", name="a"),
        SimpleNamespace(kind="hex_bolt", name="b"),
        SimpleNamespace(kind="plate", name="c"),
    ]
    seen = []

    def fake_generate(session, spec, out_dir=None, export_step=True):
        seen.append(spec.name)
        if spec.name == "b":
            raise SwError("no drawing template")
        return SimpleNamespace(
            summary=lambda: f"[PASS] {spec.kind}/{spec.name}",
            files={},
            notes=[],
            ok=True,
            bbox_errors={},
        )

    monkeypatch.setattr(cli, "generate", fake_generate)
    failures = cli._build_specs(object(), specs, str(tmp_path), export_step=True)

    assert seen == ["a", "b", "c"], (
        "the spec after the failing one must still be built"
    )
    assert failures == 1
    out = capsys.readouterr().out
    assert "[FAIL] hex_bolt/b: SwError: no drawing template" in out
    assert "[PASS] plate/c" in out
    assert "2/3 parts verified" in out


def test_verbose_sends_stage_events_to_stderr_and_not_to_stdout(tmp_path, capsys):
    """A person watching a five-minute build needs the stages on stderr."""
    import logging

    from swforge.progress import emit

    logger = logging.getLogger("swforge")
    before = list(logger.handlers)
    path = tmp_path / "showcase.json"
    dump_specs(showcase(), path)
    try:
        assert main(["build", str(path), "--dry-run", "-v"]) == 0
        emit(None, "part.building", kind="washer")
        captured = capsys.readouterr()
    finally:
        for handler in list(logger.handlers):
            if handler not in before:
                logger.removeHandler(handler)
        logger.setLevel(logging.NOTSET)

    assert "part.building kind=washer" in captured.err, (
        "progress belongs on stderr so that piping stdout still yields the report"
    )
    assert "part.building" not in captured.out


def test_without_verbose_the_stage_events_stay_silent(tmp_path, capsys):
    import logging

    from swforge.progress import emit

    logger = logging.getLogger("swforge")
    path = tmp_path / "showcase.json"
    dump_specs(showcase(), path)
    assert main(["build", str(path), "--dry-run"]) == 0
    emit(None, "part.building", kind="washer")
    captured = capsys.readouterr()

    assert "part.building" not in captured.err
    assert logger.handlers == [], (
        "a run without -v must not leave a handler attached to the shared logger"
    )


def test_asking_for_verbose_twice_leaves_one_handler(tmp_path, capsys):
    """main() is called again in the same process by tests, notebooks, embedders."""
    import logging

    logger = logging.getLogger("swforge")
    path = tmp_path / "showcase.json"
    dump_specs(showcase(), path)
    try:
        main(["build", str(path), "--dry-run", "-v"])
        main(["build", str(path), "--dry-run", "-v"])
        ours = [h for h in logger.handlers if getattr(h, "_swforge_cli", False)]
    finally:
        for handler in list(logger.handlers):
            if getattr(handler, "_swforge_cli", False):
                logger.removeHandler(handler)
        logger.setLevel(logging.NOTSET)

    assert len(ours) == 1, "two runs must not print every event twice"

def _fake_result(kind, name, ok=True):
    from types import SimpleNamespace

    return SimpleNamespace(
        summary=lambda: f"[PASS] {kind}/{name}",
        files={},
        notes=[],
        ok=ok,
        bbox_errors={},
    )


def test_resume_reuses_a_part_that_is_already_on_disk(monkeypatch, tmp_path, capsys):
    """A rerun after a late failure must not extrude the same eight parts again."""
    from types import SimpleNamespace

    from swforge import cli

    specs = [
        SimpleNamespace(kind="plate", name="a"),
        SimpleNamespace(kind="hex_bolt", name="b"),
    ]
    built, reused = [], []

    def fake_generate(session, spec, out_dir=None, export_step=True):
        built.append(spec.name)
        return _fake_result(spec.kind, spec.name)

    def fake_reuse(session, spec, out_dir=None):
        reused.append(spec.name)
        if spec.name == "a":
            return _fake_result(spec.kind, spec.name)
        return None

    monkeypatch.setattr(cli, "generate", fake_generate)
    monkeypatch.setattr(cli, "reuse_part", fake_reuse)

    failures = cli._build_specs(
        object(), specs, str(tmp_path), export_step=True, resume=True
    )

    assert reused == ["a", "b"], "every spec is checked against the disk first"
    assert built == ["b"], (
        "the part that was found on disk is verified, not rebuilt; the missing "
        "one still gets built"
    )
    assert failures == 0
    out = capsys.readouterr().out
    assert "[PASS] plate/a" in out
    assert "2/2 parts verified" in out


def test_without_resume_every_part_is_built_again(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from swforge import cli

    specs = [SimpleNamespace(kind="plate", name="a")]
    built = []

    def fake_generate(session, spec, out_dir=None, export_step=True):
        built.append(spec.name)
        return _fake_result(spec.kind, spec.name)

    def fake_reuse(session, spec, out_dir=None):
        raise AssertionError("--resume was not asked for")

    monkeypatch.setattr(cli, "generate", fake_generate)
    monkeypatch.setattr(cli, "reuse_part", fake_reuse)

    assert cli._build_specs(object(), specs, str(tmp_path), export_step=True) == 0
    assert built == ["a"]


def test_a_part_that_cannot_be_reused_falls_back_to_building_it(
    monkeypatch, tmp_path, capsys
):
    """A corrupt file on disk is a reason to build, not a reason to stop."""
    from types import SimpleNamespace

    from swforge import cli
    from swforge.session import SwError

    specs = [SimpleNamespace(kind="plate", name="a")]
    built, skipped = [], []

    def fake_generate(session, spec, out_dir=None, export_step=True):
        built.append(spec.name)
        return _fake_result(spec.kind, spec.name)

    def fake_reuse(session, spec, out_dir=None):
        skipped.append(spec.name)
        raise SwError("cannot open a.sldprt (errors=65536)")

    monkeypatch.setattr(cli, "generate", fake_generate)
    monkeypatch.setattr(cli, "reuse_part", fake_reuse)

    failures = cli._build_specs(
        object(), specs, str(tmp_path), export_step=True, resume=True
    )

    assert skipped == ["a"]
    assert built == ["a"], "the fallback is the whole point of a resume flag"
    assert failures == 0
    assert "[PASS] plate/a" in capsys.readouterr().out


def test_assemble_resume_hands_the_measured_parts_to_the_assembly(
    monkeypatch, tmp_path, capsys
):
    from types import SimpleNamespace

    from swforge import cli
    from swforge.demo import bolt_stack
    from swforge.stack import dump_assembly

    spec = bolt_stack()
    target = tmp_path / "bolt_stack.json"
    dump_assembly(spec, target)

    reused_names = []

    def fake_reuse_part(session, part_spec, out_dir=None):
        reused_names.append(part_spec.name)
        return SimpleNamespace(
            summary=lambda: f"[PASS] {part_spec.kind}/{part_spec.name}",
            files={},
            notes=["verified from disk, not rebuilt"],
            ok=True,
            bbox_errors={},
        )

    seen = {}

    def fake_build_assembly(session, assembly, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(
            summary=lambda: "[PASS] assembly/bolt_stack: 0 mates",
            files={},
            notes=[],
            ok=True,
            mates=[],
        )

    monkeypatch.setattr(cli, "reuse_part", fake_reuse_part)
    monkeypatch.setattr(cli, "build_assembly", fake_build_assembly)
    monkeypatch.setattr(cli, "_attach", lambda: object())

    assert main(["assemble", str(target), "--resume"]) == 0
    names = list(spec.parts)
    assert sorted(reused_names) == sorted(names), "every part in the stack is checked"
    assert set(seen["parts_done"]) == set(names)
    assert f"resumed {len(names)}/{len(names)} parts from disk" in capsys.readouterr().out


def test_assemble_without_resume_rebuilds_the_parts(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from swforge import cli
    from swforge.demo import bolt_stack
    from swforge.stack import dump_assembly

    target = tmp_path / "bolt_stack.json"
    dump_assembly(bolt_stack(), target)

    seen = {}

    def fake_build_assembly(session, assembly, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(
            summary=lambda: "x", files={}, notes=[], ok=True, mates=[]
        )

    def fake_reuse_part(*args, **kwargs):
        raise AssertionError("--resume was not asked for")

    monkeypatch.setattr(cli, "reuse_part", fake_reuse_part)
    monkeypatch.setattr(cli, "build_assembly", fake_build_assembly)
    monkeypatch.setattr(cli, "_attach", lambda: object())

    assert main(["assemble", str(target)]) == 0
    assert seen["parts_done"] == {}


# -- a bad input file is answered in one sentence, exit 2 -------------------
#
# These are the failures a user actually meets: a path they typed wrong, a file
# they saved from Notepad, a kind they misspelled.  All of them used to arrive
# as a traceback, which says where swforge gave up and nothing about the file.


def test_a_missing_spec_file_is_one_sentence_and_exit_two(tmp_path, capsys):
    path = tmp_path / "nope.json"
    assert main(["build", str(path)]) == 2, "the run never started, so not a build failure"
    captured = capsys.readouterr()
    assert captured.err == f"error: spec file not found: {path}\n"
    assert captured.out == "", "nothing was planned, so nothing is printed to stdout"


def test_a_json_typo_reports_the_line_and_column(tmp_path, capsys):
    path = tmp_path / "trailing.json"
    path.write_text('{"kind": "washer",}', encoding="utf-8")
    assert main(["build", str(path)]) == 2
    err = capsys.readouterr().err
    assert err.startswith(f"error: spec file {path} is not valid JSON: ")
    assert re.search(r"\(line 1, column \d+\)\n$", err), err


def test_a_misspelled_kind_lists_the_kinds_that_exist(tmp_path, capsys):
    path = tmp_path / "typo.json"
    path.write_text('{"kind": "washerr", "name": "M8"}', encoding="utf-8")
    assert main(["build", str(path), "--dry-run"]) == 2
    err = capsys.readouterr().err
    assert "unknown part kind 'washerr'" in err
    assert "known: flange, hex_bolt" in err
    assert "run 'swforge kinds' for the list" in err


def test_a_missing_parameter_names_the_parameter_not_the_kind(tmp_path, capsys):
    # An unknown kind and a missing parameter are both KeyError inside the
    # registry, but they need opposite advice: fix the kind, or add the field.
    path = tmp_path / "nosize.json"
    path.write_text('{"kind": "washer", "name": "nosize"}', encoding="utf-8")
    assert main(["build", str(path), "--dry-run"]) == 2
    err = capsys.readouterr().err
    assert "missing the 'size' parameter" in err
    assert "unknown part kind" not in err


def test_a_spec_file_with_a_bom_still_builds(tmp_path, capsys):
    path = tmp_path / "bom.json"
    path.write_text('{"kind": "washer", "name": "M8", "params": {"size": "M8"}}', encoding="utf-8-sig")
    assert main(["build", str(path), "--dry-run"]) == 0
    assert "washer" in capsys.readouterr().out


def test_an_assembly_that_names_an_unknown_part_is_rejected_before_solidworks(
    tmp_path, capsys
):
    from swforge.demo import bolt_stack

    spec = bolt_stack()
    payload = spec.to_dict()
    payload["placements"][0]["part"] = "ghost"
    path = tmp_path / "ghost.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert main(["assemble", str(path), "--dry-run"]) == 2
    err = capsys.readouterr().err
    assert "refers to unknown part 'ghost'" in err
    assert "known:" in err

def test_an_assembly_with_nothing_placed_is_rejected_before_solidworks(tmp_path, capsys):
    # An empty assembly predicted zero volume and a 0x0x0 envelope, which the
    # comparison accepted, so verify and assemble --dry-run both exited 0.
    from swforge.demo import bolt_stack

    payload = bolt_stack().to_dict()
    payload["placements"] = []
    payload["mates"] = []
    path = tmp_path / "unplaced.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert main(["verify", str(path), "--assembly"]) == 2
    err = capsys.readouterr().err
    assert err.startswith(f"error: assembly file {path}: assembly 'bolt_stack' "), err
    assert "has no placements" in err


def test_a_part_that_no_instance_places_is_rejected_before_solidworks(tmp_path, capsys):
    # The part used to be built and written, then dropped: nothing inserted it,
    # so its parameters were never read either.
    from swforge.demo import bolt_stack

    payload = bolt_stack().to_dict()
    payload["placements"] = [
        placement for placement in payload["placements"] if placement["part"] != "M8x40"
    ]
    payload["mates"] = []
    path = tmp_path / "spare.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert main(["assemble", str(path), "--dry-run"]) == 2
    err = capsys.readouterr().err
    assert "part 'M8x40' is never placed" in err


def test_an_assembly_that_names_an_unknown_plane_is_rejected_before_solidworks(
    tmp_path, capsys
):
    # The plane is the one field of a mate that only SolidWorks can resolve, so
    # a typo in it used to survive verify and assemble --dry-run untouched and
    # then fail with "cannot select <plane>@<component>" once a document was open.
    from swforge.demo import bolt_stack

    spec = bolt_stack()
    payload = spec.to_dict()
    payload["mates"][0]["plane"] = "GroundPlane"
    path = tmp_path / "plane.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert main(["assemble", str(path), "--dry-run"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "GroundPlane" in captured.err
    assert "\u4e0a\u89c6\u57fa\u51c6\u9762" in captured.err


# -- a parameter of the wrong type is the same kind of mistake --------------
#
# The section above covers the file: missing, unreadable, not JSON.  These cover
# values that parse fine and are still unusable, which is the harder case -- the
# file is valid JSON, so only the part builder can say what is wrong with it.


def test_a_parameter_of_the_wrong_type_is_one_sentence_not_a_traceback(tmp_path, capsys):
    # A JSON file can put a number where a size belongs.  catalog then calls
    # upper() on it and raises AttributeError, which is neither a SpecError nor
    # anything the person who wrote the file can act on -- so it used to escape
    # main() as a traceback even though the same file with a *missing* size was
    # already answered in one sentence.
    path = tmp_path / "badsize.json"
    path.write_text(
        '{"kind": "washer", "name": "w", "params": {"size": 8}}', encoding="utf-8"
    )
    assert main(["build", str(path), "--dry-run"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: spec 'w': washer cannot use these parameters: "), err
    assert "AttributeError" not in err
    assert "Traceback" not in err


def test_verify_refuses_a_part_solidworks_could_not_machine(tmp_path, capsys):
    # verify only ever printed the analytic volume, so a hole pattern that runs
    # off the plate came back as V=-862.8 mm3 and exit 0 -- a sign-off on a part
    # no machine can cut.
    path = tmp_path / "impossible.json"
    path.write_text(
        '{"kind": "multi_hole_plate", "name": "plate", "params": '
        '{"length": 20, "width": 20, "thickness": 5, "hole_d": 9, '
        '"rows": 3, "cols": 3, "margin": 2}}',
        encoding="utf-8",
    )
    assert main(["verify", str(path)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: spec 'plate': the 9 mm hole at (2, 2) breaks out")
    assert "Traceback" not in err


def test_verify_refuses_a_bracket_whose_hole_eats_the_corner(tmp_path, capsys):
    # The bracket had no layout check at all, so a hole wide enough to reach
    # back over the corner block verified: the analytic volume subtracted it,
    # and the short leg's profile would have started on the hole it made.
    path = tmp_path / "corner.json"
    path.write_text(
        '{"kind": "l_bracket", "name": "bracket", "params": '
        '{"leg_a": 36, "leg_b": 40, "width": 40, "thickness": 5, '
        '"hole_d": 30, "holes_in_long_leg": 1}}',
        encoding="utf-8",
    )
    assert main(["verify", str(path)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: spec 'bracket': the 30 mm hole at (18, 20) runs into")
    assert "Traceback" not in err


def test_a_size_the_catalogue_does_not_know_is_not_reported_as_missing(tmp_path, capsys):
    # catalog raises KeyError for an unknown designation, the builder raises the
    # same type for a missing parameter, and the two need opposite advice:
    # "pick another size" versus "add the size field".  Telling the user their
    # size is missing when it is present but wrong sends them in circles.
    path = tmp_path / "m7.json"
    path.write_text(
        '{"kind": "hex_bolt", "name": "b", "params": {"size": "M7", "length": 40}}',
        encoding="utf-8",
    )
    assert main(["build", str(path), "--dry-run"]) == 2
    err = capsys.readouterr().err
    assert "'M7' is not in" in err and "known sizes" in err
    assert "missing the" not in err


def test_a_kind_that_is_not_even_a_string_is_still_answered(tmp_path, capsys):
    # "kind not in PARTS" raises TypeError for a list, because a list is
    # unhashable.  That would have escaped main() as a traceback too.
    path = tmp_path / "listkind.json"
    path.write_text('{"kind": ["washer"], "name": "w"}', encoding="utf-8")
    assert main(["build", str(path), "--dry-run"]) == 2
    err = capsys.readouterr().err
    assert "unknown part kind ['washer']" in err
    assert "run 'swforge kinds' for the list" in err


def test_an_assembly_with_an_unusable_parameter_is_rejected_before_solidworks(
    tmp_path, capsys,
):
    # validate() only checks that names line up.  It never reads the parameters,
    # so this stack used to pass the dry run and fail inside SolidWorks.
    from swforge.demo import bolt_stack

    payload = bolt_stack().to_dict()
    for spec in payload["parts"].values():
        if spec["kind"] == "hex_bolt":
            spec["params"]["size"] = 8
    path = tmp_path / "badparam.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert main(["assemble", str(path), "--dry-run"]) == 2
    err = capsys.readouterr().err
    assert err.startswith(f"error: assembly file {path}: hex_bolt cannot use "), err

# -- draw names its views before it opens SolidWorks ------------------------
#
# draw is the one subcommand whose argument is a list of names rather than a
# file, and it used to hand those names straight to a dictionary lookup: a typo
# came out as a KeyError traceback, and an empty flag produced a drawing with no
# views on it and exit code 0.  Both are the kind of mistake the section above
# is about -- the run never got as far as doing anything -- so both are exit 2
# with one sentence on stderr.


def _model_file(tmp_path, name="plate.sldprt"):
    """A model path that exists, so a test about views is not about the path."""
    path = tmp_path / name
    path.write_bytes(b"")
    return path


def _fake_draw(monkeypatch, seen, files=None):
    from swforge import cli

    monkeypatch.setattr(cli, "_attach", lambda: object())
    monkeypatch.setattr(
        cli,
        "draw",
        lambda session, model, **kwargs: (
            seen.update(kwargs, model=model)
            or files
            or {"drawing": "build/drawing_plate.slddrw", "pdf": "build/drawing_plate.pdf",
                "views": "Drawing View1", "dimensions": "4"}
        ),
    )


def test_draw_prints_the_files_it_wrote(monkeypatch, tmp_path, capsys):
    seen = {}
    _fake_draw(monkeypatch, seen)

    path = _model_file(tmp_path)
    assert main(["draw", str(path), "-o", "out"]) == 0

    out = capsys.readouterr().out
    assert "drawing: build/drawing_plate.slddrw" in out
    assert "dimensions: 4" in out
    assert seen["model"] == path.resolve(), "draw gets the path that was checked"
    assert seen["out_dir"] == "out"
    assert seen["dimensions"] is True


def test_draw_passes_the_view_flag_through_whole(monkeypatch, tmp_path):
    # The flag is handed to draw() as typed: splitting and validating it in two
    # places is how the two copies drift, and the check belongs next to the
    # table of names it checks against.
    seen = {}
    _fake_draw(monkeypatch, seen)

    path = _model_file(tmp_path)
    assert main(["draw", str(path), "--views", "iso, front"]) == 0
    assert seen["views"] == "iso, front"


def test_no_dimensions_reaches_draw(monkeypatch, tmp_path):
    seen = {}
    _fake_draw(monkeypatch, seen)

    assert main(["draw", str(_model_file(tmp_path, "p.sldprt")), "--no-dimensions"]) == 0
    assert seen["dimensions"] is False


def test_a_misspelled_view_is_one_sentence_and_exit_two(monkeypatch, tmp_path, capsys):
    # draw itself is not patched: the real one is what rejects the name.  Only
    # the SolidWorks handle is faked, and the model path does exist -- so the
    # refusal can only come from the view list, and if that check ever moved
    # below open_document this test would fail with a different error.
    from swforge import cli

    monkeypatch.setattr(cli, "_attach", lambda: object())

    path = _model_file(tmp_path)
    assert main(["draw", str(path), "--views", "frnt"]) == 2
    captured = capsys.readouterr()
    assert captured.err == (
        "error: unknown drawing view 'frnt'; known views: front, top, right, iso\n"
    ), captured.err
    assert captured.out == "", "no file was written, so nothing goes to stdout"


def test_an_empty_view_flag_is_exit_two_not_an_empty_sheet(monkeypatch, tmp_path, capsys):
    from swforge import cli

    monkeypatch.setattr(cli, "_attach", lambda: object())

    path = _model_file(tmp_path)
    assert main(["draw", str(path), "--views", ""]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: no drawing views to place; pick at least one of "), err


def test_draw_without_solidworks_is_exit_two(monkeypatch, tmp_path, capsys):
    from swforge import cli

    monkeypatch.setattr(cli, "_attach", lambda: None)

    assert main(["draw", str(_model_file(tmp_path))]) == 2


# -- the paths a run is handed are checked before SolidWorks is started ------
#
# Every command below takes a path from the command line.  Two of them used to
# learn the path was wrong only after a CAD session had been attached: draw
# answered "SolidWorks is not running" on a machine that has it (and died with a
# com_error traceback when it did), and a -o that names a file surfaced as a
# FileExistsError from the middle of a batch.  A path that cannot work is an
# argument mistake, so it is exit 2 with one sentence, and _attach is never
# reached -- the stub below is what proves that, not the message alone.


def _no_attach(monkeypatch):
    """Fail loudly if the run attaches before it has looked at its paths."""
    from swforge import cli

    def attach():
        raise AssertionError("SolidWorks was attached before the path was checked")

    monkeypatch.setattr(cli, "_attach", attach)


def test_draw_answers_a_missing_model_before_it_attaches(
    monkeypatch, tmp_path, capsys
):
    _no_attach(monkeypatch)
    missing = tmp_path / "nope.sldprt"

    assert main(["draw", str(missing)]) == 2

    captured = capsys.readouterr()
    assert captured.err == f"error: model file not found: {missing.resolve()}\n"
    assert captured.out == ""


def test_draw_refuses_a_file_that_is_a_step_export(monkeypatch, tmp_path, capsys):
    # The .step is what build wrote next to the model; drawing it would reach
    # COM and fail there with "cannot open ... (errors=0, warnings=0)".
    _no_attach(monkeypatch)
    exported = tmp_path / "plate.step"
    exported.write_text("ISO-10303-21;", encoding="utf-8")

    assert main(["draw", str(exported)]) == 2

    err = capsys.readouterr().err
    assert err.startswith(f"error: model file {exported.resolve()} is not a .sldprt")
    assert "not the .step the build exports" in err


def test_draw_refuses_a_directory_named_like_a_model(monkeypatch, tmp_path, capsys):
    _no_attach(monkeypatch)
    directory = tmp_path / "plate.sldprt"
    directory.mkdir()

    assert main(["draw", str(directory)]) == 2
    assert capsys.readouterr().err == (
        f"error: model path is not a file: {directory.resolve()}\n"
    )


def test_draw_refuses_an_output_path_that_is_a_file(monkeypatch, tmp_path, capsys):
    _no_attach(monkeypatch)
    notes = tmp_path / "notes.txt"
    notes.write_text("scratch", encoding="utf-8")

    assert main(["draw", str(_model_file(tmp_path)), "-o", str(notes)]) == 2

    assert capsys.readouterr().err == (
        f"error: output path {notes} is unusable: {notes} is a file\n"
    )


def test_build_refuses_an_output_path_that_is_a_file(monkeypatch, tmp_path, capsys):
    _no_attach(monkeypatch)
    spec = tmp_path / "showcase.json"
    dump_specs(showcase(), spec)
    notes = tmp_path / "notes.txt"
    notes.write_text("scratch", encoding="utf-8")

    assert main(["build", str(spec), "-o", str(notes)]) == 2

    err = capsys.readouterr().err
    assert err == f"error: output path {notes} is unusable: {notes} is a file\n"
    assert "[PASS]" not in err and "[FAIL]" not in err, "no part was built"


def test_assemble_refuses_an_output_path_that_is_a_file(
    monkeypatch, tmp_path, capsys
):
    _no_attach(monkeypatch)
    spec = tmp_path / "bolt_stack.json"
    dump_assembly(bolt_stack(), spec)
    notes = tmp_path / "notes.txt"
    notes.write_text("scratch", encoding="utf-8")

    assert main(["assemble", str(spec), "-o", str(notes)]) == 2
    err = capsys.readouterr().err
    assert err == f"error: output path {notes} is unusable: {notes} is a file\n"


def test_an_output_path_below_a_file_is_refused_too(monkeypatch, tmp_path, capsys):
    # save() would reach mkdir(parents=True) and raise NotADirectoryError there.
    _no_attach(monkeypatch)
    spec = tmp_path / "showcase.json"
    dump_specs(showcase(), spec)
    notes = tmp_path / "notes.txt"
    notes.write_text("scratch", encoding="utf-8")
    under = notes / "build"

    assert main(["build", str(spec), "-o", str(under)]) == 2

    assert capsys.readouterr().err == (
        f"error: output path {under} is unusable: {notes} is a file\n"
    )


def test_a_dry_run_still_answers_without_looking_at_the_output_path(tmp_path, capsys):
    # --dry-run opens no document and writes no file, so a -o it would never use
    # is not an argument mistake; the check stays on the path that builds.
    spec = tmp_path / "showcase.json"
    dump_specs(showcase(), spec)
    notes = tmp_path / "notes.txt"
    notes.write_text("scratch", encoding="utf-8")

    assert main(["build", str(spec), "-o", str(notes), "--dry-run"]) == 0


def test_verify_refuses_a_nan_dimension(tmp_path, capsys):
    # verify printed "V= nan mm3" and exited 0: float("nan") <= 0 is False, so
    # every size check in the builder waved it through.
    path = tmp_path / "nan.json"
    path.write_text(
        '{"kind": "hex_bolt", "name": "b", "params": {"size": "M8", "length": NaN}}',
        encoding="utf-8",
    )
    assert main(["verify", str(path)]) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("error: spec 'b': hex_bolt cannot use length=")
    assert "finite" in captured.err
    assert "V=" not in captured.out
    assert "Traceback" not in captured.err


def test_verify_refuses_an_infinite_hole_count_instead_of_crashing(tmp_path, capsys):
    # 1e999 is valid JSON and json.loads reads it as inf; int(inf) raised
    # OverflowError, which main() did not catch, so a one-line spec killed the
    # CLI with a traceback and exit 1.
    path = tmp_path / "rows.json"
    path.write_text(
        '{"kind": "multi_hole_plate", "name": "p", "params": {"length": 60, '
        '"width": 40, "thickness": 5, "hole_d": 6, "rows": 1e999}}',
        encoding="utf-8",
    )
    assert main(["verify", str(path)]) == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("error: spec 'p': ")
    assert "rows" in captured.err
    assert "Traceback" not in captured.err


def test_verify_refuses_an_assembly_placed_at_no_position(tmp_path, capsys):
    # The assembly counterpart of the NaN part: verify printed an envelope of
    # "nanx45.30x80.00 mm" and exited 0.
    target = tmp_path / "nan_stack.json"
    payload = bolt_stack().to_dict()
    payload["placements"][0]["x_mm"] = "NaN"
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    assert main(["verify", "--assembly", str(target)]) == 2
    err = capsys.readouterr().err
    assert err.startswith("error: assembly file ")
    assert "x_mm" in err
    assert "Traceback" not in err


def test_a_nan_tolerance_is_refused_before_solidworks(tmp_path, capsys):
    path = tmp_path / "nan.json"
    path.write_text(
        '{"kind": "washer", "name": "M8", "params": {"size": "M8"}, "tolerance": NaN}',
        encoding="utf-8",
    )
    assert main(["build", str(path), "--dry-run"]) == 2
    assert capsys.readouterr().err == (
        f"error: {path}: entry 0 is invalid: tolerance must be finite, got nan\n"
    )


def test_a_negative_assembly_tolerance_is_refused_before_solidworks(tmp_path, capsys):
    path = tmp_path / "tol.json"
    path.write_text(
        json.dumps({"name": "stack", "tolerance": -0.1, "parts": {}}),
        encoding="utf-8",
    )
    assert main(["verify", str(path), "--assembly"]) == 2
    assert capsys.readouterr().err == (
        f"error: assembly file {path} is invalid: tolerance must not be negative, got -0.1\n"
    )
