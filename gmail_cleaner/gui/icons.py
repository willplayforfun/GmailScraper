"""Small button icons, drawn here so they don't depend on the system's fonts."""
import customtkinter as ctk
from PIL import Image, ImageDraw

_SIZE = 16          # display size; drawn larger and scaled down for smooth edges
_DRAW = 64
_WHITE = "#ffffff"


def _trash(d: ImageDraw.ImageDraw, colour: str) -> None:
    d.line([(8, 16), (56, 16)], fill=colour, width=6)                        # lid
    d.line([(24, 14), (24, 7), (40, 7), (40, 14)], fill=colour, width=5)     # handle
    d.line([(14, 18), (18, 57), (46, 57), (50, 18)], fill=colour, width=6, joint="curve")
    for x in (26, 38):
        d.line([(x, 27), (x, 47)], fill=colour, width=5)


def _archive(d: ImageDraw.ImageDraw, colour: str) -> None:
    d.rectangle([6, 8, 58, 22], outline=colour, width=6)
    d.line([(11, 22), (11, 56), (53, 56), (53, 22)], fill=colour, width=6, joint="curve")
    d.line([(24, 35), (40, 35)], fill=colour, width=6)


def _label(d: ImageDraw.ImageDraw, colour: str) -> None:
    d.line([(6, 14), (40, 14), (58, 32), (40, 50), (6, 50), (6, 14), (10, 14)],
           fill=colour, width=6, joint="curve")
    d.ellipse([37, 28, 45, 36], fill=colour)


_DRAWINGS = {"trash": _trash, "archive": _archive, "label": _label}


def disabled_colours(widget) -> tuple[str, str]:
    """The theme's (light, dark) colours for a disabled button's text, as hex."""
    theme = ctk.ThemeManager.theme["CTkButton"]["text_color_disabled"]
    # Tk knows names like "gray74"; Pillow doesn't
    return tuple("#" + "".join(f"{c >> 8:02x}" for c in widget.winfo_rgb(name)) for name in theme)


def _draw(name: str, colour: str) -> Image.Image:
    image = Image.new("RGBA", (_DRAW, _DRAW), (0, 0, 0, 0))
    _DRAWINGS[name](ImageDraw.Draw(image), colour)
    return image


def icon(name: str, colours: tuple[str, str] = (_WHITE, _WHITE)) -> ctk.CTkImage:
    light, dark = colours
    return ctk.CTkImage(_draw(name, light), _draw(name, dark), size=(_SIZE, _SIZE))
