"""N4L brand values used by the app and the PDF reports.

Colours come from N4L's brand guide (print palette for the PDFs, digital palette for the app).
Fonts: Open Sans when it's installed, otherwise Arial, which is N4L's stated fallback.
"""

from __future__ import annotations

import sys
from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "assets"
LOGO = ASSETS / "n4l-logo-plum.png"                       # light backgrounds (398 x 167 px)
LOGO_REVERSED = ASSETS / "n4l-logo-reversed-small.png"   # white, for dark backgrounds (306 x 129 px)

# Print palette (PDFs)
PLUM = "#980d76"
PLUM_50 = "#c084af"
PLUM_25 = "#d8bbd3"
MINT = "#26bcb4"
MINT_25 = "#cfebe8"
ORANGE = "#f7931e"
ORANGE_25 = "#ffe0bf"
BLACK = "#000000"
GREY_50 = "#949598"     # 50% black: small print, borders
GREY_25 = "#c6c8ca"     # 25% black: rules, gridlines, table lines
LIGHT_GREY = "#f7f7f7"  # light panels and table headers

# Digital palette (the app)
PLUM_WEB = "#990d76"
PLUM_WEB_HOVER = "#7a0a5e"
PLUM_TINT = "#f7f0f6"

# Chart series: download plum, upload mint (N4L's chart order). On a dark background the
# 50% plum tint is used instead, because full plum is too dark to see there.
CHART = {"down": PLUM, "up": MINT}
CHART_DARK = {"down": PLUM_50, "up": MINT}

# Verdict: background tint, accent bar. Text is black on all three.
VERDICT = {
    "ok": (MINT_25, MINT),
    "warn": (ORANGE_25, ORANGE),
    "bad": (PLUM_25, PLUM),
}

# ------------------------------------------------------------------ fonts

_FONT_FILES = {
    "Open Sans": [("OpenSans-Regular.ttf", "OpenSans-Bold.ttf")],
    "Arial": [("Arial.ttf", "Arial Bold.ttf"), ("arial.ttf", "arialbd.ttf")],
}


def _font_dirs() -> list[Path]:
    home = Path.home()
    if sys.platform == "win32":
        import os
        return [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",
                Path(os.environ.get("LOCALAPPDATA", home)) / "Microsoft" / "Windows" / "Fonts"]
    if sys.platform == "darwin":
        return [home / "Library" / "Fonts", Path("/Library/Fonts"),
                Path("/System/Library/Fonts/Supplemental"), Path("/System/Library/Fonts")]
    return [home / ".fonts", home / ".local/share/fonts", Path("/usr/share/fonts")]


def pdf_fonts() -> tuple[str, str]:
    """(regular, bold) font names for reportlab: Open Sans, else Arial, else Helvetica (looks the same as Arial)."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    for family, pairs in _FONT_FILES.items():
        name, bold = f"N4L-{family}", f"N4L-{family}-Bold"
        if name in pdfmetrics.getRegisteredFontNames():
            return name, bold
        for reg_file, bold_file in pairs:
            for d in _font_dirs():
                reg, bld = next(d.rglob(reg_file), None) if d.is_dir() else None, \
                    next(d.rglob(bold_file), None) if d.is_dir() else None
                if reg and bld:
                    try:
                        pdfmetrics.registerFont(TTFont(name, str(reg)))
                        pdfmetrics.registerFont(TTFont(bold, str(bld)))
                        pdfmetrics.registerFontFamily(name, normal=name, bold=bold, italic=name, boldItalic=bold)
                        return name, bold
                    except Exception:
                        pass
    return "Helvetica", "Helvetica-Bold"


def app_font_family(root) -> str:
    """Open Sans if installed, otherwise Arial (needs a Tk root to list the fonts)."""
    from tkinter import font
    families = set(font.families(root))
    return "Open Sans" if "Open Sans" in families else "Arial"


def apply_app_theme(root=None) -> None:
    """Swap customtkinter's blue for N4L plum (call before building any widgets)."""
    import customtkinter as ctk
    theme = ctk.ThemeManager.theme
    blues = {"#3B8ED0", "#1F6AA5", "#36719F", "#144870", "#3a7ebf", "#1f538d", "#325882", "#14375e"}
    hover = {"#36719F", "#144870", "#325882", "#14375e"}
    for widget in theme.values():
        if not isinstance(widget, dict):
            continue
        for key, value in widget.items():
            if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
                if any(v in blues for v in value):
                    widget[key] = [PLUM_WEB_HOVER, PLUM_WEB_HOVER] if any(v in hover for v in value) \
                        else [PLUM_WEB, PLUM_WEB]
    if root is not None:
        theme["CTkFont"]["family"] = app_font_family(root)
