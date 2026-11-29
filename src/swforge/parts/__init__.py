"""Part builders, keyed by the kind used in a PartSpec.

Each module exposes analytic(params) -> Solid and build(model, params) -> None.
The analytic answer is what the builder is checked against; build() only talks
to SolidWorks.

The kinds themselves live in swforge.kinds, not here: the JSON schema, the
type annotation and the CLI all need the list, and none of them can afford to
import SolidWorks geometry to get it.  This module only has to agree with it,
and refuses to import if it does not.
"""

from __future__ import annotations

import difflib
from typing import Any, Callable

from ..geometry import Solid
from ..kinds import KINDS, is_standard
from ..params import unusable_number
from . import (
    flange,
    hex_bolt,
    hex_nut,
    l_bracket,
    multi_hole_plate,
    socket_screw,
    stepped_shaft,
    washer,
)


class ParamError(ValueError):
    """Raised when a builder cannot make sense of the parameters it was handed.

    A JSON file can put any type in any field, so the first thing a builder does
    with a designation -- upper() -- fails with AttributeError when the value is
    a number, and float("M8") fails with ValueError when a length is a word.  To
    the person who wrote the file both mean the same thing: these are not the
    parameters this kind takes.  Naming the kind here is what turns either one
    into a sentence instead of a traceback.
    """


Analytic = Callable[[dict[str, Any]], Solid]
Builder = Callable[[Any, dict[str, Any]], None]

#: kind -> (module, ) so that the registry and the module list cannot drift.
_MODULES = {
    "hex_bolt": hex_bolt,
    "hex_nut": hex_nut,
    "washer": washer,
    "socket_screw": socket_screw,
    "l_bracket": l_bracket,
    "multi_hole_plate": multi_hole_plate,
    "stepped_shaft": stepped_shaft,
    "flange": flange,
}

PARTS: dict[str, tuple[Analytic, Builder]] = {
    kind: (module.analytic, module.build) for kind, module in _MODULES.items()
}


def _check_registry() -> None:
    """Fail at import time when kinds.py and the builders disagree.

    A kind listed in one place and missing from the other is a silent 500-line
    mismatch: the type annotation promises it, the JSON schema advertises it,
    and the first person to ask for it gets a KeyError from deep inside a
    build.  Cheaper to refuse the import.

    A builder that cannot describe its own parameters counts as disagreeing
    too: schema() would publish a kind with an empty params list, and a form
    built on that would silently omit every field the builder reads.
    """
    missing = sorted(set(KINDS) - set(PARTS))
    extra = sorted(set(PARTS) - set(KINDS))
    if missing or extra:
        raise RuntimeError(
            "swforge.kinds and swforge.parts disagree: "
            f"no builder for {missing}, no kind for {extra}"
        )
    undeclared = sorted(
        kind for kind, module in _MODULES.items() if not getattr(module, "PARAMS", ())
    )
    if undeclared:
        raise RuntimeError(
            "swforge.parts cannot describe these kinds: "
            f"no PARAMS in {undeclared}"
        )


_check_registry()


def check_kind(kind: str) -> None:
    """Raise KeyError, with the known kinds, when *kind* has no builder.

    Split out so a caller can tell the two KeyErrors apart: an unknown kind is
    this function's message, while a KeyError that escapes the builder is a
    missing parameter.  They need different advice, so they cannot share one
    catch-all.

    A kind that is not a string at all is answered here too: a JSON file can put
    a list where a name belongs, and "kind not in PARTS" would raise TypeError
    (unhashable) instead of the message the caller knows how to report.
    """
    if not isinstance(kind, str) or kind not in PARTS:
        raise KeyError(f"unknown part kind {kind!r}; known: {', '.join(KINDS)}")


def _reject_unknown(kind: str, params: dict[str, Any]) -> None:
    """Raise ParamError naming every key this kind does not read.

    A misspelled key used to be dropped on the floor: the builder fell back to
    the default for the key the author meant, and the analytic answer fell back
    with it, so the volume check -- the one thing that is supposed to catch a
    wrong part -- agreed and reported PASS.  PARAMS is the only list of keys a
    kind reads (tests/test_params.py holds it equal to what the builder really
    looks up), so a key outside it is a typo rather than an extension point.
    """
    declared = {param.name for param in _MODULES[kind].PARAMS}
    unknown = sorted(set(params) - declared, key=str)
    if not unknown:
        return
    named = []
    for key in unknown:
        close = difflib.get_close_matches(str(key), sorted(declared), n=1)
        named.append(f"{key!r} (did you mean {close[0]!r}?)" if close else repr(key))
    what = "these parameters" if len(unknown) > 1 else "this parameter"
    raise ParamError(
        f"{kind} does not take {what}: {', '.join(named)}; "
        f"it takes {', '.join(sorted(declared))}"
    )


def _reject_unusable(kind: str, params: dict[str, Any]) -> None:
    """Raise ParamError naming every value no CAD kernel can take.

    The builders hold their numbers against ranges with ``<=`` and ``>=``,
    which is false for a NaN: a NaN length passed every guard, answered with a
    NaN volume, and verify printed that answer as if it were a plan.  Infinity
    is the same hole from the other side, except that a count reaches
    ``int()`` and raises OverflowError instead.  Both are answered here, before
    a builder can mistake "not a number" for "not out of range".
    """
    complaints = []
    for name, value in params.items():
        reason = unusable_number(value)
        if reason is not None:
            complaints.append(f"{name}={value!r} ({reason})")
    if not complaints:
        return
    raise ParamError(
        f"{kind} cannot use {', '.join(complaints)}: a dimension has to be a "
        "finite number, not a NaN or an infinity"
    )


def analytic(kind: str, params: dict[str, Any]) -> Solid:
    check_kind(kind)
    _reject_unknown(kind, params)
    _reject_unusable(kind, params)
    filler, _ = PARTS[kind]
    try:
        return filler(params)
    except KeyError as error:
        missing = error.args[0] if error.args else None
        if isinstance(missing, str) and missing.isidentifier():
            raise  # a missing parameter: the caller says which one is needed
        raise ParamError(str(missing)) from None
    except (AttributeError, TypeError) as error:
        raise ParamError(f"{kind} cannot use these parameters: {error}") from None


def build(model: Any, kind: str, params: dict[str, Any]) -> None:
    check_kind(kind)
    _reject_unknown(kind, params)
    _reject_unusable(kind, params)
    _, builder = PARTS[kind]
    try:
        builder(model, params)
    except KeyError as error:
        missing = error.args[0] if error.args else None
        if isinstance(missing, str) and missing.isidentifier():
            raise  # a missing parameter: the caller says which one is needed
        raise ParamError(str(missing)) from None
    except (AttributeError, TypeError) as error:
        raise ParamError(f"{kind} cannot use these parameters: {error}") from None


def schema() -> list[dict[str, Any]]:
    """What each kind is and needs, without importing SolidWorks.

    The summary is the first line of the builder's own docstring, so the
    documentation of a kind lives next to the geometry that has to honour it
    rather than in a table that goes stale.  The params list is the same idea
    one level down: each builder declares the keys it reads, so the parameter
    table cannot drift from the code that reads the dict either.
    """
    rows = []
    for kind in KINDS:
        module = _MODULES[kind]
        doc = (module.__doc__ or "").strip().splitlines()
        rows.append(
            {
                "kind": kind,
                "standard": is_standard(kind),
                "summary": doc[0].strip() if doc else "",
                "params": [param.describe() for param in module.PARAMS],
            }
        )
    return rows
