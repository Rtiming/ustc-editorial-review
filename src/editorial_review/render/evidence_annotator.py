"""为审校发现的问题自动生成图文圈注证据截图（红/橙/蓝圆角框 + 编号徽章）。

同时覆盖视觉排版问题（深色遮挡、裁剪、对比度、溢出、白底块、动图/小程序码）与
正文文本/事实/术语/残留占位符问题（精确定位到段内具体短语的 DOM TextRange）。
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from ..ingest.base import write_private
from ..models import VALID_SEVERITIES, AuditIssue, AuditReport, NormalizedDocument, RenderReport
from .playwright_renderer import (
    _BROWSER_ARGS,
    _CSP,
    _ORIGIN,
    _WECHAT,
    _advance_animations,
    _asset_bytes,
    _browser_path,
    _replay,
    _settle,
    _startup,
)

# 按严重度区分圈注框颜色（浅色/深色底均高对比）
_SEVERITY_STYLE: dict[str, tuple[tuple[int, int, int], str]] = {
    "blocker": ((220, 38, 38), "BLOCKER"),
    "major": ((225, 29, 72), "MAJOR"),
    "minor": ((234, 88, 12), "MINOR"),
    "suggestion": ((37, 99, 235), "TIP"),
    "info": ((13, 148, 136), "INFO"),
}

_DARK_PREFERRED_CATEGORIES = frozenset(
    {
        "darkmode_white_box_glare",
        "darkmode_white_bg_containers",
        "transparent_png_contrast_loss",
        "fixed_light_background",
        "darkmode_risks",
    }
)

_VISUAL_ELEMENT_FIRST_CATEGORIES = frozenset(
    {
        "text_box_occlusions",
        "text_overlaps",
        "clipped_text",
        "horizontal_overflows",
        "darkmode_white_bg_containers",
        "whitespace_bands",
        "interactive_svg_smil",
        "auto_svg_smil",
        "scroll_carousel_container",
        "hidden_animated_content",
        "embedded_media_widgets",
        "uncaptioned_images",
        "svg_foreign_object",
        "small_fonts_footer",
    }
)

_NON_DOM_META_FIELDS = frozenset({"digest", "cover", "source_url", "is_original", "aigc", "copyright_stat"})

_LOCATE_TARGET_JS = r"""(req) => {
    const scrollX = window.scrollX || 0;
    const scrollY = window.scrollY || 0;

    function normStr(s) {
        return String(s || "")
            .replace(/[\u200b\u200c\u200d\ufeff]/g, "")
            .replace(/\u00a0/g, " ")
            .replace(/\s+/g, " ")
            .trim();
    }

    function toDocRect(r) {
        if (!r || (r.width <= 0.5 && r.height <= 0.5)) return null;
        return {
            x: r.left + scrollX,
            y: r.top + scrollY,
            w: r.width,
            h: r.height,
        };
    }

    function unionRects(rects) {
        const valid = rects.filter(r => r && r.w > 0.5 && r.h > 0.5);
        if (!valid.length) return null;
        let x1 = Infinity, y1 = Infinity, x2 = -Infinity, y2 = -Infinity;
        for (const r of valid) {
            x1 = Math.min(x1, r.x);
            y1 = Math.min(y1, r.y);
            x2 = Math.max(x2, r.x + r.w);
            y2 = Math.max(y2, r.y + r.h);
        }
        return {x: x1, y: y1, w: Math.max(1, x2 - x1), h: Math.max(1, y2 - y1)};
    }

    function isVisibleElement(el) {
        if (!el || el.nodeType !== 1) return false;
        const st = getComputedStyle(el);
        if (st.display === "none" || st.visibility === "hidden" || Number(st.opacity) === 0) return false;
        const r = el.getBoundingClientRect();
        return r.width > 0.5 && r.height > 0.5;
    }

    function findTextRectInRoot(root, quote, ctxBefore, ctxAfter) {
        const needle = normStr(quote);
        if (!root || !needle) return null;
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        const map = [];
        let norm = "";
        let lastWasSpace = true;
        let node;
        while ((node = walker.nextNode())) {
            const parent = node.parentElement;
            if (!parent) continue;
            const tag = parent.tagName;
            if (tag === "SCRIPT" || tag === "STYLE" || tag === "NOSCRIPT") continue;
            const st = getComputedStyle(parent);
            if (st.display === "none" || st.visibility === "hidden") continue;
            const raw = node.nodeValue || "";
            for (let i = 0; i < raw.length; i++) {
                const ch = raw[i];
                if (ch === "\u200b" || ch === "\u200c" || ch === "\u200d" || ch === "\ufeff") continue;
                const isSpace = /\s|\u00a0/.test(ch);
                if (isSpace) {
                    if (lastWasSpace) continue;
                    norm += " ";
                    map.push({node, offset: i});
                    lastWasSpace = true;
                } else {
                    norm += ch;
                    map.push({node, offset: i});
                    lastWasSpace = false;
                }
            }
        }
        if (norm.endsWith(" ")) {
            norm = norm.slice(0, -1);
            map.pop();
        }
        if (!norm) return null;

        const cb = normStr(ctxBefore || "");
        const ca = normStr(ctxAfter || "");
        let matchIdx = -1;
        // 优先用前后上下文消歧，确保单个标点或短词圈中准确位置
        const probes = [];
        if (cb && ca) probes.push({full: cb + needle + ca, offset: cb.length});
        if (cb) {
            probes.push({full: cb + needle, offset: cb.length});
            if (cb.length > 6) probes.push({full: cb.slice(-6) + needle, offset: 6});
            if (cb.length > 3) probes.push({full: cb.slice(-3) + needle, offset: 3});
        }
        if (ca) {
            probes.push({full: needle + ca, offset: 0});
            if (ca.length > 6) probes.push({full: needle + ca.slice(0, 6), offset: 0});
            if (ca.length > 3) probes.push({full: needle + ca.slice(0, 3), offset: 0});
        }
        for (const p of probes) {
            const idx = norm.indexOf(p.full);
            if (idx >= 0) {
                matchIdx = idx + p.offset;
                break;
            }
            // 上下文拼接处有时多/少一个空格，再尝试带单空格拼接
            if (cb && p.offset > 0) {
                const sp = cb.slice(-Math.min(6, cb.length)) + " " + needle;
                const idx2 = norm.indexOf(sp);
                if (idx2 >= 0) {
                    matchIdx = idx2 + sp.length - needle.length;
                    break;
                }
            }
        }
        if (matchIdx < 0) {
            matchIdx = norm.indexOf(needle);
        }
        // 若 quote 过长或跨块被截断，退而用前 28 字符匹配
        let matchLen = needle.length;
        if (matchIdx < 0 && needle.length > 28) {
            const shortNeedle = needle.slice(0, 28);
            matchIdx = norm.indexOf(shortNeedle);
            matchLen = shortNeedle.length;
        }
        if (matchIdx < 0 || matchIdx + matchLen > map.length) return null;

        const startEntry = map[matchIdx];
        const endEntry = map[matchIdx + matchLen - 1];
        try {
            const range = document.createRange();
            range.setStart(startEntry.node, startEntry.offset);
            range.setEnd(endEntry.node, Math.min(endEntry.offset + 1, endEntry.node.length));
            const rects = Array.from(range.getClientRects()).map(toDocRect).filter(Boolean);
            if (rects.length) {
                return {box: unionRects(rects), rects, source: "text_range"};
            }
            const br = toDocRect(range.getBoundingClientRect());
            if (br) return {box: br, rects: [br], source: "text_range"};
        } catch (_) {}
        return null;
    }

    function querySafe(sel) {
        if (!sel) return null;
        try {
            return document.querySelector(sel);
        } catch (_) {
            return null;
        }
    }

    function findAssetRect(assetId, assetFilename) {
        if (assetId) {
            const imgs = Array.from(document.querySelectorAll(`[data-review-asset="${CSS.escape(assetId)}"]`));
            const vis = imgs.find(isVisibleElement) || imgs[0];
            if (vis) {
                const r = toDocRect(vis.getBoundingClientRect());
                if (r) return {box: r, rects: [r], source: "asset_img"};
            }
        }
        if (assetFilename) {
            const root = document.querySelector("#js_content") || document.body;
            for (const el of root.querySelectorAll("section, div, p, span, a, figure")) {
                const bg = getComputedStyle(el).backgroundImage || "";
                if (bg.includes(assetFilename)) {
                    const r = toDocRect(el.getBoundingClientRect());
                    if (r && r.w >= 16 && r.h >= 16) {
                        return {box: r, rects: [r], source: "asset_bg"};
                    }
                }
            }
        }
        return null;
    }

    const articleRoot = document.querySelector("#js_content") || document.body;
    const area = req.area || "body";

    // 1. 标题区直接锚定微信主标题节点
    if (area === "title") {
        const titleEl = document.querySelector("#activity-name, .rich_media_title, h1");
        if (titleEl) {
            const tr = req.quote ? findTextRectInRoot(titleEl, req.quote, req.context_before, req.context_after) : null;
            if (tr) return tr;
            const r = toDocRect(titleEl.getBoundingClientRect());
            if (r) return {box: r, rects: [r], source: "title_element"};
        }
    }

    // 2. 素材/图片/二维码/小程序码/深色白块类问题优先锚定对应素材节点
    if (req.asset_id || req.asset_filename) {
        const ar = findAssetRect(req.asset_id, req.asset_filename);
        if (ar) return ar;
    }

    // 3. 文本类问题优先在 dom_selector 内精准圈中 quote，找不到再在 #js_content 全文带上下文搜
    const hostEl = querySafe(req.dom_selector);
    if (!req.prefer_element && req.quote) {
        if (hostEl) {
            const tr = findTextRectInRoot(hostEl, req.quote, req.context_before, req.context_after);
            if (tr) return tr;
        }
        if (req.quote.length >= 2 || req.context_before || req.context_after) {
            const trGlobal = findTextRectInRoot(articleRoot, req.quote, req.context_before, req.context_after);
            if (trGlobal) return trGlobal;
        }
    }

    // 4. 视觉元素优先类问题（如深色遮挡、裁剪、溢出、白底容器）优先取 dom_selector 或其内部文字
    if (hostEl) {
        if (req.quote && req.prefer_text_inside_element) {
            const tr = findTextRectInRoot(hostEl, req.quote, req.context_before, req.context_after);
            if (tr) return tr;
        }
        const r = toDocRect(hostEl.getBoundingClientRect());
        if (r) return {box: r, rects: [r], source: "dom_selector"};
    }

    // 5. 兜底：若仍未命中且有 quote（>=3 字），在全文中查找
    if (req.quote && req.quote.length >= 3) {
        const trAny = findTextRectInRoot(articleRoot, req.quote, req.context_before, req.context_after);
        if (trAny) return trAny;
    }

    return null;
}"""


def _load_font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    """优先加载清晰的无衬线字体（支持中文），跨平台无字体时回退 Pillow 默认字体。"""
    candidates = (
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "C:/Windows/Fonts/msyhbd.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/Dengb.ttf",
    )
    for fp in candidates:
        if Path(fp).is_file():
            try:
                return ImageFont.truetype(fp, size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _parse_viewport(vp: str | None) -> tuple[int, int, float] | None:
    if not vp:
        return None
    try:
        dims, rest = vp.split("@", 1)
        w_s, h_s = dims.split("x", 1)
        dpr = float(rest.rstrip("x"))
        return int(w_s), int(h_s), dpr
    except ValueError:
        return None


def _pick_context_spec(issue: AuditIssue) -> tuple[int, int, float, str]:
    """为单条问题挑选最具代表性的圈注视口与深浅色主题。"""
    locs = [issue.location, *issue.related_locations]
    # 明确偏向深色的类别，直接切到深色 390px 移动端以展示真实问题
    if issue.category in _DARK_PREFERRED_CATEGORIES:
        return (390, 844, 2.0, "dark")

    # 若视觉问题在 390x844 下也复现，优先用 390x844（观感更标准）；仅在窄屏 320px 出现时用 320x568
    for loc in locs:
        parsed = _parse_viewport(loc.viewport)
        if parsed and parsed[0] == 390 and loc.color_scheme in ("light", "dark"):
            return (390, 844, 2.0, loc.color_scheme)

    for loc in locs:
        if loc.color_scheme == "dark":
            parsed = _parse_viewport(loc.viewport)
            if parsed and parsed[0] <= 360:
                return (320, 568, 2.0, "dark")
            return (390, 844, 2.0, "dark")

    for loc in locs:
        parsed = _parse_viewport(loc.viewport)
        if parsed and parsed[0] <= 360:
            return (320, 568, 2.0, loc.color_scheme or "light")

    return (390, 844, 2.0, "light")


def _should_skip_issue(issue: AuditIssue) -> bool:
    """过滤无可视 DOM 对应的纯后台元数据项，避免无效查找。"""
    if issue.location.area == "metadata" and issue.location.field_name in _NON_DOM_META_FIELDS:
        return True
    if issue.location.area == "workflow":
        return True
    if issue.category in ("font_levels", "missing_alt", "ingest_image_unavailable"):
        return True
    return False


def _draw_circled_evidence(
    png_bytes: bytes,
    target_vp_rect: dict[str, float],
    *,
    line_rects_vp: list[dict[str, float]] | None,
    dpr: float,
    issue: AuditIssue,
    color_scheme: str,
    viewport_width: int,
    occluder_vp_rect: dict[str, float] | None = None,
) -> bytes:
    """裁剪目标上下文并绘制高对比圆角圈注框 + 不遮挡正文的编号徽章。"""
    base = Image.open(BytesIO(png_bytes)).convert("RGBA")
    img_w, img_h = base.size

    # 换算到物理像素
    tx = target_vp_rect["x"] * dpr
    ty = target_vp_rect["y"] * dpr
    tw = target_vp_rect["w"] * dpr
    th = target_vp_rect["h"] * dpr

    # 极小短语或单字符标点扩大最小视觉圈框，保证一眼可见
    min_box = 22.0 * dpr
    if tw < min_box:
        cx = tx + tw / 2.0
        tx = cx - min_box / 2.0
        tw = min_box
    if th < min_box:
        cy = ty + th / 2.0
        ty = cy - min_box / 2.0
        th = min_box

    pad_box = 5.0 * dpr
    bx1 = max(4.0, tx - pad_box)
    by1 = max(4.0, ty - pad_box)
    bx2 = min(img_w - 4.0, tx + tw + pad_box)
    by2 = min(img_h - 4.0, ty + th + pad_box)

    # 裁剪窗口：保留完整移动端宽度，上下各留充足上下文
    ctx_pad = 120.0 * dpr
    crop_top = int(max(0, round(by1 - ctx_pad)))
    crop_bot = int(min(img_h, round(by2 + ctx_pad)))
    min_h = int(260 * dpr)
    max_h = int(680 * dpr)
    if crop_bot - crop_top < min_h:
        extra = (min_h - (crop_bot - crop_top)) // 2
        crop_top = max(0, crop_top - extra)
        crop_bot = min(img_h, crop_top + min_h)
        crop_top = max(0, crop_bot - min_h)
    if crop_bot - crop_top > max_h:
        crop_top = int(max(0, round(by1 - 60 * dpr)))
        crop_bot = min(img_h, crop_top + max_h)

    cropped = base.crop((0, crop_top, img_w, crop_bot))
    cw, ch = cropped.size
    overlay = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    rgb, sev_tag = _SEVERITY_STYLE.get(issue.severity, ((37, 99, 235), "NOTE"))
    stroke = max(2, int(round(3.0 * dpr)))
    radius = max(4, int(round(6.0 * dpr)))

    # 若有遮挡物矩形（如深色负边距卡片），先画淡灰虚线/浅框示意遮挡边缘
    if occluder_vp_rect:
        ox1 = max(2.0, occluder_vp_rect["x"] * dpr)
        oy1 = max(2.0, occluder_vp_rect["y"] * dpr - crop_top)
        ox2 = min(cw - 2.0, (occluder_vp_rect["x"] + occluder_vp_rect["w"]) * dpr)
        oy2 = min(ch - 2.0, (occluder_vp_rect["y"] + occluder_vp_rect["h"]) * dpr - crop_top)
        if ox2 > ox1 + 4 and oy2 > oy1 + 4:
            draw.rounded_rectangle(
                [ox1, oy1, ox2, oy2],
                radius=max(3, int(4 * dpr)),
                outline=(250, 204, 21, 180),
                width=max(2, int(1.8 * dpr)),
            )

    rx1 = bx1
    ry1 = max(4.0, by1 - crop_top)
    rx2 = bx2
    ry2 = min(ch - 4.0, by2 - crop_top)

    # 若文本跨两行，用逐行浅色荧光底强调精确字符位置，再套外圈圆角框
    if line_rects_vp and 1 < len(line_rects_vp) <= 4:
        for lr in line_rects_vp:
            lx1 = max(4.0, lr["x"] * dpr - 2 * dpr)
            ly1 = max(4.0, lr["y"] * dpr - crop_top - 2 * dpr)
            lx2 = min(cw - 4.0, (lr["x"] + lr["w"]) * dpr + 2 * dpr)
            ly2 = min(ch - 4.0, (lr["y"] + lr["h"]) * dpr - crop_top + 2 * dpr)
            if lx2 > lx1 and ly2 > ly1:
                draw.rounded_rectangle([lx1, ly1, lx2, ly2], radius=int(3 * dpr), fill=(*rgb, 36))
    else:
        draw.rounded_rectangle([rx1, ry1, rx2, ry2], radius=radius, fill=(*rgb, 28))

    # 对比度外描边（防止红/蓝框在同色 banner 上融掉）
    halo = (255, 255, 255, 220) if color_scheme == "dark" else (255, 255, 255, 235)
    draw.rounded_rectangle(
        [max(1.0, rx1 - 2), max(1.0, ry1 - 2), min(cw - 1.0, rx2 + 2), min(ch - 1.0, ry2 + 2)],
        radius=radius + 2,
        outline=halo,
        width=stroke + 2,
    )
    draw.rounded_rectangle([rx1, ry1, rx2, ry2], radius=radius, outline=(*rgb, 255), width=stroke)

    # 绘制编号徽章（优先置于圈框正上方，空间不足时置于圈框下方，不遮挡圈中正文）
    font = _load_font(max(11, int(round(11.0 * dpr))))
    badge_text = f" {issue.issue_id} · {sev_tag} "
    tb = draw.textbbox((0, 0), badge_text, font=font)
    text_w = tb[2] - tb[0]
    text_h = tb[3] - tb[1]
    pad_x = int(5 * dpr)
    pad_y = int(3 * dpr)
    badge_w = text_w + pad_x * 2
    badge_h = text_h + pad_y * 2

    badge_x = min(max(6.0, rx1), max(6.0, cw - badge_w - 6.0))
    gap = int(5 * dpr)
    if ry1 - badge_h - gap >= 6:
        badge_y = ry1 - badge_h - gap
    elif ry2 + gap + badge_h <= ch - 6:
        badge_y = ry2 + gap
    else:
        badge_y = max(6.0, min(ch - badge_h - 6.0, ry1 + 4))

    draw.rounded_rectangle(
        [badge_x, badge_y, badge_x + badge_w, badge_y + badge_h],
        radius=int(5 * dpr),
        fill=(*rgb, 245),
        outline=(255, 255, 255, 230),
        width=max(1, int(1.2 * dpr)),
    )
    draw.text(
        (badge_x + pad_x - tb[0], badge_y + pad_y - tb[1]),
        badge_text,
        font=font,
        fill=(255, 255, 255, 255),
    )

    # 右上角绘制小型色系/视口标记（如 DARK 390px / LIGHT 390px）
    tag_font = _load_font(max(10, int(round(10.5 * dpr))))
    mode_text = f" {'DARK' if color_scheme == 'dark' else 'LIGHT'} {viewport_width}px "
    mb = draw.textbbox((0, 0), mode_text, font=tag_font)
    mw = (mb[2] - mb[0]) + int(8 * dpr)
    mh = (mb[3] - mb[1]) + int(6 * dpr)
    mx = cw - mw - int(8 * dpr)
    my = int(8 * dpr)
    # 避免与主徽章重叠：若右上角冲突则放到右下角
    if mx < badge_x + badge_w + 6 and my < badge_y + badge_h + 6 and badge_y < my + mh + 6:
        my = ch - mh - int(8 * dpr)
    pill_bg = (30, 41, 59, 215) if color_scheme == "light" else (241, 245, 249, 220)
    pill_fg = (255, 255, 255, 255) if color_scheme == "light" else (15, 23, 42, 255)
    draw.rounded_rectangle([mx, my, mx + mw, my + mh], radius=int(4 * dpr), fill=pill_bg)
    draw.text((mx + int(4 * dpr) - mb[0], my + int(3 * dpr) - mb[1]), mode_text, font=tag_font, fill=pill_fg)

    out_img = Image.alpha_composite(cropped, overlay).convert("RGB")
    buf = BytesIO()
    out_img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _annotate_fallback_asset_image(asset_path: Path, issue: AuditIssue, color_scheme: str) -> bytes | None:
    """当问题关联图片未在正文 DOM 出现（如独立封面图）时，直接为素材加圈注边框。"""
    if not asset_path.is_file():
        return None
    try:
        with Image.open(asset_path) as raw:
            im = raw.convert("RGBA")
    except OSError:
        return None
    max_side = 760
    if max(im.size) > max_side:
        im.thumbnail((max_side, max_side))
    pad = 44
    bg = (25, 25, 25, 255) if color_scheme == "dark" else (248, 248, 248, 255)
    canvas = Image.new("RGBA", (im.width + pad * 2, im.height + pad * 2 + 28), bg)
    canvas.paste(im, (pad, pad + 24), im)
    draw = ImageDraw.Draw(canvas)
    rgb, sev_tag = _SEVERITY_STYLE.get(issue.severity, ((37, 99, 235), "NOTE"))
    draw.rounded_rectangle(
        [pad - 4, pad + 20, pad + im.width + 4, pad + 24 + im.height + 4],
        radius=8,
        outline=(*rgb, 255),
        width=5,
    )
    font = _load_font(20)
    label = f" {issue.issue_id} · {sev_tag} "
    tb = draw.textbbox((0, 0), label, font=font)
    bw = (tb[2] - tb[0]) + 14
    bh = (tb[3] - tb[1]) + 10
    draw.rounded_rectangle([pad - 4, 14, pad - 4 + bw, 14 + bh], radius=6, fill=(*rgb, 245))
    draw.text((pad + 3 - tb[0], 19 - tb[1]), label, font=font, fill=(255, 255, 255, 255))
    buf = BytesIO()
    canvas.convert("RGB").save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _load_settled_replacements(render_report: RenderReport, out_dir: Path) -> tuple[dict[str, bytes], dict[str, int]]:
    replacements: dict[str, bytes] = {}
    frame_map: dict[str, int] = {}
    for item in render_report.animation_inspections:
        if not item.get("settled_in_static_replay"):
            continue
        aid = item.get("asset_id")
        rel = item.get("settled_frame_path")
        if not aid or not rel:
            continue
        fp = (out_dir / rel).resolve()
        if fp.is_file():
            try:
                replacements[aid] = fp.read_bytes()
                frame_map[aid] = int(item.get("peak_frame_index") or 0)
            except OSError:
                continue
    return replacements, frame_map


def annotate_report_evidence(
    doc: NormalizedDocument,
    render_report: RenderReport | None,
    report: AuditReport,
    out_dir: str | Path,
    *,
    max_annotations: int = 60,
) -> list[str]:
    """为审校报告中的问题生成圈注截图（写入 out_dir/evidence/<issue_id>.png），
    并把相对路径写回 issue.location.screenshot_ref 与 issue.evidence["annotated_evidence_path"]。"""
    if not doc.sanitized_html_path or not report.issues:
        return []
    if render_report is None or not any(c.status in ("ok", "partial") for c in render_report.cells):
        return []

    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        return []

    out = Path(out_dir).resolve()
    ev_dir = out / "evidence"
    ev_dir.mkdir(parents=True, exist_ok=True)

    # 按严重度优先排序（blocker -> major -> minor -> suggestion -> info）
    ordered_issues = sorted(
        (i for i in report.issues if not _should_skip_issue(i)),
        key=lambda x: (VALID_SEVERITIES.index(x.severity), x.location.paragraph_index or 0, x.issue_id),
    )[:max_annotations]
    if not ordered_issues:
        return []

    # 按需分组视口上下文（通常仅需 1~2 个页面：390px light 和 390px dark）
    grouped: dict[tuple[int, int, float, str], list[AuditIssue]] = {}
    for issue in ordered_issues:
        spec = _pick_context_spec(issue)
        grouped.setdefault(spec, []).append(issue)

    assets = _asset_bytes(doc)
    asset_filename_by_id = {aid: Path(asset.local_path).name for aid, (asset, _) in assets.items() if asset.local_path}
    settled_replacements, settled_frames = _load_settled_replacements(render_report, out)
    markup = Path(doc.sanitized_html_path).read_text(encoding="utf-8")
    html, served, _ = _replay(doc, markup, assets, settled_replacements, settled_frames)
    wechat = doc.source_kind in _WECHAT
    article_url = f"{_ORIGIN}/article"
    created: list[str] = []

    try:
        with sync_playwright() as playwright:
            executable = _browser_path(playwright)
            browser = playwright.chromium.launch(
                executable_path=executable,
                headless=True,
                args=_BROWSER_ARGS,
                proxy={"server": "http://127.0.0.1:0", "bypass": "<-loopback>"},
            )
            try:
                for (vw, vh, dpr, scheme), issues_in_ctx in grouped.items():
                    context = browser.new_context(
                        viewport={"width": vw, "height": vh},
                        device_scale_factor=dpr,
                        is_mobile=True,
                        has_touch=True,
                        color_scheme=scheme,
                        service_workers="block",
                        accept_downloads=False,
                        offline=True,
                    )

                    def intercept(route) -> None:
                        url = route.request.url
                        if route.request.method != "GET":
                            route.abort()
                        elif url == article_url and route.request.resource_type == "document":
                            route.fulfill(
                                status=200,
                                content_type="text/html; charset=utf-8",
                                body=html,
                                headers={"Content-Security-Policy": _CSP, "Referrer-Policy": "no-referrer"},
                            )
                        elif url in served:
                            asset, body = served[url]
                            route.fulfill(
                                status=200,
                                content_type=asset.mime_type or "application/octet-stream",
                                body=body,
                                headers={
                                    "X-Content-Type-Options": "nosniff",
                                    "Content-Security-Policy": "default-src 'none'; sandbox",
                                },
                            )
                        else:
                            route.abort()

                    try:
                        context.route("**/*", intercept)
                        if hasattr(context, "route_web_socket"):
                            context.route_web_socket("**/*", lambda ws: ws.close())
                        page = context.new_page()
                        page.set_default_timeout(8000)
                        page.goto(article_url, wait_until="domcontentloaded", timeout=12000)
                        if wechat:
                            _startup(page, scheme)
                        _settle(page, vh)
                        _advance_animations(page)
                        page.evaluate("window.scrollTo({top: 0, left: 0, behavior: 'instant'})")

                        for issue in issues_in_ctx:
                            loc = issue.location
                            asset_id = loc.asset_id or issue.evidence.get("asset_id")
                            req = {
                                "area": loc.area,
                                "dom_selector": loc.dom_selector,
                                "quote": loc.quote or issue.before or "",
                                "context_before": loc.context_before,
                                "context_after": loc.context_after,
                                "asset_id": asset_id,
                                "asset_filename": asset_filename_by_id.get(asset_id) if asset_id else None,
                                "prefer_element": issue.category in _VISUAL_ELEMENT_FIRST_CATEGORIES,
                                "prefer_text_inside_element": issue.category
                                in ("text_box_occlusions", "clipped_text", "low_contrast"),
                            }
                            located = page.evaluate(_LOCATE_TARGET_JS, req)

                            # 若 DOM 未直接定位但视觉探针记录了同视口坐标，回退使用探针 bbox
                            if not located and loc.bbox and len(loc.bbox) == 4:
                                matching_vp = next(
                                    (
                                        cand
                                        for cand in [loc, *issue.related_locations]
                                        if cand.bbox
                                        and len(cand.bbox) == 4
                                        and (_parse_viewport(cand.viewport) or (0,))[0] == vw
                                    ),
                                    None,
                                )
                                if matching_vp and matching_vp.bbox:
                                    bx, by, bw, bh = matching_vp.bbox
                                    if bw > 0 and bh > 0:
                                        located = {
                                            "box": {"x": float(bx), "y": float(by), "w": float(bw), "h": float(bh)},
                                            "rects": [],
                                            "source": "probe_bbox",
                                        }

                            png_out: bytes | None = None
                            if located and located.get("box"):
                                box = located["box"]
                                scroll_target = max(0, int(round(box["y"] + box["h"] / 2.0 - vh / 2.0)))
                                actual_scroll = page.evaluate(
                                    """(y) => {
                                        window.scrollTo({top: y, left: 0, behavior: 'instant'});
                                        return {x: window.scrollX || 0, y: window.scrollY || 0};
                                    }""",
                                    scroll_target,
                                )
                                sx = float(actual_scroll["x"])
                                sy = float(actual_scroll["y"])
                                vp_box = {
                                    "x": float(box["x"]) - sx,
                                    "y": float(box["y"]) - sy,
                                    "w": float(box["w"]),
                                    "h": float(box["h"]),
                                }
                                # 若元素完全位于可视画布之外（如被负坐标移出屏外），不输出错位圈注图
                                if (
                                    vp_box["y"] + vp_box["h"] <= 0
                                    or vp_box["y"] >= vh
                                    or vp_box["x"] + vp_box["w"] <= 0
                                    or vp_box["x"] >= vw
                                ):
                                    continue
                                line_rects_vp = [
                                    {
                                        "x": float(r["x"]) - sx,
                                        "y": float(r["y"]) - sy,
                                        "w": float(r["w"]),
                                        "h": float(r["h"]),
                                    }
                                    for r in (located.get("rects") or [])
                                ]
                                # 遮挡物（如深色卡片）一并标出边缘便于定位
                                occ_vp = None
                                occ_sel = issue.evidence.get("occluder_selector")
                                if occ_sel:
                                    occ_raw = page.evaluate(
                                        """(sel) => {
                                            try {
                                                const el = document.querySelector(sel);
                                                if (!el) return null;
                                                const r = el.getBoundingClientRect();
                                                return {x: r.left, y: r.top, w: r.width, h: r.height};
                                            } catch (_) { return null; }
                                        }""",
                                        occ_sel,
                                    )
                                    if occ_raw and occ_raw.get("w", 0) > 2 and occ_raw.get("h", 0) > 2:
                                        occ_vp = occ_raw

                                raw_png = page.screenshot(animations="allow", timeout=8000)
                                png_out = _draw_circled_evidence(
                                    raw_png,
                                    vp_box,
                                    line_rects_vp=line_rects_vp,
                                    dpr=dpr,
                                    issue=issue,
                                    color_scheme=scheme,
                                    viewport_width=vw,
                                    occluder_vp_rect=occ_vp,
                                )
                            elif asset_id and doc.snapshot_dir and asset_id in assets:
                                asset_obj = assets[asset_id][0]
                                if asset_obj.local_path:
                                    png_out = _annotate_fallback_asset_image(
                                        Path(doc.snapshot_dir) / asset_obj.local_path,
                                        issue,
                                        scheme,
                                    )

                            if png_out:
                                rel_path = f"evidence/{issue.issue_id}.png"
                                write_private(out / rel_path, png_out)
                                ev_copy = dict(issue.evidence)
                                if loc.screenshot_ref and loc.screenshot_ref != rel_path:
                                    ev_copy.setdefault("original_screenshot_ref", loc.screenshot_ref)
                                loc.screenshot_ref = rel_path
                                ev_copy["annotated_evidence_path"] = rel_path
                                ev_copy["annotated_viewport"] = f"{vw}x{vh}@{dpr:g}x"
                                ev_copy["annotated_color_scheme"] = scheme
                                issue.evidence = ev_copy
                                created.append(rel_path)
                    finally:
                        context.close()
            finally:
                browser.close()
    except (Error, OSError, ValueError):
        return created

    return created
