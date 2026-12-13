"""Регрессионные тесты для пропорционального масштабирования залипалки без кропа."""
from __future__ import annotations

import numpy as np

from core import processor, retention_bg


def test_full_retention_38pct_uses_decrease_and_pad_no_crop() -> None:
    top_h, ret_h = processor.full_retention_heights(38)
    assert top_h + ret_h == 1920
    assert ret_h == 728

    graph = processor.build_filter_complex(
        "full_retention",
        None,
        retention_video="spiral_pipe.mp4",
        retention_input_idx=1,
        retention_height_pct=38,
        layout="full_retention",
    )

    assert (
        f"[1:v]scale=1080:{ret_h}:force_original_aspect_ratio=decrease,"
        f"pad=1080:{ret_h}:(ow-iw)/2:(oh-ih)/2:color=#0a0c10,"
    ) in graph
    assert "[fr_bot]" in graph
    assert f"crop=1080:{ret_h}" not in graph
    assert f"scale=1080:{ret_h}:force_original_aspect_ratio=increase" not in graph


def test_non_full_retention_mode_applies_retention_height_pct() -> None:
    top_h, ret_h = processor.full_retention_heights(38)
    graph = processor.build_filter_complex(
        "blur",
        None,
        retention_video="ring_escape.mp4",
        retention_input_idx=1,
        retention_height_pct=38,
    )

    assert f"scale=1080:{top_h}:force_original_aspect_ratio=increase:flags=bicubic,crop=1080:{top_h}," in graph
    assert "[top_ret]" in graph
    assert (
        f"[1:v]scale=1080:{ret_h}:force_original_aspect_ratio=decrease:flags=bicubic,"
        f"pad=1080:{ret_h}:(ow-iw)/2:(oh-ih)/2:color=#0a0c10,"
    ) in graph
    assert "[bot_ret]" in graph
    assert f"crop=1080:{ret_h}" not in graph


def test_builtin_retention_simulations_scale_proportionally_at_38pct() -> None:
    _, ret_h = processor.full_retention_heights(38)
    for preset_id in ("spiral_pipe", "ring_escape", "breaker_cluster"):
        sim = retention_bg.create_simulation(preset_id, width=1080, height=ret_h, seed=42)
        assert abs(sim.s - (ret_h / 1000.0)) < 1e-6
        frame = sim.step(1.0 / 30.0)
        assert frame.shape == (ret_h, 1080, 3)
        # Верхняя и нижняя кромки арены не обрезаются — рамка остаётся фоновой.
        assert int(np.max(frame[0])) < 64
        assert int(np.max(frame[-1])) < 64
