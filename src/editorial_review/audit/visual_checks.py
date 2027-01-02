"""仅消费已测量的渲染证据；没有渲染证据时保留待核状态。"""

from ..models import IssueLocation
from .base import make_issue, pending, registry
from .fact_logic_checks import decoded

PROBES = {
    "text_overlap": [
        ("text_overlaps", "文字重叠", "调整相交文字的布局与行高", "major"),
        (
            "text_box_occlusions",
            "文字被上方色块或卡片遮挡",
            "检查相邻卡片的负边距（如 margin-bottom/margin-top 负值）、定位或深色模式下渐变转实底后的层级覆盖",
            "major",
        ),
    ],
    "overflow_and_clipping": [
        ("horizontal_overflows", "横向溢出", "检查容器宽度和长串换行", "minor"),
        ("clipped_text", "文本被裁剪", "调整祖先容器高度和溢出样式", "major"),
        (
            "mid_token_wraps",
            "年份或连续数字在行尾被折断",
            "改用 word-break: normal 或调整标点/排版宽度，避免将年份或数字拆成两行",
            "suggestion",
        ),
    ],
    "font_hierarchy": [("small_fonts", "可见字形字号偏小", "按正文、图注角色调整字号", "minor")],
    "contrast_light_dark": [("low_contrast", "文字对比度不足", "调整前景色与实际背景色", "minor")],
    "darkmode_assets_and_bg": [
        ("darkmode_risks", "深色模式素材兼容风险", "在两种色系下复核该元素", "minor"),
        (
            "darkmode_white_bg_containers",
            "深色模式下带背景图容器仍保留纯白底块",
            "移除背景图容器的纯白背景色或改用透明底，避免在微信深色模式中出现白框",
            "suggestion",
        ),
    ],
    "images_and_qr": [
        ("broken_images", "图片未加载", "替换素材或修复相对路径", "major"),
        ("distorted_images", "图片宽高比异常", "核对固有尺寸与显示比例", "minor"),
        ("missing_alt", "图片缺少替代文本", "为信息图片补充描述", "suggestion"),
        ("uncaptioned_images", "连续图片缺少图注", "核实图集次序并补充必要图注", "suggestion"),
    ],
    "animations_and_dynamic": [],
    "whitespace_and_layout": [("whitespace_bands", "大段空白", "核对相邻块的实际间距", "minor")],
}
ALIASES = {
    "horizontal_overflows": ["overflows", "horizontal_overflow"],
    "clipped_text": ["clippings", "clipped_elements", "clipped_texts"],
    "small_fonts": ["small_text", "small_font_texts"],
    "low_contrast": ["contrast_failures", "contrast_issues", "low_contrast_texts"],
    "whitespace_bands": ["large_whitespace", "whitespace_gaps"],
    "distorted_images": ["image_distortions"],
    "missing_alt": ["missing_alt_images"],
    "uncaptioned_images": ["uncaptioned_image_runs"],
}


def records(cell, key):
    if key == "small_fonts" and "font_size_stats" in cell.probes:
        return cell.probes["font_size_stats"].get("tiny_text_nodes", [])
    if key in ("broken_images", "distorted_images") and "image_checks" in cell.probes:
        flag = "broken" if key == "broken_images" else "distorted"
        return [item for item in cell.probes["image_checks"] if item.get(flag) and not item.get("tiny")]
    for name in [key, *ALIASES.get(key, [])]:
        data = cell.probes.get(name)
        if isinstance(data, list):
            return [v if isinstance(v, dict) else {"text": str(v)} for v in data]
    return []


def element(item):
    return (
        item.get("selector")
        or item.get("dom_selector")
        or item.get("block_id")
        or item.get("asset_id")
        or item.get("text")
        or item.get("quote")
    )


def visual_issue(ctx, r, cell, item, key, title, advice, level):
    bbox = item.get("bbox") or item.get("rect")
    if isinstance(bbox, dict):
        bbox = [bbox.get(k) for k in ("x", "y", "width", "height")]
    loc = IssueLocation(
        "visual",
        block_id=item.get("block_id"),
        dom_selector=item.get("selector") or item.get("dom_selector"),
        quote=str(item.get("text") or item.get("text_a") or item.get("quote") or "")[:200],
        bbox=bbox,
        asset_id=item.get("asset_id"),
    )
    if cell:
        loc.viewport = f"{cell.width}x{cell.height}@{cell.dpr}x"
        loc.color_scheme = cell.color_scheme
        loc.screenshot_ref = item.get("screenshot_ref") or cell.full_page_screenshot
        if not loc.screenshot_ref:
            offsets = cell.probes.get("slice_scroll_positions", [0])
            y = bbox[1] if bbox and len(bbox) > 1 else None
            for path, offset in zip(cell.screenshot_paths, offsets):
                if y is None or offset <= y < offset + cell.height:
                    loc.screenshot_ref = path
                    break
    anchor = (
        [
            element(item),
            item.get("wrapped_text"),
            item.get("other_selector") or item.get("selector_b") or item.get("second", {}).get("selector"),
            item.get("text_a"),
            item.get("text_b"),
        ]
        if element(item)
        else item
    )
    reason = str(item.get("reason") or item.get("description") or "")
    if not reason:
        if key == "mid_token_wraps":
            reason = (
                f"数字或年份「{item.get('wrapped_text', '')}」行尾折成两行（word-break:{item.get('word_break', '')}）"
            )
        elif key == "horizontal_overflows":
            ov = item.get("overflow_px")
            sw, cw = item.get("scroll_width"), item.get("client_width")
            if ov is not None and sw and cw and float(sw) > float(cw) + 1:
                reason = f"内容宽 {round(float(sw))}px 超出容器 {round(float(cw))}px（溢出 {round(float(ov))}px）"
            elif ov is not None and float(ov) > 0:
                reason = f"元素边界超出视口或父容器 {round(float(ov))}px"
            else:
                reason = "元素宽度超出父容器或视口边界"
        elif key == "clipped_text":
            sh, ch = item.get("scroll_height"), item.get("client_height")
            sw, cw = item.get("scroll_width"), item.get("client_width")
            if item.get("clipped_y") and sh and ch:
                reason = f"定高容器（{round(float(ch))}px）纵向裁切内部文本（实高 {round(float(sh))}px）"
            elif item.get("clipped_x") and sw and cw:
                reason = f"定宽容器（{round(float(cw))}px）横向裁切内部文本（实宽 {round(float(sw))}px）"
            else:
                reason = "外层 overflow:hidden 裁切了内部文字"
        elif key == "low_contrast":
            ratio, thr = item.get("contrast_ratio") or item.get("ratio"), item.get("threshold")
            if ratio and thr:
                reason = f"前景与底色对比度 {float(ratio):.2f}:1，低于 {thr:g}:1 参考值"
            else:
                reason = "文字前景色与背景色对比度偏低"
        elif key == "qr_decoded":
            dec = item.get("decoded")
            host = dec[0].get("host") if isinstance(dec, list) and dec and isinstance(dec[0], dict) else None
            reason = f"可正常离线识别（目标域名：{host}）" if host else "可正常离线识别二维码"
    return make_issue(
        ctx,
        r,
        key,
        title,
        reason or title,
        advice,
        severity=level,
        location=loc,
        anchor=anchor,
        evidence=item,
    )


def _collapse_ancestor_overflow_cascade(cell, key: str, findings: list[dict]) -> list[dict]:
    """当子容器已精确检出横向溢出或裁剪时，折叠仅因该子容器撑宽而级联触发的顶层包装容器（如 #js_content）重复告警。"""
    if key not in ("horizontal_overflows", "clipped_text") or not findings:
        return findings
    all_desc_selectors: set[str] = set()
    for probe_key in ("horizontal_overflows", "clipped_text"):
        for row in records(cell, probe_key):
            sel = str(row.get("selector") or row.get("dom_selector") or "").strip()
            if sel:
                all_desc_selectors.add(sel)
    if len(all_desc_selectors) <= 1:
        return findings

    filtered: list[dict] = []
    for item in findings:
        sel = str(item.get("selector") or item.get("dom_selector") or "").strip()
        if not sel:
            filtered.append(item)
            continue
        has_strict_descendant = any(other != sel and other.startswith(sel + " > ") for other in all_desc_selectors)
        if not has_strict_descendant:
            filtered.append(item)
            continue
        # 顶层容器（如 #js_content 或 #js_content > section:nth-of-type(1)）自身未发生纵向裁剪时，
        # 其横向超宽由子孙节点撑出，保留具体子孙节点即可，避免误引正文首段造成误导。
        is_root_wrapper = sel in ("#js_content", "article", "body") or sel.count(">") <= 1
        if key == "horizontal_overflows" and is_root_wrapper:
            continue
        if key == "clipped_text" and is_root_wrapper and not item.get("clipped_y"):
            continue
        filtered.append(item)
    return filtered or findings


def inspect_visual(ctx, r, kind):
    report = ctx.render_report
    if (
        ctx.doc.source_kind in ("markdown", "docx", "text")
        and not ctx.doc.sanitized_html_path
        and not (report and report.cells)
    ):
        return [], []
    cells = report.cells if report else []
    out, unknown = [], []
    if not cells or any(c.status != "ok" for c in cells):
        unknown.append(pending(r, "部分视口或渲染探针缺少完整实测", "补齐资源并重新运行渲染"))
    for cell in cells:
        if cell.status not in ("ok", "partial"):
            continue
        for key, title, action, default in PROBES[kind]:
            findings = _collapse_ancestor_overflow_cascade(cell, key, records(cell, key))
            if key == "broken_images" and cell.broken_images:
                # 区分「采集阶段因外网/CDN不可达未能下载远程素材」与「已下载/本地图片损坏」
                failed_ingest_images = [
                    a
                    for a in ctx.doc.assets
                    if a.kind in ("image", "cover") and a.status == "failed" and a.extra.get("scope") != "shell"
                ]
                downloaded_body_images = [
                    a
                    for a in ctx.doc.assets
                    if a.kind in ("image", "cover") and a.status == "downloaded" and a.block_ids
                ]
                if failed_ingest_images and not downloaded_body_images:
                    unknown.append(
                        pending(
                            r,
                            f"{cell.cell_id} 存在 {len(failed_ingest_images)} 个远程图片素材采集失败（网络/CDN 不可达），图片像素与图内二维码无法验证",
                            "在可正常访问图片 CDN 的网络环境重新抓取快照或提供本地原图后复核",
                        )
                    )
                    findings = []
                else:
                    if not findings:
                        findings = [{"selector": "article", "count": cell.broken_images}]
                    unknown.append(pending(r, f"{cell.cell_id} 图片未加载，像素内容待核", "补齐原图再检查"))
            footer_small_items = []
            footer_contrast_items = []
            for item in findings:
                item_title = title
                level = default
                if key == "small_fonts":
                    txt = str(item.get("text", "")).strip()
                    if item.get("font_size", item.get("font_size_px", 0)) >= 12 or not txt:
                        continue
                    # 忽略单个标点/竖线等纯符号 <span>（如 “｜”），避免按 span 拆成十几条重复告警
                    if all(ch in "｜|·•—–-：:,，。、/\\()（）[]【】 " for ch in txt):
                        continue
                    # 归属于账号固定页尾模版区的小字（如 11px 编校署名与免责声明）合并为一条模板级建议
                    is_footer_text = any(
                        b.extra.get("provenance") == "account_template_footer" and txt in b.text for b in ctx.doc.blocks
                    )
                    if is_footer_text:
                        footer_small_items.append(item)
                        continue
                if key == "low_contrast":
                    sel_str = str(item.get("selector") or item.get("dom_selector") or "")
                    txt = str(item.get("text", "")).strip()
                    # SVG foreignObject 艺术字标题多叠于矢量底图或带描边，不按纯白底色误报对比度不足
                    if "foreignObject" in sel_str or item.get("has_text_stroke"):
                        continue
                    is_footer_contrast = bool(txt) and any(
                        b.extra.get("provenance") == "account_template_footer"
                        and (txt in b.text or (b.dom_selector and sel_str.startswith(b.dom_selector)))
                        for b in ctx.doc.blocks
                    )
                    if is_footer_contrast and cell.color_scheme == "light":
                        footer_contrast_items.append(item)
                        continue
                if key == "whitespace_bands" and item.get("height", cell.height) <= 0.6 * cell.height:
                    continue
                if key == "horizontal_overflows" and cell.width <= 375:
                    level = "major"
                if key == "low_contrast" and cell.color_scheme == "dark":
                    light = next(
                        (c for c in cells if c.width == cell.width and c.color_scheme == "light" and c.status == "ok"),
                        None,
                    )
                    if (
                        light
                        and not light.probes.get("contrast_complex_background_count")
                        and any(k in light.probes for k in [key, *ALIASES[key]])
                        and element(item)
                        and not any(element(i) == element(item) for i in records(light, key))
                    ):
                        level = "major"
                        item_title = "深色模式文字对比度退化"
                out.append(visual_issue(ctx, r, cell, item, key, item_title, action, level))
            if footer_contrast_items:
                sample_texts = list(dict.fromkeys(str(x.get("text", "")).strip() for x in footer_contrast_items))[:3]
                min_ratio = min(float(x.get("contrast_ratio") or x.get("ratio") or 3.0) for x in footer_contrast_items)
                agg_c = {
                    **footer_contrast_items[0],
                    "selector": "account_template_footer",
                    "text": " / ".join(sample_texts),
                    "reason": f"页尾固定声明灰字共 {len(footer_contrast_items)} 处对比度偏柔和（最低 {min_ratio:.2f}:1）",
                    "context_zone": "account_template_footer",
                    "editorial_boundary": "account_template_level",
                }
                out.append(
                    visual_issue(
                        ctx,
                        r,
                        cell,
                        agg_c,
                        "low_contrast_footer",
                        "账号页尾声明文字对比度偏柔和",
                        "可在公众号统一页尾模板中略加深免责声明字色",
                        "suggestion",
                    )
                )
            if footer_small_items:
                min_px = min(float(x.get("font_size", x.get("font_size_px", 11)) or 11) for x in footer_small_items)
                sample_texts = list(dict.fromkeys(str(x.get("text", "")).strip() for x in footer_small_items))[:6]
                agg_item = {
                    **footer_small_items[0],
                    "selector": "account_template_footer",
                    "text": " / ".join(sample_texts),
                    "reason": f"账号固定页尾署名/声明区共 {len(footer_small_items)} 处字号偏小（最小 {min_px:g}px）",
                    "context_zone": "account_template_footer",
                    "editorial_boundary": "account_template_level",
                }
                out.append(
                    visual_issue(
                        ctx,
                        r,
                        cell,
                        agg_item,
                        "small_fonts_footer",
                        f"账号页尾署名/声明区字号偏小（{min_px:g}px）",
                        "若希望手机小屏更易读，可在公众号统一页尾模板中适当调大署名与声明字号至 12px 以上",
                        "suggestion",
                    )
                )
        if (
            kind == "font_hierarchy"
            and len(cell.probes.get("font_size_histogram", cell.probes.get("font_size_stats", {}).get("histogram", {})))
            > 10
        ):
            out.append(
                visual_issue(
                    ctx,
                    r,
                    cell,
                    {"selector": "article"},
                    "font_levels",
                    "字号档位过多",
                    "按角色合并字号",
                    "suggestion",
                )
            )
    if cells and kind == "images_and_qr":
        # 仅统计正文/封面图片（排除平台壳层 CSS 表情图标），并聚合为单条高信噪比建议
        missing_alt_assets = [
            a
            for a in ctx.doc.assets
            if a.kind in ("image", "cover")
            and (a.block_ids or a.kind == "cover")
            and "res.wx.qq.com/" not in (a.original_url or "")
            and not a.alt
            and a.width != 1
            and a.height != 1
        ]
        if missing_alt_assets:
            out.append(
                make_issue(
                    ctx,
                    r,
                    "missing_alt",
                    f"正文 {len(missing_alt_assets)} 个独立图片素材缺少替代文本（alt）",
                    "图片节点均未填写 alt 文字描述，读屏无障碍与断图回退可读性不足",
                    "对关键信息图、人物照与二维码补充简短文字说明或图注",
                    severity="suggestion",
                    location=IssueLocation("image", asset_id=missing_alt_assets[0].asset_id),
                    anchor="missing_alt_summary",
                    evidence={
                        "missing_alt_count": len(missing_alt_assets),
                        "sample_asset_ids": [a.asset_id for a in missing_alt_assets[:10]],
                    },
                )
            )
        failed_ingest_images = [
            a
            for a in ctx.doc.assets
            if a.kind in ("image", "cover")
            and a.status == "failed"
            and a.extra.get("scope") != "shell"
            and "res.wx.qq.com/" not in (a.original_url or "")
        ]
        if failed_ingest_images:
            out.append(
                make_issue(
                    ctx,
                    r,
                    "ingest_image_unavailable",
                    f"{len(failed_ingest_images)} 个远程图片素材未能拉取，像素级检查未覆盖",
                    "采集阶段拉取远程图片失败（例如当前网络到图片 CDN 链路不可达），渲染截图中显示为占位破图",
                    "请更换可达网络重新采集或补充本地原图后复核图片裁切、清晰度与图内二维码",
                    severity="minor",
                    state="unverifiable",
                    fix_effort="needs_source",
                    location=IssueLocation("image", asset_id=failed_ingest_images[0].asset_id),
                    anchor="ingest_image_unavailable_summary",
                    evidence={
                        "failed_count": len(failed_ingest_images),
                        "error_types": sorted(
                            {
                                str(a.extra.get("error_type", ""))
                                for a in failed_ingest_images
                                if a.extra.get("error_type")
                            }
                        ),
                    },
                )
            )
        asset_by_id = {a.asset_id: a for a in ctx.doc.assets}
        run = []
        for block in [*ctx.doc.blocks, None]:
            # 排除页头品牌横幅（前 4 块）、固定页尾模版以及纯 CSS 背景装饰图，只针对正文连续照片图集提示补图注
            real_img_ids = (
                [
                    aid
                    for aid in block.asset_ids
                    if (asset_by_id.get(aid) is None or asset_by_id[aid].extra.get("via") != "css_background")
                ]
                if block
                else []
            )
            if (
                block
                and real_img_ids
                and not block.text.strip()
                and block.paragraph_index > 4
                and block.extra.get("provenance") != "account_template_footer"
            ):
                run.append((block, len(real_img_ids)))
                continue
            if sum(cnt for _, cnt in run) >= 3 and not (block and block.role == "caption"):
                out.append(
                    make_issue(
                        ctx,
                        r,
                        "uncaptioned_images",
                        "连续多图缺少图注",
                        "连续图片后未发现图注",
                        "核对图集阅读顺序并按需要补写图注",
                        severity="suggestion",
                        block=run[0][0],
                    )
                )
            run = []
    if kind == "contrast_light_dark" and any(c.probes.get("contrast_complex_background_count", 0) for c in cells):
        unknown.append(pending(r, "部分文字叠在复杂背景上，无法以纯色比值验证", "结合截图核验局部字形对比度"))
    if report and kind == "darkmode_assets_and_bg":
        for cell in cells:
            if cell.color_scheme != "dark":
                continue
            for item in records(cell, "low_contrast"):
                block = next(
                    (b for b in ctx.doc.blocks if b.dom_selector and b.dom_selector == element(item)),
                    None,
                )
                if (
                    block
                    and block.inline_bg_colors
                    and item.get("background", "").replace(" ", "") in ("rgb(255,255,255)", "#fff", "#ffffff")
                ):
                    out.append(
                        visual_issue(
                            ctx,
                            r,
                            cell,
                            item,
                            "fixed_light_background",
                            "深色模式仍保留浅色底且文字对比度不足",
                            "核对该块内联背景色的深色适配",
                            "minor",
                        )
                    )

        for item in report.cross_theme_findings:
            if item.get("kind") == "theme_pixel_comparison":
                # 配对像素有差异本身是正常现象；只出具带缺陷证据的审校项。
                continue
            cell = next(
                (
                    c
                    for c in cells
                    if c.cell_id in (item.get("cell_id"), item.get("dark_cell_id"))
                    or c.width == item.get("width")
                    and c.color_scheme == "dark"
                ),
                None,
            )
            advice = (
                "改用透明底 PNG/GIF、为深色模式补充柔和边框或去白边裁切，避免在微信深色模式下出现刺眼白块"
                if item.get("kind") == "darkmode_white_box_glare"
                else "检查该位置的配色、背景以及透明素材，必要时改用描边或双主题适配底色"
            )
            out.append(
                visual_issue(
                    ctx,
                    r,
                    cell,
                    item,
                    item.get("kind") or "cross_theme",
                    item.get("title") or "深浅色显示差异",
                    advice,
                    item.get("severity", "minor"),
                )
            )
        svg_text_blocks = [b for b in ctx.doc.blocks if b.in_svg_foreign_object and b.text.strip()]
        if svg_text_blocks:
            samples = " / ".join(b.text.strip()[:20] for b in svg_text_blocks[:3])
            out.append(
                make_issue(
                    ctx,
                    r,
                    "svg_foreign_object",
                    f"核对 {len(svg_text_blocks)} 处 SVG 内嵌文字兼容性",
                    f"位于 foreignObject 内（{samples}）",
                    "真机深浅色预览确认字形无错位",
                    block=svg_text_blocks[0],
                    anchor="svg_foreign_object_summary",
                    severity="suggestion",
                    confidence="medium",
                )
            )
        if ctx.doc.source_kind.startswith("wechat_mp") and any(
            c.color_scheme == "dark" and not c.darkmode_engine_detected for c in cells
        ):
            unknown.append(pending(r, "缺少微信 Darkmode 引擎触发证据", "在微信预览中复核该版本"))
    if report and kind == "images_and_qr":
        for item in report.qr_scan_results:
            if item.get("status") == "miniprogram_code":
                out.append(
                    visual_issue(
                        ctx,
                        r,
                        None,
                        {
                            **item,
                            "reason": f"素材 {item.get('asset_id', '')} 识别为微信小程序码（太阳码），属私有圆码格式无法离线解码",
                        },
                        "miniprogram_code_detected",
                        "检测到微信小程序码（太阳码，需真机扫码核验）",
                        "在微信真机预览中长按识别该小程序码，核实跳转活动、报名时间与开放状态",
                        "info",
                    )
                )
                unknown.append(
                    pending(
                        r,
                        f"素材 {item.get('asset_id', '')} 为微信小程序码（太阳码），无法离线解码",
                        "在微信真机长按识别核实对应活动与报名入口可用性",
                    )
                )
                continue
            if item.get("status") in ("unavailable", "detected"):
                unknown.append(
                    pending(
                        r,
                        f"素材 {item.get('asset_id', '')} 缺少可用的二维码解码结果",
                        "在原图或真机预览中核验",
                    )
                )
            if decoded(item):
                out.append(
                    visual_issue(
                        ctx,
                        r,
                        None,
                        item,
                        "qr_decoded",
                        "二维码已解码",
                        "在正式发布端确认目标及开放时段",
                        "info",
                    )
                )
    if report and kind == "animations_and_dynamic":
        # 1. 多帧动图逐项审计（首帧空白/渐入、帧数/体积过大、关键帧对照图）
        for anim in report.animation_inspections:
            aid = anim.get("asset_id", "")
            n_frames = int(anim.get("n_frames") or 1)
            dur_s = round((anim.get("total_duration_ms") or 0) / 1000.0, 2)
            size_kb = round((anim.get("byte_size") or 0) / 1024.0, 1)
            sheet_ref = anim.get("keyframe_sheet_path") or None
            if anim.get("blank_or_sparse_first_frame"):
                out.append(
                    make_issue(
                        ctx,
                        r,
                        "animated_blank_first_frame",
                        f"动图 {aid} 首帧空白或渐入未成形（共 {n_frames} 帧，{dur_s}s）",
                        (
                            f"该动图第 0 帧视觉信息量偏低（score={anim.get('first_frame_score')} vs "
                            f"峰值第 {anim.get('peak_frame_index')} 帧 score={anim.get('peak_frame_score')}），"
                            "在弱网、首屏瞬间或静态预览下易呈现空白占位；本次静态截图已自动回放其终态峰值帧并生成双底色关键帧对照图"
                        ),
                        "核查动画全过程（见 HTML 工作台关键帧对照与原动图），必要时将首帧设为完整主视觉或缩短渐入时长",
                        severity="suggestion",
                        location=IssueLocation("image", asset_id=aid, screenshot_ref=sheet_ref),
                        anchor=f"animated_blank_first_frame:{aid}",
                        evidence=dict(anim),
                    )
                )
            if (anim.get("byte_size") or 0) > 2 * 1024 * 1024 or n_frames > 120:
                out.append(
                    make_issue(
                        ctx,
                        r,
                        "oversized_animation",
                        f"动图 {aid} 帧数或体积偏大（{n_frames} 帧 / {size_kb}KB / {dur_s}s）",
                        "高帧数或大体积 GIF 在移动端弱网加载慢、播放耗电高，且易被微信后台二次压缩发糊",
                        "建议压缩帧率/色彩表、控制时长在 3–5 秒内或改用精简过渡动效",
                        severity="suggestion",
                        location=IssueLocation("image", asset_id=aid, screenshot_ref=sheet_ref),
                        anchor=f"oversized_animation:{aid}",
                        evidence=dict(anim),
                    )
                )
        # 2. CSS 动画、SVG SMIL（含点击展开交互）、内滚轮播、零高隐藏内容及嵌入富媒体组件
        first_cell = next((c for c in cells if c.status in ("ok", "partial")), None)
        dyn = (first_cell.probes.get("dynamic_components") if first_cell else None) or {}
        static_dyn = ctx.doc.extra.get("dynamic_components") or {}

        smils = dyn.get("svg_smil_animations") or static_dyn.get("svg_smil_animations") or []
        interactive_smils = [s for s in smils if s.get("interactive")]
        if interactive_smils:
            capture = next(
                (x for x in report.dynamic_component_findings if x.get("kind") == "interactive_svg_state_capture"),
                None,
            )
            out.append(
                make_issue(
                    ctx,
                    r,
                    "interactive_svg_smil",
                    f"正文含 {len(interactive_smils)} 处点击/触摸触发的交互式 SVG 动画",
                    "此类 SVG 在初始状态下可能折叠或遮挡正文内容，须在展开态核对文字、图片和深色模式适配",
                    "对照前后态截图并在微信真机逐一点击触发核验全部展开态内容",
                    severity="minor",
                    location=IssueLocation(
                        "visual",
                        dom_selector=interactive_smils[0].get("parent_svg_selector")
                        or interactive_smils[0].get("selector"),
                        screenshot_ref=capture.get("after_screenshot") if capture else None,
                    ),
                    anchor="interactive_svg_smil",
                    evidence={
                        "interactive_count": len(interactive_smils),
                        "samples": interactive_smils[:5],
                        "capture": capture,
                    },
                )
            )
            unknown.append(
                pending(
                    r,
                    "交互式 SVG 动画含点击展开态，离线模拟无法替代微信真机触摸实测",
                    "在微信预览端逐一点击确认展开内容与深色可读性",
                )
            )
        elif smils:
            out.append(
                make_issue(
                    ctx,
                    r,
                    "auto_svg_smil",
                    f"正文含 {len(smils)} 处自动播放 SVG SMIL 动画",
                    "自动动画在不同机型与低电量/减弱动态效果设置下表现可能不同",
                    "确认动画起止态均不遮挡正文且文字清晰",
                    severity="info",
                    location=IssueLocation(
                        "visual", dom_selector=smils[0].get("parent_svg_selector") or smils[0].get("selector")
                    ),
                    anchor="auto_svg_smil",
                    evidence={"count": len(smils), "samples": smils[:5]},
                )
            )

        scrolls = dyn.get("scroll_containers") or []
        if scrolls:
            capture = next(
                (x for x in report.dynamic_component_findings if x.get("kind") == "scroll_carousel_state_capture"),
                None,
            )
            out.append(
                make_issue(
                    ctx,
                    r,
                    "scroll_carousel_container",
                    f"正文含 {len(scrolls)} 处内滚滑动/轮播容器，部分内容位于首屏可视区域外",
                    "横向或纵向内滚区域在常规静态截图中无法完整展示，易漏审后几张卡片的错字、图片或深色异常",
                    "对照首尾滚动截图并在真机逐屏滑动检查全部卡片内容",
                    severity="minor",
                    location=IssueLocation(
                        "visual",
                        dom_selector=scrolls[0].get("selector"),
                        screenshot_ref=capture.get("after_screenshot") if capture else None,
                    ),
                    anchor="scroll_carousel_container",
                    evidence={"count": len(scrolls), "containers": scrolls[:5], "capture": capture},
                )
            )

        hidden_anim = dyn.get("hidden_content_containers") or []
        if hidden_anim:
            out.append(
                make_issue(
                    ctx,
                    r,
                    "hidden_animated_content",
                    f"正文含 {len(hidden_anim)} 处初始不可见（opacity:0 或高度折叠）但内含文字/图片的容器",
                    "可能为动画渐入块、点击展开层或模板残留隐藏文本，若未触发将不可见，若残留则可能暴露旧稿文字",
                    "逐一确认属于预期交互展开内容还是秀米/排版模板残留隐藏层",
                    severity="minor",
                    location=IssueLocation(
                        "visual",
                        dom_selector=hidden_anim[0].get("selector"),
                        quote=str(hidden_anim[0].get("text", ""))[:160],
                    ),
                    anchor="hidden_animated_content",
                    evidence={"count": len(hidden_anim), "containers": hidden_anim[:5]},
                )
            )

        widgets = dyn.get("embedded_widgets") or [
            w for w in (static_dyn.get("embedded_widgets") or []) if not w.get("is_metadata_marker")
        ]
        if widgets:
            out.append(
                make_issue(
                    ctx,
                    r,
                    "embedded_media_widgets",
                    f"正文嵌入 {len(widgets)} 个富媒体或平台交互组件（{', '.join(sorted({w.get('tag', '') for w in widgets}))}）",
                    "音视频、iframe、小程序卡片或投票组件依赖平台运行时加载，离线快照仅能校验标签与配置字段",
                    "在发布前于微信真机核对各组件实际播放、点击跳转与开放状态",
                    severity="info",
                    location=IssueLocation("visual", dom_selector=widgets[0].get("selector")),
                    anchor="embedded_media_widgets",
                    evidence={"count": len(widgets), "widgets": widgets[:8]},
                )
            )
    return out, unknown


def checker_for(kind):
    def check(ctx, r):
        return inspect_visual(ctx, r, kind)

    return check


for kind in PROBES:
    registry.register("visual.render." + kind)(checker_for(kind))


@registry.register("visual.mobile_render_and_captions")
def legacy(ctx, r):
    issues, unknown = [], []
    for kind in PROBES:
        found, pending_items = inspect_visual(ctx, r, kind)
        issues.extend(found)
        unknown.extend(pending_items)
    return issues, unknown
