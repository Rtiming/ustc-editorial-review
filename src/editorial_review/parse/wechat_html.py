"""从静态HTML恢复稿件结构，脚本只用于读取白名单常量。"""

from __future__ import annotations

import html
import re
from collections import Counter
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from ..ingest.base import css_references, digest, safe_url, scrub_data, scrub_text, snapshot_path
from ..ingest.wechat_mp import metadata_tag, resource_url, static_fields
from ..models import AssetRef, ContentBlock, DocumentMetadata, LinkEntity, NormalizedDocument, SnapshotBundle

_CGI_FIELDS = {
    "title",
    "desc",
    "author",
    "nick_name",
    "user_name",
    "alias",
    "biz",
    "cdn_url",
    "cdn_url_1_1",
    "cdn_url_235_1",
    "cdn_url_16_9",
    "copyright_info",
    "copyright_stat",
    "claim_source",
    "aigc_type",
    "aigc_wording",
    "source_url",
    "create_time",
    "create_timestamp",
    "send_time",
    "publish_time",
    "svr_time",
    "ip_wording",
    "is_temp_url",
    "vote_info",
    "super_vote_id",
}
_JS_FIELDS = {
    *_CGI_FIELDS,
    "msg_title",
    "msg_desc",
    "msg_cdn_url",
    "msg_source_url",
    "nickname",
    "ct",
    "appuin",
    "biz",
    "ori_create_time",
    "ori_send_time",
}
_BLOCK_TAGS = {
    "div",
    "section",
    "article",
    "p",
    "li",
    "blockquote",
    "figcaption",
    "figure",
    "footer",
    "td",
    "th",
    "pre",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "foreignobject",
    "text",
    "body",
}
_IGNORED = {"script", "style", "template", "noscript", "title", "desc"}
_CREDIT = re.compile(
    r"^\s*(编辑|校对|校审|审校|审阅|终审|初审|复审|文案|图文|排版|美编|制图|视频|声明|责任编辑|供稿|撰稿|统筹|指导|摄影|审核|责编|文字|图片|来源)"
    r"\s*[｜|:：丨]\s*(.+)$"
)
_URL = re.compile(r"""https?://[^\s<>"'，。；、！）》｜]+""", re.I)
_LINK_TAGS = {
    "mp-miniprogram": "miniprogram",
    "mpprofile": "mp_profile",
    "mp-common-mpaudio": "audio",
    "mp-common-videosnap": "video",
    "mp-common-vote": "vote",
    "iframe": "iframe",
}
_LINK_SELECTOR = (
    "a[href], a[xlink\\:href], area[href], [data-linktype], [data-href], "
    "[data-miniprogram-appid], [data-miniprogram-path], " + ", ".join(_LINK_TAGS)
)


def document_from_bundle(bundle: SnapshotBundle) -> NormalizedDocument:
    return NormalizedDocument(
        doc_id=bundle.snapshot_id,
        source_kind=bundle.source_kind,
        source_ref=bundle.source_ref,
        captured_at=bundle.captured_at,
        snapshot_sha256=bundle.sanitized_sha256 or bundle.raw_sha256,
        snapshot_dir=bundle.snapshot_dir,
        assets=[AssetRef.from_dict(asset.to_dict()) for asset in bundle.assets],
        extra={"snapshot_status": bundle.status, "base_url": bundle.extra.get("base_url", "")},
    )


def _field_state(value: Any) -> str:
    if value is None:
        return "missing"
    if value == "" or value == {} or value == []:
        return "empty"
    return "zero" if value in (0, "0") else "present"


def _pick(*values: Any) -> Any:
    for value in values:
        if _field_state(value) in {"present", "zero"}:
            return value
    return next((value for value in values if value is not None), None)


def _string(value: Any) -> str:
    return scrub_text(html.unescape(str(value))).strip() if isinstance(value, (str, int, float)) else ""


def _mapping(value: Any, field: str) -> dict[str, Any]:
    if isinstance(value, dict):
        return scrub_data(value)
    return {field: scrub_data(value)} if value not in (None, "", 0, False) else {}


def _integer(value: Any) -> int | None:
    try:
        return int(value)
    except (ValueError, TypeError, OverflowError):
        return None


def _iso(value: Any) -> str | None:
    zone = ZoneInfo("Asia/Shanghai")
    try:
        number = float(value)
        if number <= 0:
            return None
        if number >= 100_000_000_000:
            number /= 1000
        return datetime.fromtimestamp(number, zone).isoformat()
    except (ValueError, TypeError, OverflowError, OSError):
        if not isinstance(value, str) or not value.strip():
            return None
    try:
        date_text = re.sub(
            r"(\d{4})年(\d{1,2})月(\d{1,2})日", lambda m: f"{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}", value.strip()
        )
        date = datetime.fromisoformat(date_text.replace("Z", "+00:00"))
        return (date.astimezone(zone) if date.tzinfo else date.replace(tzinfo=zone)).isoformat()
    except ValueError:
        return None


def _visible(soup: BeautifulSoup, selector: str) -> str | None:
    element = soup.select_one(selector)
    return element.get_text(" ", strip=True) if element is not None else None


def _wechat_metadata(soup: BeautifulSoup, source_kind: str, base: str) -> DocumentMetadata:
    js, cgi = static_fields(soup, _JS_FIELDS, "cgiDataNew", _CGI_FIELDS)
    copyright_info = cgi.get("copyright_info")
    copyright_info = copyright_info if isinstance(copyright_info, dict) else {}
    claim = _pick(cgi.get("claim_source"), js.get("claim_source"))
    js_claim = js.get("claim_source")
    claim_fields = js_claim if isinstance(js_claim, dict) else {}
    titles = {
        "h1": _visible(soup, "#activity-name, h1.rich_media_title"),
        "cgiDataNew": cgi.get("title"),
        "msg_title": js.get("msg_title"),
        "og_title": metadata_tag(soup, "og:title"),
    }
    if titles["h1"] is None:
        h1 = soup.find("h1")
        if h1 is not None and h1.find_parent(id="js_content") is None:
            titles["h1"] = h1.get_text(" ", strip=True)
    variants = {
        key: _pick(cgi.get(key), js.get(key))
        for key in (
            "cdn_url_1_1",
            "cdn_url_235_1",
            "cdn_url_16_9",
        )
    }
    originality = _visible(soup, "#js_original_tag, .rich_media_meta_original, .original_tag")
    preview = _pick(cgi.get("is_temp_url"), js.get("is_temp_url"))
    is_preview = source_kind == "wechat_mp_preview" or preview not in (None, "", 0, "0", False)
    widget = soup.select_one("mp-common-vote")
    vote = _pick(cgi.get("vote_info"), js.get("vote_info"))
    vote_id = _pick(cgi.get("super_vote_id"), js.get("super_vote_id"))
    vote_data = _mapping(vote, "vote_info")
    if vote_id not in (None, "", "0", 0):
        vote_data["super_vote_id"] = scrub_data(vote_id)
    if widget is not None:
        for key in ("data-voteid", "data-vote-id", "voteid"):
            if widget.get(key):
                vote_data.setdefault("vote_id", scrub_text(str(widget[key])))
    raw = {
        "title": _pick(*titles.values(), _visible(soup, "title")),
        "digest": _pick(
            cgi.get("desc"), js.get("msg_desc"), metadata_tag(soup, "og:description"), metadata_tag(soup, "description")
        ),
        "author": _pick(
            cgi.get("author"),
            js.get("author"),
            metadata_tag(soup, "author"),
            metadata_tag(soup, "og:article:author"),
            metadata_tag(soup, "twitter:creator"),
        ),
        "account_name": _pick(_visible(soup, "#js_name"), cgi.get("nick_name"), js.get("nickname")),
        "account_id": _pick(cgi.get("user_name"), js.get("user_name"), js.get("biz")),
        "account_alias": _pick(cgi.get("alias"), js.get("alias")),
        "cover_url": _pick(cgi.get("cdn_url"), js.get("msg_cdn_url"), metadata_tag(soup, "og:image")),
        "copyright_stat": _pick(
            copyright_info.get("copyright_stat"), cgi.get("copyright_stat"), js.get("copyright_stat")
        ),
        "claim_source": claim,
        "aigc_type": _pick(cgi.get("aigc_type"), claim_fields.get("aigc_type"), js.get("aigc_type")),
        "aigc_wording": _pick(cgi.get("aigc_wording"), claim_fields.get("aigc_wording"), js.get("aigc_wording")),
        "source_url": _pick(js.get("msg_source_url"), cgi.get("source_url")),
        "create_time": _pick(cgi.get("create_time"), cgi.get("create_timestamp"), js.get("create_time"), js.get("ct")),
        "publish_time": _pick(
            _visible(soup, "#publish_time"),
            cgi.get("publish_time"),
            metadata_tag(soup, "article:published_time"),
            None if is_preview else _pick(cgi.get("send_time"), js.get("send_time")),
        ),
        "server_time": _pick(cgi.get("svr_time"), js.get("svr_time")),
        "ip_wording": _pick(cgi.get("ip_wording"), js.get("ip_wording"), _visible(soup, "#js_ip_wording")),
        "is_temp_preview": preview,
        "vote_info": vote,
    }
    states = {key: _field_state(value) for key, value in {**raw, **variants}.items()}
    for label, value in titles.items():
        states[f"title.{label}"] = _field_state(value)
    for label, value in (
        ("cgiDataNew.desc", cgi.get("desc")),
        ("msg_desc", js.get("msg_desc")),
        ("og:description", metadata_tag(soup, "og:description")),
        ("description", metadata_tag(soup, "description")),
    ):
        states[label] = _field_state(value)
    stat = _integer(raw["copyright_stat"])
    fields = {
        key: _string(raw[key])
        for key in (
            "title",
            "digest",
            "author",
            "account_name",
            "account_id",
            "account_alias",
            "aigc_wording",
        )
    }
    return DocumentMetadata(
        **fields,
        title_sources={key: _string(value) for key, value in titles.items() if value is not None},
        cover_url=safe_url(resource_url(_string(raw["cover_url"]), base)) if raw["cover_url"] else "",
        cover_variants={key: safe_url(resource_url(_string(value), base)) for key, value in variants.items() if value},
        copyright_stat=stat,
        is_original=(stat == 1 or bool(originality)) if stat is not None or originality else None,
        original_statement=originality or "",
        claim_source=_mapping(claim, "claim_source"),
        aigc_type=_integer(raw["aigc_type"]),
        source_url=safe_url(resource_url(_string(raw["source_url"]), base)) if raw["source_url"] else "",
        create_time_iso=_iso(raw["create_time"]),
        publish_time_iso=_iso(raw["publish_time"]),
        server_time_iso=_iso(raw["server_time"]),
        ip_wording=_mapping(raw["ip_wording"], "wording"),
        is_temp_preview=is_preview,
        has_vote_widget=bool(widget is not None or vote_data),
        vote_info=vote_data,
        raw_field_states=states,
    )


def _styles(tag: Tag) -> dict[str, str]:
    return {
        key.strip().lower(): value.strip().removesuffix("!important").strip()
        for item in str(tag.get("style", "")).split(";")
        if ":" in item
        for key, value in [item.split(":", 1)]
    }


def _px(value: str) -> float | None:
    match = re.fullmatch(r"(\d*\.?\d+)(px|pt)?", value.strip().lower())
    if match is None:
        return None
    return float(match[1]) * (4 / 3 if match[2] == "pt" else 1)


def _selector(tag: Tag, root: Tag) -> str:
    parts: list[str] = []
    current: Tag | None = tag
    while current is not None and current.name != "[document]":
        name = {"foreignobject": "foreignObject"}.get(current.name, current.name)
        if current is root and current.get("id") == "js_content":
            parts.append("#js_content")
            break
        position = 1 + sum(
            1 for item in current.previous_siblings if isinstance(item, Tag) and item.name == current.name
        )
        parts.append(f"{name}:nth-of-type({position})")
        current = current.parent
    return " > ".join(reversed(parts))


def _ancestors(tag: Tag, root: Tag, *, include_root: bool = True) -> list[Tag]:
    result: list[Tag] = []
    for item in (tag, *tag.parents):
        if item is root:
            if include_root:
                result.append(item)
            break
        if isinstance(item, Tag):
            result.append(item)
    return result


def _color(value: str) -> Any:
    try:
        from PIL import ImageColor

        return ImageColor.getrgb(value.lower().strip())
    except (ImportError, ValueError):
        value = re.sub(r"\s+", "", value.lower())
        return {
            "white": "#fff",
            "#ffffff": "#fff",
            "rgb(255,255,255)": "#fff",
            "black": "#000",
            "#000000": "#000",
            "rgb(0,0,0)": "#000",
        }.get(value, value)


def _hidden(tag: Tag, root: Tag, text: str) -> list[str]:
    has_image = tag.find(["img", "image", "svg"]) is not None
    reasons = []
    if not text and not has_image:
        reasons.append("no_visible_text_or_image")
    style_layers = [_styles(item) for item in _ancestors(tag, root, include_root=False)]
    if tag.has_attr("hidden") or any(item.has_attr("hidden") for item in _ancestors(tag, root, include_root=False)):
        reasons.append("hidden")
    checks = {"display": "none", "visibility": "hidden", "opacity": "0", "font-size": "0", "width": "0", "height": "0"}
    for key, expected in checks.items():
        if any(
            layer.get(key, "").lower() == expected
            or (expected == "0" and re.fullmatch(r"0(?:\.0+)?(?:px|pt|em|rem|%)?", layer.get(key, "")))
            for layer in style_layers
        ):
            reasons.append(f"{key}:{expected}")
    if text and not has_image:
        foreground = next((layer["color"] for layer in style_layers if layer.get("color")), "")
        background_layers = [*style_layers, _styles(root)] if tag is not root else style_layers
        background = next(
            (
                layer.get("background-color") or layer.get("background", "")
                for layer in background_layers
                if (layer.get("background-color") or layer.get("background", "")) not in {"", "transparent"}
            ),
            "",
        )
        if foreground and background and _color(foreground) == _color(background):
            reasons.append("same_foreground_background")
    return reasons


def _asset_for(doc: NormalizedDocument, mapping: dict[str, AssetRef], url: str, kind: str) -> AssetRef:
    key = digest(url.encode())
    cleaned = safe_url(url) if not url.startswith("data:") else "data:[embedded]"
    ref = mapping.get(key) or mapping.get(cleaned)
    if ref is None:
        ref = AssetRef(f"a{key[:16]}", kind, cleaned, key, occurrence_count=0)
        doc.assets.append(ref)
    mapping[key] = ref
    if cleaned != "data:[embedded]":
        mapping.setdefault(cleaned, ref)
    return ref


def extract_html(doc: NormalizedDocument, soup: BeautifulSoup, root: Tag) -> None:
    base = doc.extra.get("base_url", "")
    mapping = {key: asset for asset in doc.assets for key in (asset.original_url, asset.url_hash)}
    occurrences: Counter[str] = Counter()
    seen_nodes: dict[int, str] = {}
    group_owner: Tag | None = None
    group: list[tuple[Tag, str, AssetRef | None]] = []
    unique_images: set[str] = set()
    image_nodes = 0
    bg_image_nodes = 0

    def flush() -> None:
        nonlocal group_owner
        if group_owner is None:
            return
        text = scrub_text("".join(piece for _, piece, _ in group)).strip()
        assets = list(dict.fromkeys(ref.asset_id for _, _, ref in group if ref))
        if text or assets:
            block_id = f"b{len(doc.blocks) + 1:03d}"
            chain = _ancestors(group_owner, root)
            foreign = any(item.name == "foreignobject" for item in chain)
            role = "paragraph"
            roles = {
                "h1": "heading",
                "h2": "subheading",
                "h3": "subheading",
                "h4": "subheading",
                "h5": "subheading",
                "h6": "subheading",
                "li": "list_item",
                "figcaption": "caption",
                "blockquote": "quote",
                "footer": "footer",
                "text": "svg_text",
            }
            role = next((roles[item.name] for item in chain if item.name in roles), role)
            if foreign:
                role = "svg_text"
            styles: dict[int, dict[str, str]] = {}
            font_sizes: list[float] = []
            bold = False
            for tag, piece, ref in group:
                parents = _ancestors(tag, root)
                for item in parents:
                    styles.setdefault(id(item), _styles(item))
                    seen_nodes.setdefault(id(item), block_id)
                if piece.strip():
                    size = next(
                        (n for item in parents if (n := _px(styles[id(item)].get("font-size", ""))) is not None), None
                    )
                    if size is not None:
                        font_sizes.append(size)
                if ref and block_id not in ref.block_ids:
                    ref.block_ids.append(block_id)
                bold |= any(
                    item.name in {"b", "strong"}
                    or styles[id(item)].get("font-weight", "") in {"bold", "bolder", "600", "700", "800", "900"}
                    for item in parents
                )
            doc.blocks.append(
                ContentBlock(
                    block_id,
                    len(doc.blocks),
                    role,
                    text,
                    dom_selector=_selector(group_owner, root),
                    in_svg_foreign_object=foreign,
                    inline_font_sizes_px=list(dict.fromkeys(font_sizes)),
                    inline_colors=list(dict.fromkeys(s["color"] for s in styles.values() if "color" in s)),
                    inline_bg_colors=list(
                        dict.fromkeys(
                            (s.get("background-color") or s["background"])
                            for s in styles.values()
                            if "background-color" in s or "background" in s
                        )
                    ),
                    has_bold=bold,
                    asset_ids=assets,
                )
            )
        group.clear()
        group_owner = None

    def append(owner: Tag, tag: Tag, piece: str = "", ref: AssetRef | None = None) -> None:
        nonlocal group_owner
        if owner is not group_owner:
            flush()
            group_owner = owner
        group.append((tag, piece, ref))

    def walk(tag: Tag, owner: Tag) -> None:
        nonlocal image_nodes, bg_image_nodes
        if tag.name in _IGNORED:
            return
        if tag.name in _BLOCK_TAGS:
            owner = tag
        if tag.name in {"img", "image"}:
            image_nodes += 1
            url = next((str(tag[key]) for key in ("data-src", "src", "href", "xlink:href") if tag.get(key)), "")
            if url:
                ref = _asset_for(doc, mapping, resource_url(url, base), "image")
                occurrences[ref.asset_id] += 1
                unique_images.add(ref.sha256 or ref.url_hash)
                ref.alt = ref.alt or scrub_text(str(tag.get("alt", "")))
                try:
                    ref.data_ratio = ref.data_ratio or float(tag.get("data-ratio", ""))
                except ValueError:
                    pass
                append(owner, tag, ref=ref)
            return
        if tag.name == "br":
            append(owner, tag, "\n")
            return
        # 同时记录正文内联 background-image: url(...) 引用的远程/本地图片，防止模板背景图逃逸二维码与深色检查
        inline_style = tag.get("style")
        if isinstance(inline_style, str) and "url(" in inline_style.lower():
            for bg_item in css_references(inline_style, base, scope="article"):
                bg_url, bg_kind = bg_item[0], bg_item[1]
                if bg_kind == "image":
                    bg_image_nodes += 1
                    ref = _asset_for(doc, mapping, resource_url(bg_url, base), "image")
                    ref.extra.setdefault("scope", "article")
                    ref.extra.setdefault("via", "css_background")
                    occurrences[ref.asset_id] += 1
                    unique_images.add(ref.sha256 or ref.url_hash)
                    append(owner, tag, ref=ref)
        for child in tag.children:
            if isinstance(child, Tag):
                walk(child, owner)
            elif isinstance(child, NavigableString) and not isinstance(child, Comment):
                if str(child).strip() or (group_owner is owner and "\n" not in str(child)):
                    append(owner, tag, str(child))

    walk(root, root)
    flush()
    for asset in doc.assets:
        asset.occurrence_count = max(asset.occurrence_count, occurrences[asset.asset_id])
    doc.stats.update(
        image_node_count=image_nodes,
        bg_image_node_count=bg_image_nodes,
        total_visual_image_nodes=image_nodes + bg_image_nodes,
        unique_image_count=len(unique_images),
        svg_count=len(root.find_all("svg")),
    )

    def link(kind: str, url: str = "", **kwargs: Any) -> None:
        target = safe_url(resource_url(url, base)) if url else ""
        doc.links.append(LinkEntity(f"l{len(doc.links) + 1:03d}", kind, url=target, **kwargs))

    for tag in root.select(_LINK_SELECTOR):
        component = tag.name in _LINK_TAGS or tag.has_attr("data-miniprogram-appid")
        text = scrub_text(tag.get_text(" ", strip=True))
        reasons = _hidden(tag, root, text)
        if component:
            reasons = [reason for reason in reasons if reason != "no_visible_text_or_image"]
        url = next((str(tag[key]) for key in ("href", "xlink:href", "data-href", "src") if tag.get(key)), "")
        kind = _LINK_TAGS.get(tag.name, "anchor")
        if tag.has_attr("data-miniprogram-appid") or tag.has_attr("data-miniprogram-path"):
            kind = "miniprogram"
        elif tag.name == "a" and tag.find_parent("svg"):
            kind = "svg_link"
        elif reasons and kind == "anchor":
            kind = "hidden_anchor"
        extra = {
            key: scrub_text(str(tag[key]))
            for key in (
                "data-linktype",
                "data-id",
                "data-voteid",
                "data-vote-id",
                "data-username",
                "data-biz",
                "data-voiceid",
                "voice_encode_fileid",
                "data-vid",
                "vid",
            )
            if tag.get(key)
        }
        block_id = seen_nodes.get(id(tag))
        if not block_id:
            block_id = next((seen_nodes[id(item)] for item in tag.parents if id(item) in seen_nodes), None)
        link(
            kind,
            url,
            text=text,
            block_id=block_id,
            dom_selector=_selector(tag, root),
            is_hidden=bool(reasons),
            hidden_reasons=reasons,
            target_appid=scrub_text(str(tag.get("data-miniprogram-appid") or tag.get("appid") or "")) or None,
            target_path=safe_url(str(tag.get("data-miniprogram-path") or tag.get("path") or "")) or None,
            extra=extra,
        )
    # 文字形式的URL只对未被链接包裹的文本登记。
    for node in root.find_all(string=True):
        if (
            isinstance(node, Comment)
            or node.parent.find_parent(list(_IGNORED | {"a"}))
            or node.parent.name in _IGNORED | {"a"}
        ):
            continue
        for match in _URL.finditer(node):
            url = match[0].rstrip(".,;:)")
            link(
                "raw_text_url",
                url,
                text=safe_url(url),
                block_id=seen_nodes.get(id(node.parent)),
                dom_selector=_selector(node.parent, root),
            )
    if doc.metadata.source_url:
        link("read_more", doc.metadata.source_url, text="阅读原文")
    # 盘点正文中的动画（SVG SMIL / CSS @keyframes）、内滚轮播容器与富媒体/平台交互组件，
    # 防止仅靠静态首帧 DOM 扫描漏检点击展开、滑动切换或嵌入音视频/投票/小程序组件。
    smil_animations: list[dict[str, Any]] = []
    for smil in root.find_all(["animate", "animatetransform", "animatemotion", "set"]):
        begin = str(smil.get("begin", "") or "")
        parent_svg = smil.find_parent("svg")
        svg_text = scrub_text(parent_svg.get_text(" ", strip=True))[:120] if parent_svg else ""
        smil_animations.append(
            {
                "tag": smil.name,
                "attribute_name": str(smil.get("attributename") or smil.get("attributeName") or ""),
                "begin": begin,
                "dur": str(smil.get("dur", "") or ""),
                "repeat_count": str(smil.get("repeatcount") or smil.get("repeatCount") or ""),
                "fill": str(smil.get("fill", "") or ""),
                "interactive": bool(re.search(r"click|touch|mousedown|pointerdown", begin, re.I)),
                "selector": _selector(smil, root),
                "parent_svg_selector": _selector(parent_svg, root) if parent_svg else None,
                "svg_text_preview": svg_text,
            }
        )
    css_keyframes: list[str] = []
    for st in soup.find_all("style"):
        css_text = st.string or ""
        for kf in re.findall(r"@keyframes\s+([\w-]+)", css_text):
            if kf not in css_keyframes:
                css_keyframes.append(kf)
    inline_anim_els: list[dict[str, Any]] = []
    scroll_containers: list[dict[str, Any]] = []
    for el in root.find_all(style=True):
        st_map = _styles(el)
        anim_val = st_map.get("animation") or st_map.get("animation-name") or st_map.get("-webkit-animation") or ""
        if anim_val and anim_val.lower() != "none":
            inline_anim_els.append(
                {
                    "selector": _selector(el, root),
                    "animation": scrub_text(anim_val)[:120],
                    "text_preview": scrub_text(el.get_text(" ", strip=True))[:80],
                }
            )
        ox = st_map.get("overflow-x") or st_map.get("overflow") or ""
        oy = st_map.get("overflow-y") or st_map.get("overflow") or ""
        if any(tok in ox.lower().split() for tok in ("auto", "scroll")) or any(
            tok in oy.lower().split() for tok in ("auto", "scroll")
        ):
            scroll_containers.append(
                {
                    "selector": _selector(el, root),
                    "overflow_x": ox,
                    "overflow_y": oy,
                    "text_preview": scrub_text(el.get_text(" ", strip=True))[:80],
                }
            )
    widget_tags = (
        "video",
        "audio",
        "iframe",
        "canvas",
        "mpvoice",
        "qqmusic",
        "mp-miniprogram",
        "mpprofile",
        "mp-common-vote",
        "mp-common-mpaudio",
        "mp-common-videosnap",
        "mp-common-profile",
        "mp-common-product",
        "mp-style-type",
    )
    embedded_widgets: list[dict[str, Any]] = []
    for w in root.find_all(widget_tags):
        embedded_widgets.append(
            {
                "tag": w.name,
                "selector": _selector(w, root),
                "is_metadata_marker": w.name == "mp-style-type",
                "attrs": {
                    k: scrub_text(str(v))[:120] for k, v in list(w.attrs.items())[:8] if not k.lower().startswith("on")
                },
                "text_preview": scrub_text(w.get_text(" ", strip=True))[:80],
            }
        )
    doc.extra["dynamic_components"] = {
        "svg_smil_animations": smil_animations,
        "css_keyframes": css_keyframes,
        "inline_css_animations": inline_anim_els,
        "scroll_containers": scroll_containers,
        "embedded_widgets": embedded_widgets,
    }
    doc.stats.update(
        svg_smil_count=len(smil_animations),
        css_animation_count=len(inline_anim_els),
        scroll_container_count=len(scroll_containers),
        embedded_widget_count=sum(1 for w in embedded_widgets if not w["is_metadata_marker"]),
    )


def collect_credits(doc: NormalizedDocument) -> None:
    notices: list[str] = []
    for block in doc.blocks:
        for line in block.text.splitlines():
            match = _CREDIT.match(line)
            if match:
                block.role = "footer"
                label, value = match.groups()
                if label == "声明":
                    notices.append(line.strip())
                old = doc.metadata.footer_credits.get(label, "")
                doc.metadata.footer_credits[label] = f"{old}\n{value}" if old else value
            elif re.match(r"^\s*(版权声明|版权说明|免责声明|版权归)", line):
                notices.append(line.strip())
    doc.metadata.copyright_notice_text = "\n".join(notices)


def parse_wechat_html(bundle: SnapshotBundle) -> NormalizedDocument:
    doc = document_from_bundle(bundle)
    if bundle.status != "ok" or not bundle.sanitized_file:
        return doc
    path = snapshot_path(bundle, bundle.sanitized_file)
    doc.sanitized_html_path = str(path)
    soup = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    doc.metadata = _wechat_metadata(soup, bundle.source_kind, doc.extra["base_url"])
    root = soup.select_one("#js_content")
    if root is not None:
        extract_html(doc, soup, root)
    doc.extra["body_found"] = root is not None
    collect_credits(doc)
    return doc
