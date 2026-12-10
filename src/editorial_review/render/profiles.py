"""稳定视口矩阵。"""

from __future__ import annotations

from dataclasses import dataclass

from ..models import RenderCell


@dataclass(frozen=True)
class ViewportProfile:
    name: str
    width: int
    height: int
    dpr: int
    mobile: bool


VIEWPORT_PROFILES = (
    ViewportProfile("mobile_small_320", 320, 568, 2, True),
    ViewportProfile("mobile_se_375", 375, 667, 2, True),
    ViewportProfile("mobile_std_390", 390, 844, 3, True),
    ViewportProfile("mobile_large_430", 430, 932, 3, True),
    ViewportProfile("desktop_1280", 1280, 800, 1, False),
)


def render_matrix(preset: str = "core") -> list[RenderCell]:
    if preset not in {"core", "full"}:
        raise ValueError("渲染矩阵仅支持core和full")
    return [
        RenderCell(
            f"{profile.name}_{theme}",
            profile.name,
            f"{profile.width}×{profile.height} {theme}",
            profile.width,
            profile.height,
            profile.dpr,
            profile.mobile,
            theme,
            "unavailable",
        )
        for profile in VIEWPORT_PROFILES
        if preset == "full" or profile.width in {320, 390, 1280}
        for theme in ("light", "dark")
    ]
