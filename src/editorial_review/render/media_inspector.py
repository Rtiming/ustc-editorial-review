"""多帧动图拆帧、跨主题白块/对比度分析与全格式多帧二维码检测。

解决静态首帧截图和 cv2.imdecode 无法解码 GIF/APNG/动态 WebP 带来的四大盲区：
1. 渐入型 GIF/WebP 首帧空白或未播完，整页静态截图缺失真实画面；
2. 二维码或关键文字仅在动图后段帧出现，单帧扫描漏检；
3. 透明动图与纯白底图片在微信深色模式（#191919）下的对比度塌陷或刺眼白块；
4. 审校工作台缺少动画关键帧双底色对照与原动图回放依据。
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any

from ..ingest.base import digest, scrub_data, write_private
from ..models import AssetRef
from ..redaction import redact_text

_SHELL_URL_MARKERS = (
    "res.wx.qq.com/t/wx_fed/we-emoji/",
    "res.wx.qq.com/mmbizappmsg/",
    "res.wx.qq.com/mmbizwap/",
    "res.wx.qq.com/tencentvideo/",
)
_MAX_QR_PIXELS = 32_000_000
_MAX_SAMPLE_SCAN = 24
_CONTACT_SHEET_FRAMES = 6


def is_article_image_asset(asset: AssetRef) -> bool:
    """区分正文/封面位图素材与微信壳层样式图标（表情、按钮、视频壳层雪碧图等）。"""
    if asset.extra.get("scope") == "shell":
        return False
    if asset.kind == "cover":
        return True
    mime = (asset.mime_type or "").lower()
    url = asset.original_url or ""
    if mime == "image/svg+xml" or url.startswith("data:"):
        return False
    if not mime.startswith("image/") and asset.kind != "image":
        return False
    if any(marker in url for marker in _SHELL_URL_MARKERS):
        return False
    return bool(asset.block_ids) or asset.extra.get("scope") in {"article", "cover"} or asset.kind == "image"


def _luminance(rgb: Any) -> Any:
    import numpy as np

    values = rgb / 255.0
    linear = np.where(values <= 0.04045, values / 12.92, ((values + 0.055) / 1.055) ** 2.4)
    return linear @ np.array([0.2126, 0.7152, 0.0722])


def _frame_content_metrics(rgba_img: Any) -> tuple[float, float, float]:
    """评估单帧的视觉信息量（边缘梯度能量 + 非底色占比），用于识别空白/渐入首帧与终态峰值帧。"""
    import numpy as np

    thumb = rgba_img.copy()
    thumb.thumbnail((256, 256))
    arr = np.asarray(thumb, dtype=np.float32)
    alpha = arr[..., 3] / 255.0
    rgb = arr[..., :3] * alpha[..., None] + 255.0 * (1.0 - alpha[..., None])
    gray = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    edge_x = np.abs(np.diff(gray, axis=1)).mean() if gray.shape[1] > 1 else 0.0
    edge_y = np.abs(np.diff(gray, axis=0)).mean() if gray.shape[0] > 1 else 0.0
    edge_energy = float(edge_x + edge_y)
    # 以四角中位色作为画布底色，统计偏离底色的有效像素占比
    corners = np.array([rgb[0, 0], rgb[0, -1], rgb[-1, 0], rgb[-1, -1]], dtype=np.float32)
    bg = np.median(corners, axis=0)
    non_bg = float((np.abs(rgb - bg).max(axis=2) >= 18.0).mean())
    score = edge_energy * 2.0 + non_bg * 30.0
    return score, edge_energy, non_bg


def _sample_indices(n_frames: int, max_count: int) -> list[int]:
    if n_frames <= 1:
        return [0]
    if n_frames <= max_count:
        return list(range(n_frames))
    step = (n_frames - 1) / (max_count - 1)
    indices = {0, n_frames - 1}
    for i in range(max_count):
        indices.add(round(i * step))
    return sorted(indices)


def _decode_raster_frames(data: bytes) -> dict[str, Any]:
    """通过 Pillow 解码所有位图格式，顺序推进以正确合成 GIF/WebP/APNG 增量帧。"""
    from PIL import Image

    with Image.open(BytesIO(data)) as im:
        fmt = (im.format or "").upper()
        n_frames = int(getattr(im, "n_frames", 1) or 1)
        loop = im.info.get("loop")
        size = im.size
        scan_indices = set(_sample_indices(n_frames, _MAX_SAMPLE_SCAN))
        durations: list[int] = []
        timestamps_ms: dict[int, int] = {}
        sampled: dict[int, Any] = {}
        elapsed_ms = 0
        for idx in range(n_frames):
            if n_frames > 1:
                im.seek(idx)
            dur = int(im.info.get("duration") or 0)
            timestamps_ms[idx] = elapsed_ms
            durations.append(dur)
            elapsed_ms += dur if dur > 0 else (40 if n_frames > 1 else 0)
            if idx in scan_indices:
                sampled[idx] = im.convert("RGBA")
        return {
            "format": fmt,
            "size": size,
            "n_frames": n_frames,
            "loop": loop,
            "total_duration_ms": elapsed_ms if n_frames > 1 else 0,
            "timestamps_ms": timestamps_ms,
            "sampled_frames": sampled,
        }


def _build_contact_sheet(
    frames: list[tuple[int, int, Any, bool]],
    out_path: Path,
) -> str:
    """生成浅色（#FFFFFF）与深色（#191919）双底色关键帧对照图，便于人工与工作台核查动图全过程。"""
    from PIL import Image, ImageDraw

    if not frames:
        return ""
    max_tile_w = 340
    orig_w, orig_h = frames[0][2].size
    scale = min(1.0, max_tile_w / max(orig_w, 1))
    tile_w = max(80, int(round(orig_w * scale)))
    tile_h = max(48, int(round(orig_h * scale)))
    pad = 12
    header_h = 22
    cols = 2  # 左：浅色底，右：深色底
    sheet_w = pad + cols * (tile_w + pad)
    sheet_h = pad + len(frames) * (header_h + tile_h + pad)
    sheet = Image.new("RGB", (sheet_w, sheet_h), (235, 238, 240))
    draw = ImageDraw.Draw(sheet)

    y = pad
    for idx, ts_ms, rgba, is_peak in frames:
        resized = rgba.resize((tile_w, tile_h), Image.Resampling.LANCZOS) if (tile_w, tile_h) != rgba.size else rgba
        tag = f"f{idx} ({ts_ms / 1000:.2f}s)" + (" [SETTLED]" if is_peak else "")
        for col, (bg_rgb, label_suffix, label_color) in enumerate(
            (
                ((255, 255, 255), "Light #FFF", (30, 35, 40)),
                ((25, 25, 25), "Dark #191919", (20, 45, 70)),
            )
        ):
            x = pad + col * (tile_w + pad)
            draw.text((x + 2, y + 3), f"{tag} · {label_suffix}", fill=label_color)
            backdrop = Image.new("RGBA", (tile_w, tile_h), (*bg_rgb, 255))
            composed = Image.alpha_composite(backdrop, resized).convert("RGB")
            sheet.paste(composed, (x, y + header_h))
            border_color = (0, 120, 80) if is_peak else (180, 186, 192)
            draw.rectangle([x, y + header_h, x + tile_w - 1, y + header_h + tile_h - 1], outline=border_color, width=1)
        y += header_h + tile_h + pad

    buf = BytesIO()
    sheet.save(buf, format="PNG", optimize=True)
    write_private(out_path, buf.getvalue())
    return str(out_path)


def _is_plausible_qr_quad(points: Any) -> bool:
    """过滤人物/风景高纹理区域产生的狭长或极小 OpenCV 误检框，保留近似方正的候选二维码。"""
    import numpy as np

    if points is None:
        return False
    pts = np.asarray(points, dtype=np.float32)
    if pts.ndim == 3:
        quads = pts
    elif pts.ndim == 2 and pts.shape == (4, 2):
        quads = pts[None, ...]
    else:
        return False
    for quad in quads:
        if quad.shape != (4, 2):
            continue
        edges = [float(np.linalg.norm(quad[(i + 1) % 4] - quad[i])) for i in range(4)]
        min_e, max_e = min(edges), max(edges)
        if min_e < 32.0 or max_e / max(min_e, 1e-6) > 1.38:
            continue
        # 计算四边形面积
        x, y = quad[:, 0], quad[:, 1]
        area = 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))
        if area >= 1200.0:
            return True
    return False


def _detect_wechat_miniprogram_code(rgba: Any) -> bool:
    """识别微信小程序码（太阳码/菊花码），弥补 OpenCV 仅能解码标准方形 QR 码的盲区。

    判定依据（多重几何与色彩强特征，避免对普通风景/人物照误报）：
    1. 画面偏白底、近方构图（宽高比 0.65..1.55，尺寸 >= 180px）；
    2. 中下部偏右存在微信官方小程序绿色圆标（G>=140, G-R>=55, G-B>=20）的紧凑连通块；
    3. 图像中心外环存在高对比度放射状圆点高频纹理（梯度能量显著高于平滑背景）。
    """
    import numpy as np

    orig_w, orig_h = rgba.size
    if min(orig_w, orig_h) < 180 or not (0.65 <= orig_w / max(orig_h, 1) <= 1.55):
        return False
    thumb = rgba.copy()
    thumb.thumbnail((360, 360))
    arr = np.asarray(thumb, dtype=np.float32)
    alpha = arr[..., 3] / 255.0
    rgb = arr[..., :3] * alpha[..., None] + 255.0 * (1.0 - alpha[..., None])
    h, w = rgb.shape[:2]

    # 1. 白底为主（小程序码四周留白，全图高亮像素占比较高）
    bright_frac = float(((rgb[..., 0] >= 225) & (rgb[..., 1] >= 225) & (rgb[..., 2] >= 225)).mean())
    if bright_frac < 0.45:
        return False

    # 2. 右下象限（含中下偏右区域）查找微信官方小程序绿标（#07C160 / #2AAE67 附近）
    y0, y1 = int(h * 0.45), int(h * 0.95)
    x0, x1 = int(w * 0.48), int(w * 0.92)
    roi = rgb[y0:y1, x0:x1]
    green_mask = (
        (roi[..., 1] >= 140)
        & (roi[..., 1] - roi[..., 0] >= 55)
        & (roi[..., 1] - roi[..., 2] >= 20)
        & (roi[..., 0] <= 125)
    )
    green_count = int(green_mask.sum())
    roi_area = max(roi.shape[0] * roi.shape[1], 1)
    green_frac = green_count / roi_area
    if not (0.008 <= green_frac <= 0.18):
        return False
    ys, xs = np.nonzero(green_mask)
    gh = int(ys.max() - ys.min() + 1)
    gw = int(xs.max() - xs.min() + 1)
    if min(gw, gh) < 10 or not (0.65 <= gw / max(gh, 1) <= 1.5):
        return False
    # 绿色徽标内部填充致密（近似实心圆盘，排除散落绿叶/草地）
    fill_ratio = green_count / max(gw * gh, 1)
    if fill_ratio < 0.35:
        return False

    # 3. 图像主体区域存在高密度点阵边缘（太阳码放射码点特征）
    gray = 0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]
    cy0, cy1 = int(h * 0.18), int(h * 0.88)
    cx0, cx1 = int(w * 0.14), int(w * 0.86)
    core = gray[cy0:cy1, cx0:cx1]
    if core.size == 0:
        return False
    edge = float(np.abs(np.diff(core, axis=1)).mean() + np.abs(np.diff(core, axis=0)).mean())
    return edge >= 14.0


def _scan_qr_on_frames(frames: list[tuple[int, Any]]) -> dict[str, Any]:
    """对静态图或动图多关键帧执行 Pillow->OpenCV 二维码扫描，避免 cv2.imdecode 不支持 GIF 的报错。"""
    try:
        import cv2
        import numpy as np
        from PIL import Image
    except ImportError:
        return {"status": "unavailable", "detected": False, "decoded": [], "reason": "MissingOpenCV"}

    detector = cv2.QRCodeDetector()
    decoded_values: list[str] = []
    decoded_frames: list[int] = []
    detected_any = False

    for frame_idx, rgba in frames:
        w, h = rgba.size
        if w * h > _MAX_QR_PIXELS:
            return {"status": "unavailable", "detected": False, "decoded": [], "reason": "ImageTooLarge"}
        # 先合成白底再转灰度，兼容透明底二维码（如 PNG/GIF 透明底黑码）
        white = rgba.convert("RGBA")
        bg = Image.new("RGBA", (w, h), (255, 255, 255, 255))
        gray = np.asarray(Image.alpha_composite(bg, white).convert("L"), dtype=np.uint8)
        frame_values: list[str] = []
        points = None
        try:
            found, values, points, _ = detector.detectAndDecodeMulti(gray)
            if found and values is not None:
                frame_values.extend(v for v in values if v)
            if not frame_values:
                val, single_pts, _ = detector.detectAndDecode(gray)
                if val:
                    frame_values.append(val)
                if points is None:
                    points = single_pts
            # 若命中近似方正候选区但首次未解出，尝试二值化/轻度放大复解一次
            if not frame_values and _is_plausible_qr_quad(points):
                _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
                val2, _, _ = detector.detectAndDecode(binary)
                if val2:
                    frame_values.append(val2)
                else:
                    detected_any = True
        except cv2.error:
            continue
        if frame_values:
            detected_any = True
            for v in frame_values:
                cleaned = scrub_data(redact_text(v))
                if cleaned and cleaned not in decoded_values:
                    decoded_values.append(cleaned)
            if frame_idx not in decoded_frames:
                decoded_frames.append(frame_idx)

    if not decoded_values and not detected_any:
        for frame_idx, rgba in frames:
            if _detect_wechat_miniprogram_code(rgba):
                return {
                    "status": "miniprogram_code",
                    "detected": True,
                    "code_kind": "wechat_miniprogram_code",
                    "decoded": [],
                    "detected_frame_indices": [frame_idx],
                }
    status = "decoded" if decoded_values else ("detected" if detected_any else "not_detected")
    result: dict[str, Any] = {"status": status, "detected": detected_any, "decoded": decoded_values}
    if decoded_frames:
        result["decoded_frame_indices"] = decoded_frames
    return result


def _analyze_darkmode_appearance(
    asset: AssetRef, rgba: Any, *, is_animated: bool, peak_frame_index: int
) -> list[dict[str, Any]]:
    """检查单张位图（含动图峰值帧）在深色底（#191919）下的透明对比度塌陷与纯白底白块眩光。"""
    import numpy as np

    findings: list[dict[str, Any]] = []
    thumb = rgba.copy()
    thumb.thumbnail((512, 512))
    arr = np.asarray(thumb, dtype=np.float32)
    alpha = arr[..., 3] / 255.0
    visible = alpha > 0.05
    transparent_fraction = float((alpha < 0.95).mean())

    # 1. 透明素材（PNG / 透明 GIF / 透明 WebP）在深色背景下的对比度塌陷检测
    if visible.any() and (alpha < 0.999).any() and transparent_fraction >= 0.02:
        fg = arr[..., :3][visible]
        opacity = alpha[visible, None]
        ratios: list[float] = []
        for backdrop in (255.0, 25.0):
            bg = float(_luminance(np.full(3, backdrop, dtype=np.float32)))
            mixed = _luminance(fg * opacity + backdrop * (1.0 - opacity))
            contrast = (np.maximum(mixed, bg) + 0.05) / (np.minimum(mixed, bg) + 0.05)
            ratios.append(float(contrast.mean()))
        if ratios[0] >= 3.0 and ratios[1] < 2.0 and ratios[1] / ratios[0] < 0.6:
            findings.append(
                {
                    "kind": "transparent_png_contrast_loss",
                    "asset_id": asset.asset_id,
                    "mime_type": asset.mime_type,
                    "is_animated": is_animated,
                    "inspected_frame": peak_frame_index,
                    "light_mean_contrast": round(ratios[0], 2),
                    "dark_mean_contrast": round(ratios[1], 2),
                    "dark_background": "#191919",
                    "severity": "minor",
                    "title": "透明素材在深色背景下对比度下降",
                    "reason": (
                        f"透明底素材 {asset.asset_id} 在浅色底平均对比度 {ratios[0]:.2f}，"
                        f"在微信深色底（#191919）降至 {ratios[1]:.2f}，深色模式下图标/文字易发暗或融底"
                    ),
                }
            )

    # 2. 不透明纯白底图形/动图/截图/二维码横幅在深色模式下形成的刺眼白块检测
    orig_w, orig_h = rgba.size
    if orig_w >= 200 and orig_h >= 80 and transparent_fraction < 0.05 and asset.kind != "cover":
        # 合成到 #191919 上，确保真正透明边不会误判为白边
        rgb_on_dark = arr[..., :3] * alpha[..., None] + 25.0 * (1.0 - alpha[..., None])
        h, w = rgb_on_dark.shape[:2]
        bw = max(2, min(6, min(h, w) // 20))
        top = rgb_on_dark[:bw, :, :]
        bottom = rgb_on_dark[-bw:, :, :]
        left = rgb_on_dark[:, :bw, :]
        right = rgb_on_dark[:, -bw:, :]

        def white_frac(strip: Any) -> float:
            return float(((strip[..., 0] >= 242) & (strip[..., 1] >= 242) & (strip[..., 2] >= 242)).mean())

        edge_fracs = [white_frac(s) for s in (top, bottom, left, right)]
        border_all = np.concatenate(
            [top.reshape(-1, 3), bottom.reshape(-1, 3), left.reshape(-1, 3), right.reshape(-1, 3)], axis=0
        )
        border_white = float(((border_all[:, 0] >= 242) & (border_all[:, 1] >= 242) & (border_all[:, 2] >= 242)).mean())
        border_std = float(border_all.std())
        interior = rgb_on_dark[bw : max(bw + 1, h - bw), bw : max(bw + 1, w - bw), :]
        non_white_interior = float((interior.min(axis=2) < 235).mean()) if interior.size else 0.0

        # 要求四边均以纯白为主且整体边缘均匀，排除正常全出血人物/风景照片
        if border_white >= 0.88 and min(edge_fracs) >= 0.72 and border_std < 18.0 and non_white_interior >= 0.03:
            findings.append(
                {
                    "kind": "darkmode_white_box_glare",
                    "asset_id": asset.asset_id,
                    "mime_type": asset.mime_type,
                    "is_animated": is_animated,
                    "inspected_frame": peak_frame_index,
                    "border_white_fraction": round(border_white, 3),
                    "size": [orig_w, orig_h],
                    "dark_background": "#191919",
                    "severity": "suggestion",
                    "title": "不透明纯白底素材在深色模式下呈现明显白块",
                    "reason": (
                        f"素材 {asset.asset_id}（{orig_w}x{orig_h}，{'动图' if is_animated else '静图'}）四边纯白占比 "
                        f"{border_white * 100:.1f}%，在微信深色模式（#191919）下会形成高反差纯白矩形框"
                    ),
                }
            )
    return findings


def inspect_media_assets(
    assets: dict[str, tuple[AssetRef, bytes]],
    out_dir: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, bytes], list[dict[str, Any]], list[dict[str, Any]]]:
    """统一执行正文/封面位图素材的多帧动画拆解、终态峰值帧提取、多帧二维码解码与深色适配分析。

    返回:
        animation_inspections: 动图逐项体检结果（含关键帧对照图与原动图路径）
        settled_replacements: {asset_id: png_bytes}，供静态整页回放替代空白/未播完首帧
        qr_scan_results: 全正文/封面图片的多帧二维码扫描结果
        cross_theme_media_findings: 透明对比度塌陷与不透明纯白底深色白块告警
    """
    animation_inspections: list[dict[str, Any]] = []
    settled_replacements: dict[str, bytes] = {}
    qr_scan_results: list[dict[str, Any]] = []
    cross_theme_findings: list[dict[str, Any]] = []

    anim_dir = (out_dir / "animations") if out_dir is not None else None
    qr_cache: dict[str, dict[str, Any]] = {}
    dark_cache: set[str] = set()

    for asset, data in assets.values():
        if not is_article_image_asset(asset):
            continue
        mime = (asset.mime_type or "").lower()
        if not mime.startswith("image/"):
            continue
        content_key = asset.sha256 or digest(data)

        try:
            decoded = _decode_raster_frames(data)
        except Exception as exc:
            qr_scan_results.append(
                {
                    "asset_id": asset.asset_id,
                    "status": "unavailable",
                    "detected": False,
                    "decoded": [],
                    "reason": type(exc).__name__,
                }
            )
            continue

        n_frames: int = decoded["n_frames"]
        sampled: dict[int, Any] = decoded["sampled_frames"]
        timestamps_ms: dict[int, int] = decoded["timestamps_ms"]
        is_animated = n_frames > 1
        peak_idx = 0

        if is_animated:
            scored: dict[int, tuple[float, float, float]] = {
                idx: _frame_content_metrics(frame) for idx, frame in sampled.items()
            }
            max_score = max(v[0] for v in scored.values())
            # 在接近峰值信息量（>=92%）的帧中取最晚一帧，精准命中渐入/绘出动画的完整终态画面
            near_peak = [idx for idx, (sc, _, _) in scored.items() if sc >= 0.92 * max_score]
            peak_idx = max(near_peak) if near_peak else max(scored, key=lambda i: scored[i][0])
            score_0, edge_0, non_bg_0 = scored[0]
            peak_score, peak_edge, peak_non_bg = scored[peak_idx]
            blank_first = bool(
                max_score >= 3.0 and (score_0 < 0.35 * max_score or (edge_0 < 0.25 * peak_edge and peak_edge >= 2.0))
            )

            # 选取最多 6 帧绘制双底色关键帧对照表，必含首帧、峰值帧与尾帧
            key_indices = _sample_indices(n_frames, _CONTACT_SHEET_FRAMES)
            if peak_idx not in key_indices:
                key_indices = sorted({*key_indices[:-1], peak_idx, n_frames - 1})
            sheet_frames: list[tuple[int, int, Any, bool]] = []
            for ki in key_indices:
                # 若 ki 不在 sampled 中，就近取已解码帧
                nearest = ki if ki in sampled else min(sampled, key=lambda x: abs(x - ki))
                sheet_frames.append((nearest, timestamps_ms.get(nearest, 0), sampled[nearest], nearest == peak_idx))
            # 去重保持时间顺序
            dedup_sheet: list[tuple[int, int, Any, bool]] = []
            seen_fi: set[int] = set()
            for item in sheet_frames:
                if item[0] not in seen_fi:
                    seen_fi.add(item[0])
                    dedup_sheet.append(item)

            peak_rgba = sampled[peak_idx]
            settled_png_path = ""
            sheet_path = ""
            animated_copy_path = ""
            if anim_dir is not None:
                anim_dir.mkdir(parents=True, exist_ok=True)
                sheet_path = _build_contact_sheet(dedup_sheet, anim_dir / f"{asset.asset_id}_keyframes.png")
                ext = Path(asset.local_path).suffix if asset.local_path else ".gif"
                orig_copy = anim_dir / f"{asset.asset_id}{ext}"
                write_private(orig_copy, data)
                animated_copy_path = str(orig_copy)
                buf = BytesIO()
                peak_rgba.save(buf, format="PNG", optimize=True)
                settled_bytes = buf.getvalue()
                settled_file = anim_dir / f"{asset.asset_id}_settled.png"
                write_private(settled_file, settled_bytes)
                settled_png_path = str(settled_file)
                # 仅当峰值帧与首帧不同时，在静态页面截图中采用终态峰值帧替代空白/未播完首帧
                if blank_first or peak_idx != 0:
                    settled_replacements[asset.asset_id] = settled_bytes

            import numpy as np

            alpha_arr = np.asarray(peak_rgba, dtype=np.float32)[..., 3] / 255.0
            has_transparency = bool((alpha_arr < 0.99).any())

            animation_inspections.append(
                {
                    "asset_id": asset.asset_id,
                    "format": decoded["format"],
                    "mime_type": asset.mime_type,
                    "width": decoded["size"][0],
                    "height": decoded["size"][1],
                    "byte_size": asset.byte_size or len(data),
                    "occurrence_count": asset.occurrence_count,
                    "block_ids": list(asset.block_ids),
                    "n_frames": n_frames,
                    "total_duration_ms": decoded["total_duration_ms"],
                    "loop": decoded["loop"],
                    "has_transparency": has_transparency,
                    "first_frame_score": round(score_0, 2),
                    "peak_frame_index": peak_idx,
                    "peak_frame_score": round(peak_score, 2),
                    "blank_or_sparse_first_frame": blank_first,
                    "settled_in_static_replay": asset.asset_id in settled_replacements,
                    "sampled_frame_indices": [x[0] for x in dedup_sheet],
                    "keyframe_sheet_path": sheet_path,
                    "settled_frame_path": settled_png_path,
                    "animated_asset_path": animated_copy_path,
                }
            )
            qr_frames = [(x[0], x[2]) for x in dedup_sheet]
            inspect_rgba = peak_rgba
        else:
            inspect_rgba = sampled[0]
            qr_frames = [(0, inspect_rgba)]

        # 跨主题深色检查（覆盖 PNG / GIF / WebP / JPEG，去重同一素材内容哈希）
        if content_key not in dark_cache:
            dark_cache.add(content_key)
            cross_theme_findings.extend(
                _analyze_darkmode_appearance(asset, inspect_rgba, is_animated=is_animated, peak_frame_index=peak_idx)
            )

        # 多帧/单帧二维码解码（同一素材哈希复用结果）
        if content_key not in qr_cache:
            qr_cache[content_key] = _scan_qr_on_frames(qr_frames)
        qr_scan_results.append({"asset_id": asset.asset_id, **qr_cache[content_key]})

    return animation_inspections, settled_replacements, qr_scan_results, cross_theme_findings
