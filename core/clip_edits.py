"""Optional Studio clip overrides. All coordinates refer to the 1080 × 1920 canvas."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any


def bounded(value: Any, default: float, lo: float, hi: float) -> float:
    try:
        n = float(value)
    except (ValueError, TypeError, OverflowError):
        return default
    return max(lo, min(hi, n)) if math.isfinite(n) else default


def color(value: Any, default: str) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"#[a-fA-F0-9]{6}", value) else default


def font(value: Any) -> str:
    return re.sub(r"[^\w .-]", "", str(value or "")[:64]).strip() or "Arial"


@dataclass(frozen=True)
class Placement:
    x: float
    y: float
    scale: float

    @classmethod
    def parse(cls, raw: Any) -> Placement | None:
        if not isinstance(raw, dict):
            return None
        return cls(bounded(raw.get("x"), 50, 0, 100), bounded(raw.get("y"), 50, 0, 100),
                   bounded(raw.get("scale"), 1, .2, 2))

    def filters(self, name: str, height: int, base: str, out: str) -> list[str]:
        w = round(540 * self.scale) * 2
        h = round(height * self.scale / 2) * 2
        return [
            f"[{name}]scale={w}:{h},setsar=1[{name}_placed]",
            f"[{base}][{name}_placed]overlay=x={10.8*self.x:.2f}-w/2:y={19.2*self.y:.2f}-h/2:shortest=1[{out}]",
        ]


@dataclass(frozen=True)
class ClipEdits:
    speed: float = 1
    contrast: float = 1
    saturation: float = 1
    brightness: float = 0
    mirror: bool = False
    banner_x: float = 50
    subtitle_x: float = 50
    camera: Placement | None = None
    screen: Placement | None = None
    text_layers: tuple[dict, ...] = ()
    typography: dict | None = None

    @classmethod
    def parse(cls, cfg: dict) -> ClipEdits:
        layers = cfg.get("text_layers")
        typography = {}
        # Project subtitles apply even before the first manual edit.
        for group, keys in (
            ("hook", ("hook_x_pct", "hook_y_pct", "hook_font_size", "hook_font_name",
                      "hook_text_color", "hook_max_width_pct", "hook_bg_style", "hook_bg_opacity")),
            ("sub", ("subtitle_x_pct", "subtitle_y_pct", "sub_font", "sub_size", "sub_color",
                     "subs_enabled", "sub_caps", "sub_accent", "sub_accent_color", "sub_highlight_enabled",
                     "sub_outline_enabled", "sub_outline_color", "sub_outline_width")),
        ):
            if group == "sub" or cfg.get(f"edit_{group}") is True:
                typography.update({key: cfg.get(key) for key in keys if key in cfg})
        return cls(
            speed=bounded(cfg.get("clip_speed"), 1, .5, 2),
            contrast=bounded(cfg.get("clip_contrast"), 1, .5, 1.5),
            saturation=bounded(cfg.get("clip_saturation"), 1, 0, 2),
            brightness=bounded(cfg.get("clip_brightness"), 0, -.3, .3),
            mirror=cfg.get("clip_mirror") is True,
            banner_x=bounded(cfg.get("banner_x_pct"), 50, 0, 100),
            subtitle_x=bounded(cfg.get("subtitle_x_pct"), 50, 5, 95),
            camera=Placement.parse(cfg.get("camera_box")),
            screen=Placement.parse(cfg.get("screen_box")),
            text_layers=tuple(x for x in layers[:24] if isinstance(x, dict) and not x.get("hidden"))
            if isinstance(layers, list) else (),
            typography=typography or None,
        )

    def grade(self) -> str:
        filters = ["hflip"] if self.mirror else []
        if (self.brightness, self.contrast, self.saturation) != (0, 1, 1):
            filters.append(f"eq=brightness={self.brightness:.4f}:contrast={self.contrast:.4f}:saturation={self.saturation:.4f}")
        return ",".join(filters)


def text_ass(layers: tuple[dict, ...], duration: float, pause: tuple[float, float] | None) -> str:
    """An independent ASS plane, also used when HF replaces the subtitle plane."""
    from core.transcriber import _ass_time, _hex_to_ass_abgr, _sanitize_ass_text

    styles, events = [], []
    for i, layer in enumerate(layers):
        start = bounded(layer.get("start_sec"), 0, 0, duration)
        end = min(duration, start + bounded(layer.get("duration_sec"), 3, .1, duration))
        text = _sanitize_ass_text(str(layer.get("text") or "")[:200]).strip()
        if end <= start or not text:
            continue
        if pause:
            offset = pause[1] - pause[0]
            start += offset if start >= pause[0] else 0
            end += offset if end > pause[0] else 0
        x = round(10.8 * bounded(layer.get("x"), 50, 0, 100))
        y = round(19.2 * bounded(layer.get("y"), 50, 0, 100))
        size = round(bounded(layer.get("size"), 72, 24, 180))
        face = font(layer.get("font"))
        fg = _hex_to_ass_abgr(color(layer.get("color"), "#FFFFFF"))
        alpha = bounded(layer.get("opacity"), .8, 0, 1)
        bg = _hex_to_ass_abgr(color(layer.get("background"), "#101722"), alpha)
        styles.append(f"Style: T{i},{face},{size},{fg},{fg},{bg},{bg},-1,0,0,0,100,100,0,0,3,10,0,5,20,20,0,1")
        events.append(f"Dialogue: {i},{_ass_time(start)},{_ass_time(end)},T{i},,0,0,0,,{{\\pos({x},{y})}}{text}")
    return "\n".join([
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding", *styles,
        "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        *events, "",
    ])
