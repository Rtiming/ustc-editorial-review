"""Chromium虚拟同源回放、像素对比和离线二维码检测。"""

from __future__ import annotations

import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bs4 import BeautifulSoup

from ..ingest.base import CSS_IMPORT, CSS_URL, digest, safe_url, scrub_data, write_private
from ..ingest.wechat_mp import resource_url
from ..models import AssetRef, NormalizedDocument, RenderCell, RenderReport
from .media_inspector import inspect_media_assets
from .profiles import render_matrix

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page, Playwright, Route

_ORIGIN = "https://mp.weixin.qq.com/review-replay"
_DARK_SCRIPT = re.compile(
    r"(?:(?:[.\"']|\b)Darkmode(?:[\"']?\s*[=:\]]|\s*\.\s*(?:run|extend)\b)"
    r"|\bDarkmode\b[\s\S]*?\bshowFirstPage\b)"
)
_WECHAT = {"wechat_mp_preview", "wechat_mp_article"}
_BROWSER_ARGS = [
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-domain-reliability",
    "--disable-quic",
    "--host-resolver-rules=MAP * ~NOTFOUND",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--proxy-bypass-list=<-loopback>",
]
_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline' https://mp.weixin.qq.com; "
    "img-src https://mp.weixin.qq.com data:; font-src https://mp.weixin.qq.com data:; "
    "connect-src 'none'; frame-src 'none'; worker-src 'none'; "
    "form-action 'none'; base-uri 'none'; object-src 'none'"
)


def _browser_path(playwright: Playwright) -> str:
    candidates: list[str] = []
    env_browser = os.environ.get("EDITORIAL_BROWSER_PATH", "").strip()
    if env_browser:
        candidates.append(env_browser)
    pw_exec = getattr(playwright.chromium, "executable_path", "") or ""
    if pw_exec:
        candidates.append(pw_exec)
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "")
        prog_files = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        prog_x86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        candidates.extend(
            [
                str(Path(prog_files) / "Google/Chrome/Application/chrome.exe"),
                str(Path(prog_x86) / "Google/Chrome/Application/chrome.exe"),
                str(Path(local_app) / "Google/Chrome/Application/chrome.exe") if local_app else "",
                str(Path(prog_x86) / "Microsoft/Edge/Application/msedge.exe"),
                str(Path(prog_files) / "Microsoft/Edge/Application/msedge.exe"),
            ]
        )
    elif sys.platform == "darwin":
        candidates.extend(
            [
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            ]
        )
    else:
        for exe in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(exe)
            if found:
                candidates.append(found)
    for path in candidates:
        if path and Path(path).is_file() and (sys.platform == "win32" or os.access(path, os.X_OK)):
            return path
    raise FileNotFoundError("未找到Playwright Chromium、Google Chrome或Microsoft Edge")


def find_browser_executable() -> str:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        return _browser_path(playwright)


def _asset_bytes(doc: NormalizedDocument) -> dict[str, tuple[AssetRef, bytes]]:
    if not doc.snapshot_dir:
        return {}
    root = Path(doc.snapshot_dir).resolve()
    data = {}
    for asset in doc.assets:
        if asset.status != "downloaded" or not asset.local_path:
            continue
        path = (root / asset.local_path).resolve()
        if not path.is_relative_to(root):
            continue
        try:
            body = path.read_bytes()
        except OSError:
            continue
        if asset.sha256 and digest(body) != asset.sha256:
            continue
        data[asset.asset_id] = (asset, body)
    return data


def _replay(
    doc: NormalizedDocument,
    markup: str,
    assets: dict[str, tuple[AssetRef, bytes]],
    settled_replacements: dict[str, bytes] | None = None,
    settled_frames: dict[str, int] | None = None,
) -> tuple[str, dict[str, tuple[AssetRef, bytes]], bool]:
    soup = BeautifulSoup(markup, "html.parser")
    base = doc.extra.get("base_url", "")
    wechat = doc.source_kind in _WECHAT
    replacements = settled_replacements or {}
    frame_map = settled_frames or {}
    mapping = {
        key: f"{_ORIGIN}/assets/{Path(asset.local_path).name}"
        for asset, _ in assets.values()
        if asset.local_path
        for key in (asset.url_hash, asset.original_url)
    }

    def map_url(url: str, relative_to: str) -> str:
        if url.startswith(("#", "data:")):
            if url.startswith("data:"):
                return mapping.get(digest(url.encode()), url)
            return url
        absolute = resource_url(url, relative_to)
        return mapping.get(digest(absolute.encode())) or mapping.get(safe_url(absolute)) or absolute

    def rewrite_css(text: str, relative_to: str) -> str:
        text = CSS_URL.sub(lambda m: f"{m[1]}{m[2]}{map_url(m[3], relative_to)}{m[2]}{m[4]}", text)
        return CSS_IMPORT.sub(lambda m: f"{m[1]}{m[2]}{map_url(m[3], relative_to)}{m[2]}", text)

    served = {}
    for asset, data in assets.values():
        if asset.local_path is None:
            continue
        url = mapping[asset.url_hash]
        if asset.mime_type == "text/css":
            data = rewrite_css(
                data.decode("utf-8", errors="replace"), asset.extra.get("base_url", asset.original_url)
            ).encode()
        elif asset.asset_id in replacements:
            # 对多帧动图（特别是渐入/首帧空白 GIF）在静态页面截图中回放其终态峰值帧，避免停在空白首帧；
            # 原始动图与双底色关键帧对照图仍完整保留在 animations/ 目录与 HTML 工作台。
            settled_asset = AssetRef.from_dict(asset.to_dict())
            settled_asset.mime_type = "image/png"
            served[url] = (settled_asset, replacements[asset.asset_id])
            continue
        served[url] = (asset, data)
    if not soup.find("html"):
        # 片段也需要同源文档和正常的手机viewport。
        soup = BeautifulSoup(f"<!doctype html><html><head></head><body>{soup}</body></html>", "html.parser")
    if soup.head is None:
        soup.html.insert(0, soup.new_tag("head"))
    if soup.select_one('meta[name="viewport"]') is None:
        viewport = soup.new_tag("meta", attrs={"name": "viewport", "content": "width=device-width, initial-scale=1"})
        soup.head.append(viewport)
    for node in soup.select("base, meta[http-equiv], script[src]"):
        node.decompose()
    for node in soup.select("link[rel]"):
        if set(node.get("rel", [])).intersection(
            {"dns-prefetch", "preconnect", "prefetch", "prerender", "modulepreload"}
        ):
            node.decompose()
    kept = 0
    for node in soup.find_all("script"):
        text = node.string or ""
        # 保留转换引擎和原启动分支，去除账号、分享、统计等回放无关脚本。
        if wechat and _DARK_SCRIPT.search(text):
            node.attrs.pop("nonce", None)
            kept += 1
        else:
            node.decompose()
    for node in soup.find_all(True):
        for key in list(node.attrs):
            if key.startswith("on") or key in {"ping", "integrity"}:
                del node[key]
        if node.has_attr("style"):
            node["style"] = rewrite_css(str(node["style"]), base)
        if node.name == "style" and node.string:
            node.string.replace_with(rewrite_css(node.string, base))
        if node.name == "link" and node.get("href"):
            node["href"] = map_url(str(node["href"]), base)
        if node.name == "img":
            url = node.get("data-src") or node.get("src")
            if url:
                target = map_url(str(url), base)
                node["src"] = target
                if node.has_attr("data-src"):
                    node["data-src"] = target
                if target in served:
                    aid = served[target][0].asset_id
                    node["data-review-asset"] = aid
                    if aid in frame_map:
                        node["data-review-animated"] = "true"
                        node["data-review-settled-frame"] = str(frame_map[aid])
                if node.get("data-src") or target in served:
                    node.attrs.pop("srcset", None)
                node["loading"] = "eager"
        if node.name == "image":
            for attribute in ("href", "xlink:href"):
                if node.get(attribute):
                    node[attribute] = map_url(str(node[attribute]), base)
    # 静态补全微信头部在纯离线回放中被剥离的运行时字段（时间、IP 属地），仅填只读文本，不执行外源脚本
    if wechat:
        pub_node = soup.select_one("#publish_time")
        if pub_node is not None and not pub_node.get_text(strip=True):
            stamp = doc.metadata.publish_time_iso or doc.metadata.create_time_iso or ""
            if stamp:
                pub_node.string = stamp[:16].replace("T", " ")
        ip_node = soup.select_one("#js_ip_wording")
        if ip_node is not None and not ip_node.get_text(strip=True):
            prov = doc.metadata.ip_wording.get("provinceName") or doc.metadata.ip_wording.get("province_name") or ""
            if prov:
                ip_node.string = str(prov)
        # 隐藏微信评论/举报/负反馈/跳转扫码等非正文壳层浮窗；将临时预览提示条改为静态流排布，
        # 使其在首屏诚实展示预览提示，同时不在下滚切片时遮挡正文人物与标题。
        for shell_sel in (
            "#js_article_bottom_bar",
            ".rich_media_tool",
            ".js_negative_feedback_dialog",
            "#js_pc_qr_code",
            ".qr_code_pc_outer",
            ".weui-half-screen-dialog",
            "#js_jump_wx_qrcode_dialog",
        ):
            for snode in soup.select(shell_sel):
                snode["style"] = (str(snode.get("style", "")) + ";display:none !important;").lstrip(";")
        for tip_sel in ("#js_preview_tips", ".rich_media_top_tips", ".tips_global", "#js_top_ad_area"):
            for tnode in soup.select(tip_sel):
                tnode["style"] = (str(tnode.get("style", "")) + ";position:static !important;").lstrip(";")
    # picture可能优先选用未缓存的source，已归档的img则以快照中的主资源回放。
    for picture in soup.find_all("picture"):
        if picture.select_one("img[data-review-asset]"):
            for node in picture.find_all("source"):
                node.decompose()
    return str(soup), served, bool(kept)


def _startup(page: Page, color_scheme: str) -> dict[str, Any]:
    return page.evaluate(
        """async (theme) => {
            const root = document.querySelector("#js_content");
            if (!root) return {attempted: false, recovered: false};
            const hidden = () => {
                const style = getComputedStyle(root);
                return style.visibility === "hidden" || +style.opacity === 0;
            };
            if (!hidden() || !window.Darkmode) return {attempted: false, recovered: false};
            let invoked = false;
            try {
                const engine = window.Darkmode;
                if (typeof engine.run === "function") {
                    const options = {mode: theme, defaultDarkTextColor: "#989898", defaultDarkBgColor: ""};
                    if (typeof window.DomFilter === "function" && typeof engine.extend === "function") {
                        engine.extend([window.DomFilter()]);
                    }
                    await Promise.race([
                        Promise.resolve(engine.run(root.querySelectorAll("*"), options)),
                        new Promise(resolve => setTimeout(resolve, 800)),
                    ]);
                    invoked = true;
                }
            } catch (_) {
                // 显示正文用于保留结构证据，运行状态仍由计算样式核对。
            }
            root.style.setProperty("visibility", "visible", "important");
            root.style.setProperty("opacity", "1", "important");
            return {attempted: true, invoked, recovered: !hidden()};
        }""",
        color_scheme,
    )


def _settle(page: Page, height: int) -> None:
    page.evaluate(
        """async (step) => {
            const imageReady = () => Promise.allSettled(Array.from(document.images, image => image.decode()));
            await Promise.race([imageReady(), new Promise(resolve => setTimeout(resolve, 1000))]);
            const bottom = Math.max(0, document.documentElement.scrollHeight - innerHeight);
            const distance = Math.max(step * 0.85, Math.ceil(bottom / 45));
            for (let y = 0; y < bottom; y += distance) {
                scrollTo({top: y, behavior: "instant"});
                await new Promise(requestAnimationFrame);
            }
            scrollTo({top: bottom, behavior: "instant"});
            await new Promise(requestAnimationFrame);
            await Promise.race([imageReady(), new Promise(resolve => setTimeout(resolve, 800))]);
            scrollTo({top: 0, left: 0, behavior: "instant"});
            await Promise.race([document.fonts.ready, new Promise(resolve => setTimeout(resolve, 600))]);
        }""",
        height,
    )


def _advance_animations(page: Page) -> dict[str, int]:
    """将自动播放的 CSS Web Animations 与 SVG SMIL 时间轴推进到稳定中/终态并暂停，
    避免 Playwright 截图冻结在空白首帧或渐入中途。"""
    return page.evaluate(
        r"""() => {
            const root = document.querySelector("#js_content") || document.body;
            let cssSettled = 0;
            if (typeof document.getAnimations === "function") {
                for (const anim of document.getAnimations()) {
                    const target = anim.effect?.target;
                    if (!target || !root.contains(target)) continue;
                    try {
                        const timing = anim.effect.getComputedTiming ? anim.effect.getComputedTiming() : anim.effect.getTiming();
                        const endTime = typeof timing.endTime === "number" && Number.isFinite(timing.endTime) ? timing.endTime : null;
                        const dur = typeof timing.duration === "number" && Number.isFinite(timing.duration) ? timing.duration : 1000;
                        anim.pause();
                        anim.currentTime = endTime !== null ? endTime : Math.max(0, dur * 0.5);
                        cssSettled++;
                    } catch (_) {}
                }
            }
            let svgSettled = 0;
            for (const svg of root.querySelectorAll("svg")) {
                const smils = svg.querySelectorAll("animate, animateTransform, animateMotion, set");
                if (!smils.length) continue;
                const hasAuto = [...smils].some(node => !/click|touch|mousedown|pointerdown/i.test(node.getAttribute("begin") || ""));
                if (!hasAuto) continue;
                try {
                    let maxSec = 1.5;
                    for (const node of smils) {
                        const dur = (node.getAttribute("dur") || "").trim();
                        const m = dur.match(/^([\d.]+)\s*(ms|s)?$/i);
                        if (m) {
                            const sec = m[2]?.toLowerCase() === "ms" ? Number(m[1]) / 1000 : Number(m[1]);
                            if (Number.isFinite(sec) && sec > 0 && sec < 30) maxSec = Math.max(maxSec, sec);
                        }
                    }
                    if (typeof svg.pauseAnimations === "function") svg.pauseAnimations();
                    if (typeof svg.setCurrentTime === "function") svg.setCurrentTime(maxSec);
                    svgSettled++;
                } catch (_) {}
            }
            return {css_settled: cssSettled, svg_settled: svgSettled};
        }"""
    )


def _capture_interactive_states(
    page: Page,
    cell: RenderCell,
    out_dir: Path,
    probes_data: dict[str, Any],
) -> list[dict[str, Any]]:
    """对交互式 SVG SMIL（click/touch 触发）及横向/纵向内滚轮播容器执行前后态实测截图。"""
    dyn = probes_data.get("dynamic_components") or {}
    findings: list[dict[str, Any]] = []
    anim_dir = out_dir / "animations"
    captured = 0

    # 1. 交互式点击展开 SVG（begin="click" 等）
    seen_svgs: set[str] = set()
    for smil in dyn.get("svg_smil_animations", []):
        if not smil.get("interactive") or captured >= 2:
            continue
        svg_sel = smil.get("parent_svg_selector")
        if not svg_sel or svg_sel in seen_svgs:
            continue
        seen_svgs.add(svg_sel)
        try:
            loc = page.locator(svg_sel).first
            loc.scroll_into_view_if_needed(timeout=3000)
            page.wait_for_timeout(120)
            anim_dir.mkdir(parents=True, exist_ok=True)
            before_path = anim_dir / f"{cell.cell_id}_interactive_svg_{len(seen_svgs):02d}_before.png"
            after_path = anim_dir / f"{cell.cell_id}_interactive_svg_{len(seen_svgs):02d}_after.png"
            write_private(before_path, page.screenshot(animations="allow", timeout=8000))
            box = loc.bounding_box()
            if box and box["width"] > 2 and box["height"] > 2:
                page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                page.wait_for_timeout(450)
                page.evaluate(
                    """(sel) => {
                        const svg = document.querySelector(sel);
                        if (svg && typeof svg.setCurrentTime === "function") {
                            try { svg.setCurrentTime((svg.getCurrentTime ? svg.getCurrentTime() : 0) + 1.5); } catch (_) {}
                        }
                    }""",
                    svg_sel,
                )
            write_private(after_path, page.screenshot(animations="allow", timeout=8000))
            captured += 1
            findings.append(
                {
                    "kind": "interactive_svg_state_capture",
                    "cell_id": cell.cell_id,
                    "selector": svg_sel,
                    "trigger": smil.get("begin", "click"),
                    "before_screenshot": str(before_path),
                    "after_screenshot": str(after_path),
                    "text_preview": smil.get("text", ""),
                }
            )
        except Exception:
            continue

    # 2. 内滚轮播/滑动卡片容器（overflow-x/y: auto|scroll）
    for idx, sc in enumerate(dyn.get("scroll_containers", []), 1):
        if captured >= 4:
            break
        sel = sc.get("selector")
        if not sel:
            continue
        try:
            loc = page.locator(sel).first
            loc.scroll_into_view_if_needed(timeout=3000)
            page.wait_for_timeout(120)
            anim_dir.mkdir(parents=True, exist_ok=True)
            start_path = anim_dir / f"{cell.cell_id}_carousel_{idx:02d}_start.png"
            end_path = anim_dir / f"{cell.cell_id}_carousel_{idx:02d}_end.png"
            write_private(start_path, page.screenshot(animations="allow", timeout=8000))
            page.evaluate(
                """(sel) => {
                    const el = document.querySelector(sel);
                    if (el) {
                        el.scrollLeft = el.scrollWidth;
                        el.scrollTop = el.scrollHeight;
                    }
                }""",
                sel,
            )
            page.wait_for_timeout(120)
            write_private(end_path, page.screenshot(animations="allow", timeout=8000))
            captured += 1
            findings.append(
                {
                    "kind": "scroll_carousel_state_capture",
                    "cell_id": cell.cell_id,
                    "selector": sel,
                    "axis": sc.get("axis"),
                    "hidden_ratio": sc.get("hidden_ratio"),
                    "before_screenshot": str(start_path),
                    "after_screenshot": str(end_path),
                    "text_preview": sc.get("text", ""),
                }
            )
        except Exception:
            continue
    return findings


def _screenshots(page: Page, cell: RenderCell, out_dir: Path, max_slices: int) -> None:
    def capture(name: str) -> None:
        path = out_dir / name
        # 已预先对动图采用终态峰值帧并暂停推进 CSS/SVG 动画，使用 animations="allow" 保留已推进的动画状态
        write_private(path, page.screenshot(animations="allow", timeout=8000))
        cell.screenshot_paths.append(str(path))

    capture(f"{cell.cell_id}_top.png")
    bottom = max(0, cell.page_scroll_height - cell.height)
    count = min(max_slices, (bottom + cell.height - 1) // cell.height)
    positions = []
    for i in range(1, count + 1):
        y = round(bottom * i / count)
        page.evaluate("(y) => scrollTo({top:y,left:0,behavior:'instant'})", y)
        capture(f"{cell.cell_id}_slice_{i:02d}.png")
        positions.append(y)
    cell.probes["slice_scroll_positions"] = [0, *positions]


def _render_cell(
    browser: Browser,
    cell: RenderCell,
    html: str,
    served: dict[str, tuple[AssetRef, bytes]],
    assets: list[AssetRef],
    out_dir: Path,
    max_slices: int,
    probes: str,
    wechat: bool,
    capture_interactive: bool = False,
) -> list[dict[str, Any]]:
    context = browser.new_context(
        viewport={"width": cell.width, "height": cell.height},
        device_scale_factor=cell.dpr,
        is_mobile=cell.is_mobile,
        has_touch=cell.is_mobile,
        color_scheme=cell.color_scheme,
        service_workers="block",
        accept_downloads=False,
        offline=True,
    )
    article_url = f"{_ORIGIN}/article"
    loaded: set[str] = set()
    blocked = 0
    interactive_captures: list[dict[str, Any]] = []

    def intercept(route: Route) -> None:
        nonlocal blocked
        url = route.request.url
        if route.request.method != "GET":
            blocked += 1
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
            loaded.add(asset.asset_id)
            route.fulfill(
                status=200,
                content_type=asset.mime_type or "application/octet-stream",
                body=body,
                headers={"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox"},
            )
        else:
            blocked += 1
            route.abort()

    try:
        context.route("**/*", intercept)
        # WebSocket有独立路由接口，旧版Chromium仍受浏览器级空代理和CSP约束。
        if hasattr(context, "route_web_socket"):
            context.route_web_socket("**/*", lambda ws: ws.close())
        page = context.new_page()
        page.set_default_timeout(8000)
        page.goto(article_url, wait_until="domcontentloaded", timeout=12000)
        fallback = _startup(page, cell.color_scheme) if wechat else {}
        _settle(page, cell.height)
        anim_settled = _advance_animations(page)
        page.evaluate(probes)
        data = scrub_data(page.evaluate("window.__runEditorialProbes()"))
        state = data["darkmode_state"]
        data["darkmode_fallback"] = fallback
        data["animation_settle_stats"] = anim_settled
        data["loaded_asset_ids"] = sorted(loaded)
        data["blocked_request_count"] = blocked
        cell.probes = data
        cell.page_scroll_height = int(page.evaluate("document.documentElement.scrollHeight"))
        cell.article_content_width = state["article_content_width"]
        cell.darkmode_engine_detected = state["has_window_darkmode"]
        cell.darkmode_styles_applied = state["dynamic_style_count"]
        cell.computed_body_bg = state["body_bg"]
        cell.computed_body_color = state["body_color"]
        cell.loaded_images = sum(not img["broken"] for img in data["image_checks"])
        cell.broken_images = sum(img["broken"] for img in data["image_checks"])
        cell.loaded_stylesheets = sum(asset.kind == "stylesheet" and asset.asset_id in loaded for asset in assets)
        available = {asset.asset_id for asset, _ in served.values()}
        # 仅统计正文/封面图片与样式表缺失，忽略微信全局壳层 CSS 中未使用的废弃图标（如 tencentvideo 雪碧图）
        cell.missing_assets = sorted(
            {
                asset.asset_id
                for asset in assets
                if (
                    (asset.kind == "stylesheet" and (asset.asset_id not in available or asset.asset_id not in loaded))
                    or (
                        asset.kind in {"image", "cover", "svg_external"}
                        and asset.extra.get("scope") != "shell"
                        and asset.asset_id not in available
                    )
                )
            }
        )
        _screenshots(page, cell, out_dir, max_slices)
        if capture_interactive:
            interactive_captures = _capture_interactive_states(page, cell, out_dir, data)
        missing = cell.missing_assets or cell.broken_images
        hidden = state["js_content_visibility"] != "visible" or state["js_content_opacity"] == 0
        cell.status = "partial" if missing or hidden else "ok"
        if hidden:
            cell.reason = "正文在当前回放格仍不可见"
        elif missing:
            cell.reason = "当前回放格缺少部分正文图片或样式表"
    finally:
        context.close()
    return interactive_captures


def _cross_theme(report: RenderReport) -> None:
    import numpy as np
    from PIL import Image

    for light, dark in zip(report.cells[::2], report.cells[1::2]):
        if not light.screenshot_paths or not dark.screenshot_paths:
            continue
        comparisons: list[dict[str, Any]] = []
        for i, (light_path, dark_path) in enumerate(zip(light.screenshot_paths, dark.screenshot_paths)):
            with Image.open(light_path) as l_img, Image.open(dark_path) as d_img:
                size = (min(512, l_img.width), min(512, l_img.height))
                l_pixels = np.asarray(l_img.convert("RGB").resize(size), dtype=np.float32)
                d_pixels = np.asarray(d_img.convert("RGB").resize(size), dtype=np.float32)
                delta = np.abs(l_pixels - d_pixels)
            stats = {
                "kind": "theme_pixel_comparison",
                "profile_name": light.profile_name,
                "light_cell_id": light.cell_id,
                "dark_cell_id": dark.cell_id,
                "slice_index": i,
                "mean_absolute_rgb_delta": float(delta.mean()),
                "changed_pixel_fraction": float((delta.max(axis=2) >= 12).mean()),
            }
            comparisons.append(stats)
        dark.probes["theme_pixel_comparisons"] = comparisons
        if report.replay_mode != "wechat_native_darkmode":
            continue
        light_state = light.probes.get("darkmode_state", {})
        dark_state = dark.probes.get("darkmode_state", {})
        verified = bool(
            dark.darkmode_engine_detected
            and dark_state.get("match_media_dark")
            and not light_state.get("match_media_dark")
            and any(item["changed_pixel_fraction"] > 0 for item in comparisons)
            and (
                dark.darkmode_styles_applied > light.darkmode_styles_applied
                or (
                    dark.probes.get("darkmode_fallback", {}).get("invoked")
                    and any(
                        dark_state.get(key) != light_state.get(key)
                        for key in (
                            "body_bg",
                            "body_color",
                            "js_content_bg",
                            "js_content_color",
                        )
                    )
                )
            )
        )
        dark.probes["darkmode_verified"] = verified
        if not verified and dark.status == "ok":
            dark.status = "partial"
            dark.reason = "微信深色转换缺少动态样式与像素回读佐证"


def render_document(
    doc: NormalizedDocument,
    out_dir: str | Path,
    *,
    matrix_preset: str = "core",
    max_slices_per_cell: int = 6,
) -> RenderReport:
    if max_slices_per_cell < 0:
        raise ValueError("渲染切片上限不能为负数")
    matrix = render_matrix(matrix_preset)
    report = RenderReport(doc_id=doc.doc_id, rendered_at=datetime.now(timezone.utc).isoformat())
    out = Path(out_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    assets = _asset_bytes(doc)
    # 统一在虚拟回放前完成多帧动图拆解、终态峰值帧提取、多帧二维码解码及深色白块/透明对比度检查
    try:
        anim_inspections, settled_replacements, qr_results, media_dark_findings = inspect_media_assets(assets, out)
        report.animation_inspections = anim_inspections
        report.qr_scan_results = qr_results
        report.cross_theme_findings.extend(media_dark_findings)
    except (ImportError, OSError, ValueError) as exc:
        settled_replacements = {}
        report.notes.append(f"动图与素材像素分析不可用（{type(exc).__name__}）")
    if not doc.sanitized_html_path:
        report.notes.append("当前稿件没有可用于像素复现的HTML")
        return report
    report.cells = matrix
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        report.notes.append("缺少Playwright，浏览器复现不可用")
        return report
    try:
        markup = Path(doc.sanitized_html_path).read_text(encoding="utf-8")
        probes = Path(__file__).with_name("probes.js").read_text(encoding="utf-8")
        settled_frames = {
            item["asset_id"]: int(item["peak_frame_index"])
            for item in report.animation_inspections
            if item.get("settled_in_static_replay")
        }
        html, served, engine_retained = _replay(doc, markup, assets, settled_replacements, settled_frames)
        wechat = doc.source_kind in _WECHAT
        report.replay_mode = "wechat_native_darkmode" if wechat and engine_retained else "generic_html"
        if wechat and not engine_retained:
            report.notes.append("快照缺少微信Darkmode引擎")
        primary_interactive_id = next(
            (c.cell_id for c in matrix if c.profile_name == "mobile_std_390" and c.color_scheme == "light"),
            next((c.cell_id for c in matrix if c.color_scheme == "light"), ""),
        )
        with sync_playwright() as playwright:
            report.browser_executable = _browser_path(playwright)
            # 空代理与禁止DNS用于兜住路由未覆盖的浏览器后台流量。
            browser = playwright.chromium.launch(
                executable_path=report.browser_executable,
                headless=True,
                args=_BROWSER_ARGS,
                proxy={"server": "http://127.0.0.1:0", "bypass": "<-loopback>"},
            )
            try:
                report.browser_version = browser.version
                for cell in matrix:
                    try:
                        captures = _render_cell(
                            browser,
                            cell,
                            html,
                            served,
                            doc.assets,
                            out,
                            max_slices_per_cell,
                            probes,
                            wechat,
                            capture_interactive=(cell.cell_id == primary_interactive_id),
                        )
                        if captures:
                            report.dynamic_component_findings.extend(captures)
                    except (Error, OSError, ValueError) as exc:
                        cell.status = "failed"
                        cell.reason = type(exc).__name__
            finally:
                browser.close()
    except (Error, OSError, ValueError) as exc:
        report.notes.append(f"浏览器复现不可用（{type(exc).__name__}）")
        return report
    try:
        _cross_theme(report)
    except (ImportError, OSError, ValueError) as exc:
        report.notes.append(f"像素对比不可用（{type(exc).__name__}）")
    return report
