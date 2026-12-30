"""Movements as Fusion compositions on clips and titles, because Resolve has no keyframes of the Edit page in its scripts.

They are expressions that count from the first frame of the clip, so a movement stays complete when the user trims it.
A composition must not be locked while it is made, or Resolve would never draw it.
"""

from collections.abc import Sequence

from roughcut.errors import BuildError
from roughcut.plan.zooms import EASE_SECONDS, View

POP_SECONDS = 0.13
POP_FROM, POP_OVER = 0.4, 1.7  # a subtitle starts at this size and grows a little past its real size. The second one is the strength
DARKER = 0.5  # what a highlight leaves of the brightness around it

Shares = tuple[float, float, float, float]  # left, top, right and bottom edge as shares of the picture


def ease_view(item, before: View, view: View, rate: float) -> None:
    """Get from one view to the other. The clip itself already has the second one, so the user can still change it in the Inspector."""
    composition, clip, output = _composition(item)
    (left, top, width, height), (old_left, old_top, old_width, old_height) = view.shown, before.shown
    # The clip is enlarged afterwards, so the picture has to be this much smaller at first.
    size = width / old_width
    x, y = left + size * (0.5 - old_left), top + (height / old_height) * (0.5 - old_top)
    done = _eased(rate)
    move = composition.AddTool("Transform")
    _connect(move, "Input", clip)
    move.Size.SetExpression(_between(size, 1.0, done))
    move.Center.SetExpression(f"Point({_between(x, 0.5, done)}, {_between(1 - y, 0.5, done)})")
    _connect(output, "Input", move)


def highlight(
    item, boxes: Sequence[tuple[int, Shares]], home: Shares, factor: float, size: tuple[int, int], rate: float, is_moving: bool,
) -> None:
    """Darken the clip and bring a box from its place to the middle.

    The boxes are shares of the picture, each with the frame of the clip from which it counts. The size is that of the recording.
    The middle of home comes to the middle of the screen. It is the same for all clips of a highlight, or the text would jump at a cut.
    """
    composition, clip, output = _composition(item)
    done = _eased(rate) if is_moving else "1"
    dark = composition.AddTool("BrightnessContrast")
    _connect(dark, "Input", clip)
    dark.Gain.SetExpression(_between(1.0, DARKER, done))

    empty = composition.AddTool("Background")
    _set(empty, {"UseFrameFormatSettings": 0, "Width": size[0], "Height": size[1], "TopLeftRed": 0, "TopLeftGreen": 0, "TopLeftBlue": 0, "TopLeftAlpha": 0})
    frame = composition.AddTool("RectangleMask")
    _set(frame, {"UseFrameFormatSettings": 0, "MaskWidth": size[0], "MaskHeight": size[1], "SoftEdge": 0})
    frame.Width.SetExpression(_steps([(first, right - left) for first, (left, _, right, _) in boxes]))
    frame.Height.SetExpression(_steps([(first, bottom - top) for first, (_, top, _, bottom) in boxes]))
    across = _steps([(first, (left + right) / 2) for first, (left, _, right, _) in boxes])
    down = _steps([(first, 1 - (top + bottom) / 2) for first, (_, top, _, bottom) in boxes])
    frame.Center.SetExpression(f"Point({across}, {down})")
    part = composition.AddTool("Merge")
    _connect(part, "Background", empty)
    _connect(part, "Foreground", clip)
    _connect(part, "EffectMask", frame)

    left, top, right, bottom = home
    x, y = (left + right) / 2, 1 - (top + bottom) / 2
    move = composition.AddTool("Transform")
    _connect(move, "Input", part)
    move.SetInput("Pivot", [x, y])
    move.Size.SetExpression(_between(1.0, factor, done))
    # The center counts from the pivot, not from the middle of the screen.
    move.Center.SetExpression(f"Point({_between(0.5, 1 - x, done)}, {_between(0.5, 1 - y, done)})")
    whole = composition.AddTool("Merge")
    _connect(whole, "Background", dark)
    _connect(whole, "Foreground", move)
    _connect(output, "Input", whole)


def pop_in(composition, text, center: Sequence[float], rate: float) -> None:
    """A subtitle grows quickly out of its own place."""
    output = _tool(composition, "MediaOut")
    left = f"({_progress(POP_SECONDS, rate)}-1)"
    move = composition.AddTool("Transform")
    _connect(move, "Input", text)
    move.SetInput("Pivot", list(center))
    move.Size.SetExpression(f"1+{1 - POP_FROM:.4f}*({1 + POP_OVER:.4f}*{left}^3+{POP_OVER:.4f}*{left}^2)")
    _connect(output, "Input", move)


def _composition(item) -> tuple:
    composition = item.AddFusionComp()
    if not composition:
        raise BuildError("Resolve did not add a Fusion composition for a zoom")
    return composition, _tool(composition, "MediaIn"), _tool(composition, "MediaOut")


def _tool(composition, kind: str):
    tool = next(iter((composition.GetToolList(False, kind) or {}).values()), None)
    if not tool:
        raise BuildError(f"a Fusion composition of Resolve has no {kind}")
    return tool


def _connect(tool, name: str, source) -> None:
    if not tool.ConnectInput(name, source):
        raise BuildError(f"Resolve did not connect the input {name} in a Fusion composition")


def _set(tool, values: dict) -> None:
    for name, value in values.items():
        tool.SetInput(name, value)


def _progress(seconds: float, rate: float) -> str:
    """From 0 on the first frame of the clip to 1."""
    return f"min(max((time-comp.RenderStart)/{max(round(seconds * rate), 1)}, 0), 1)"


def _eased(rate: float) -> str:
    """Fast at first, then slower."""
    return f"(1-(1-{_progress(EASE_SECONDS, rate)})^3)"


def _between(first: float, last: float, done: str) -> str:
    return f"({first:.8f}+({last - first:.8f})*{done})"


def _steps(values: Sequence[tuple[int, float]]) -> str:
    """A value that changes at once at some frames. The first one also counts before its frame."""
    expression = f"{values[0][1]:.8f}"
    for first, value in values[1:]:
        expression = f"iif(time>={first}, {value:.8f}, {expression})"
    return expression
