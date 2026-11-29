"""What a part kind reads out of PartSpec.params, as data.

Imports nothing but the standard library, like swforge.kinds: the registry and
anything that wants to render a form over the kinds both need it, and neither
can afford to import SolidWorks geometry or COM to get it.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Param:
    """One key a builder takes out of the params dict.

    A module declares the keys it reads as a module-level PARAMS tuple next to
    the code that reads them, and parts.schema() publishes that tuple.  The
    declaration is data, not a second validator: a key listed here is one the
    builder looks up, and required/default describe the lookup itself.
    """

    name: str
    required: bool = True
    #: Only meaningful when required is False.  This is the value the builder
    #: substitutes when the key is absent, not always the value it ends up
    #: using: multi_hole_plate turns a margin of 0.0 into a hole-sized one.
    default: Any = None
    #: Legal values, when the builder looks the value up in a table.  Empty
    #: means the builder accepts any value, so no range is advertised.
    choices: tuple[str, ...] = ()

    def describe(self) -> dict[str, Any]:
        """Flatten to the row schema() publishes; a list keeps it JSON-safe."""
        return {
            "name": self.name,
            "required": self.required,
            "default": self.default,
            "choices": list(self.choices),
        }


def unusable_number(value: Any) -> str | None:
    """Why *value* cannot stand in for a dimension, or None when it can.

    JSON carries NaN and Infinity as bare literals, and ``1e999`` reads as
    inf, while every builder compares a size with ``<=`` or ``>=`` -- both
    false for a NaN.  A NaN length therefore survives loading, every size
    check, and the analytic answer: verify printed "V= nan mm3" and exited
    0.  An infinite count is worse, because ``int(inf)`` raises
    OverflowError, which nothing on the input path catches.

    A flag is refused as well: ``float(True)`` is 1.0, a millimetre nobody
    typed.  A value that is not a number at all -- "M8", a plane name -- is
    left alone, because the builder that owns the key knows what it means.
    """
    if isinstance(value, bool):
        return "it is a flag, and float(True) would read as 1.0"
    if isinstance(value, int):
        try:
            float(value)
        except OverflowError:
            return "it is too large to be a float, so no CAD kernel can take it"
        return None
    if isinstance(value, float):
        return None if math.isfinite(value) else "it is not a finite number"
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError:
            return None
        if math.isfinite(number):
            return None
        return f"it reads as {number!r}, which is not finite"
    return None
