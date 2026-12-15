from __future__ import annotations

import json
import stat
import sys
from email.message import Message
from html import escape
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import HTTPSHandler, build_opener

import pytest

from editorial_review.ingest import base, ingest_source, load_snapshot
from editorial_review.parse import parse_snapshot
from editorial_review.redaction import find_secret_leaks
from editorial_review.render import render_document, render_matrix


def _url(origin: str, *params: tuple[str, str]) -> str:
    # 由查询参数构造合成凭据，源码中的链接不会携带可误用的值。
    return f"{origin}?{urlencode(params)}"


def test_wechat_snapshot_and_metadata(tmp_path: Path) -> None:
    secret = "private-preview-123"
    share = "private-sharer-456"
    uin = "987654321"
    source = _url("https://mp.weixin.qq.com/s", ("__biz", "abc"), ("tempkey", secret), ("sharer_shareinfo", share))
    shared = escape(source)
    preview = _url("https://mp.weixin.qq.com/s", ("tempkey", secret))
    read_more = _url("https://example.com/read", ("tempkey", secret))
    raw = tmp_path / "wechat.html"
    raw.write_text(
        f"""
      <meta property="og:title" content="分享标题">
      <meta property="og:description" content="备用简介">
      <meta property="og:image" content="//mmbiz.qpic.cn/image?id=1&amp;uin={uin}">
      <meta property="og:url" content="{shared}">
      <h1 id="activity-name">讲座推文</h1><span id="js_name">科大青年</span>
      <script>
      window.cgiDataNew = {{
        title: "结构标题", pay_subscribe_info: {{desc: "付费配置"}},
        desc: htmlDecode("正文&amp;简介"), author: "", user_name: "gh_123", alias: "example",
        copyright_info: {{copyright_stat: 1}}, create_time: 1700000000, svr_time: 1700000001,
        ip_wording: {{province_name: "安徽"}}, cdn_url_1_1: "//mmbiz.qpic.cn/square",
        source_url: "{read_more}" }};
      var msg_title = "兼容标题";
      var is_temp_url = "{preview}";
      window.claim_source = {{aigc_type: Number("") || 0, aigc_wording: "创作说明"}};
      </script>
      <section id="js_content" style="visibility:hidden;opacity:0">
        <svg><foreignObject><section><p style="font-size:22px"><strong>封面🧪</strong></p></section></foreignObject></svg>
        <p>普通 <strong>文字</strong> 包含 https://example.org/read。</p>
        <p><a href="https://example.com/a" style="opacity:0">隐藏透明</a></p>
        <p style="background:#fff"><a href="https://example.com/b" style="color:white">隐藏同色</a></p>
        <p><a data-href="https://example.com/c" style="font-size:0px">隐藏零字</a></p>
        <svg><a xlink:href="https://example.com/svg"><text>跳转</text></a></svg>
        <mp-miniprogram data-miniprogram-appid="wx-id" data-miniprogram-path="/pages/home"></mp-miniprogram>
        <mp-common-vote voteid="7"></mp-common-vote>
        <p>编辑｜张同学<br>校对｜王同学<br>终审｜李同学<br>声明｜版权归原作者</p>
        <p><img data-src="//mmbiz.qpic.cn/one"><img data-src="//mmbiz.qpic.cn/one"></p>
      </section>
    """,
        encoding="utf-8",
    )
    bundle = ingest_source(source, tmp_path / "snapshot", from_html=str(raw), download_assets=False)
    assert bundle.status == "ok"
    assert bundle.source_kind == "wechat_mp_preview"
    assert bundle.raw_file is None
    root = Path(bundle.snapshot_dir)
    if sys.platform != "win32":  # Windows 无 POSIX 权限位
        assert stat.S_IMODE((root / "raw_sanitized.html").stat().st_mode) == 0o600
    for path in root.iterdir():
        assert find_secret_leaks(path.read_text(encoding="utf-8"), [secret, share, uin]) == []
    doc = parse_snapshot(load_snapshot(root))
    assert find_secret_leaks(json.dumps(doc.to_dict(), ensure_ascii=False), [secret, share, uin]) == []
    assert doc.metadata.title_sources == {
        "h1": "讲座推文",
        "cgiDataNew": "结构标题",
        "msg_title": "兼容标题",
        "og_title": "分享标题",
    }
    assert doc.metadata.digest == "正文&简介"
    assert doc.metadata.raw_field_states["author"] == "empty"
    assert doc.metadata.raw_field_states["aigc_type"] == "zero"
    assert doc.metadata.create_time_iso == "2023-11-15T06:13:20+08:00"
    assert doc.metadata.publish_time_iso is None
    assert doc.metadata.server_time_iso == "2023-11-15T06:13:21+08:00"
    assert doc.metadata.is_original
    assert doc.metadata.aigc_wording == "创作说明"
    assert doc.metadata.has_vote_widget
    assert doc.metadata.footer_credits["终审"] == "李同学"
    assert doc.metadata.copyright_notice_text == "声明｜版权归原作者"
    assert [b.text for b in doc.blocks if b.in_svg_foreign_object] == ["封面🧪"]
    assert doc.blocks[0].inline_font_sizes_px == [22]
    assert doc.blocks[0].has_bold
    assert [block.paragraph_index for block in doc.blocks] == list(range(len(doc.blocks)))
    assert doc.stats["image_node_count"] == 2
    assert doc.stats["unique_image_count"] == 1
    hidden = {reason for link in doc.links if link.is_hidden for reason in link.hidden_reasons}
    assert {"opacity:0", "same_foreground_background", "font-size:0"} <= hidden
    assert {"svg_link", "miniprogram", "vote", "raw_text_url", "read_more"} <= {link.kind for link in doc.links}
    assert doc.stats["hidden_link_count"] == 3
    manifest = json.loads((root / "asset_manifest.json").read_text(encoding="utf-8"))
    assert all(key == value["url_hash"] for key, value in manifest.items())


def test_wechat_captcha_redirect_stops_before_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from urllib.response import addinfourl

    seen = []

    class MockHTTPS(HTTPSHandler):
        def https_open(self, request):
            seen.append(request.full_url)
            headers = Message()
            headers["Location"] = _url(
                "https://mp.weixin.qq.com/mp/wappoc_appmsgcaptcha", ("tempkey", "mock-secret-123")
            )
            response = addinfourl(BytesIO(b""), headers, request.full_url, 302)
            response.msg = "Found"
            return response

    monkeypatch.setattr(base, "build_opener", lambda handler: build_opener(MockHTTPS(), handler))
    url = _url("https://mp.weixin.qq.com/s", ("tempkey", "mock-secret-123"))
    bundle = ingest_source(url, tmp_path / "snapshot")
    assert seen == [url]
    assert bundle.status == "verification_required"
    assert bundle.sanitized_file is None
    assert parse_snapshot(bundle).coverage["body"] == "unavailable"
    assert "mock-secret-123" not in (Path(bundle.snapshot_dir) / "snapshot_meta.json").read_text(encoding="utf-8")


@pytest.mark.parametrize("body", ["<p>环境异常，请完成验证</p>", '<script src="/mp/wappoc_appmsgcaptcha"></script>'])
def test_wechat_verification_body(tmp_path: Path, body: str) -> None:
    raw = tmp_path / "captcha.html"
    raw.write_text(body, encoding="utf-8")
    bundle = ingest_source("https://mp.weixin.qq.com/s/sample", tmp_path / "snapshot", from_html=str(raw))
    assert bundle.status == "verification_required"
    assert bundle.sanitized_file is None


def test_download_deduplicates_and_checks_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from PIL import Image

    data = BytesIO()
    Image.new("RGB", (13, 11), "red").save(data, "PNG")
    seen: list[str] = []

    def fetch(url, check, *, limit):
        seen.append(url)
        if "invalid" in url:
            return b"<html>", "image/png", 200, url
        return data.getvalue(), "image/png", 200, url

    monkeypatch.setattr(base, "fetch", fetch)
    url = _url("https://example.com/photo.png", ("tempkey", "sample-secret-123"))
    refs = base.AssetStore(tmp_path).collect([(url, "image"), (url, "image"), (url + "-invalid", "image")])
    assert len(seen) == 2
    assert refs[0].status == "downloaded"
    assert (refs[0].width, refs[0].height, refs[0].occurrence_count) == (13, 11, 2)
    assert refs[1].status == "failed"
    assert "sample-secret-123" not in refs[0].original_url


def test_markdown_and_docx(tmp_path: Path) -> None:
    from docx import Document
    from docx.opc.constants import RELATIONSHIP_TYPE
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from PIL import Image

    image = tmp_path / "illustration.png"
    Image.new("RGB", (11, 7), "blue").save(image)
    md = tmp_path / "draft.md"
    md.write_text(
        "# 活动新闻\n\n正文见[通知](https://example.org/a)。\n\n![题图](illustration.png)\n", encoding="utf-8"
    )
    plain = parse_snapshot(ingest_source(str(md), tmp_path / "md"))
    assert plain.metadata.title == "活动新闻"
    assert plain.full_text.splitlines() == ["活动新闻", "正文见通知。", "题图"]
    assert plain.links[0].text == "通知"
    assert plain.assets[0].status == "downloaded"
    assert plain.coverage["mobile_layout"] == "not_applicable"

    path = tmp_path / "draft.docx"
    source = Document()
    source.add_heading("文稿标题", level=1)
    p = source.add_paragraph("正文：")
    link = OxmlElement("w:hyperlink")
    rel = p.part.relate_to(
        _url("https://example.org/news", ("tempkey", "docx-test-key")), RELATIONSHIP_TYPE.HYPERLINK, is_external=True
    )
    link.set(qn("r:id"), rel)
    for value in ("活动", "通知"):
        run = OxmlElement("w:r")
        content = OxmlElement("w:t")
        content.text = value
        run.append(content)
        link.append(run)
    p._p.append(link)
    table = source.add_table(rows=1, cols=1)
    table.cell(0, 0).text = "表格内容"
    source.add_picture(str(image))
    source.save(path)
    docx = parse_snapshot(ingest_source(str(path), tmp_path / "docx"))
    assert docx.metadata.title == "文稿标题"
    assert [block.role for block in docx.blocks] == ["heading", "paragraph", "table_cell", "paragraph"]
    assert "正文：活动通知" in docx.full_text
    assert docx.links[0].text == "活动通知"
    assert "docx-test-key" not in docx.links[0].url
    assert (docx.assets[0].width, docx.assets[0].height) == (11, 7)
    assert docx.assets[0].status == "downloaded"
    from zipfile import ZipFile

    with ZipFile(tmp_path / "docx" / "source.docx") as archive:
        assert b"docx-test-key" not in archive.read("word/_rels/document.xml.rels")


def test_xiumi_offline_html_with_json(tmp_path: Path) -> None:
    html = tmp_path / "preview.html"
    html.write_text('<script>window.injectedData = {showInfo:{show_data_url:"show.json"}};</script>', encoding="utf-8")
    src = tmp_path / "show.json"
    src.write_text(
        json.dumps(
            {
                "title": "秀米稿件",
                "components": [
                    {"text": "开场"},
                    {"html": "<p>活动<a href='https://example.org/'>报名</a></p>"},
                    {"text": "收尾"},
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    doc = parse_snapshot(ingest_source(str(html), tmp_path / "snapshot", source_kind_hint="xiumi_preview"))
    assert doc.metadata.title == "秀米稿件"
    assert [block.text for block in doc.blocks] == ["开场", "活动报名", "收尾"]
    assert doc.links[0].block_id == "b002"


def test_xiumi_encoded_preview_uses_compiled_layer_once(tmp_path: Path) -> None:
    import gzip
    from urllib.parse import quote

    metadata = quote(json.dumps({"show_data_url": "show.json.gz"}), safe="")
    preview = tmp_path / "preview.html"
    preview.write_text(
        f'<script>injectedData.showInfo = JSON.parse(decodeURIComponent("{metadata}"));</script>', encoding="utf-8"
    )
    tree = {
        "title": "秀米成品",
        "cubes": [
            {
                "pages": [
                    {
                        "layers": [
                            {
                                "_comp": {"_$raHTML": "<section><p>已发布段落</p></section>"},
                                "comps": {"items": [{"txt1": {"type": "text", "text": "重复的组件稿"}}]},
                            }
                        ]
                    }
                ]
            }
        ],
    }
    (tmp_path / "show.json.gz").write_bytes(gzip.compress(json.dumps(tree).encode()))
    doc = parse_snapshot(
        ingest_source(
            "https://v.xiumius.cn/board/v5/sample/001",
            tmp_path / "snapshot",
            from_html=str(preview),
        )
    )
    assert doc.source_kind == "xiumi_preview"
    assert doc.full_text == "已发布段落"
    assert doc.blocks[0].extra["source_path"] == "$.cubes[0].pages[0].layers[0]._comp._$raHTML"


def test_real_playwright_offline_theme_and_probes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    import cv2
    from PIL import Image

    connections = []

    class CountRequests(BaseHTTPRequestHandler):
        def do_GET(self):
            connections.append(self.path)
            self.send_response(200)
            self.end_headers()

    png = tmp_path / "transparent.png"
    dark_composition = Image.new("RGBA", (50, 50), (0, 0, 0, 0))
    dark_composition.paste((20, 20, 20, 255), (10, 10, 40, 40))
    dark_composition.save(png)
    qr = tmp_path / "qr.png"
    code = cv2.QRCodeEncoder_create().encode(_url("https://example.org/", ("tempkey", "qr-private-token-123")))
    code = cv2.copyMakeBorder(code, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
    cv2.imwrite(str(qr), cv2.resize(code, None, fx=5, fy=5, interpolation=cv2.INTER_NEAREST))

    def fake_download(url, check, *, limit=base.ASSET_LIMIT):
        if url.endswith("theme.css"):
            return b'@import "nested.css";', "text/css", 200, url
        if url.endswith("nested.css"):
            return b"#css-ok {color:rgb(11,23,37)}", "text/css", 200, url
        file = qr if url.endswith("/qr.png") else png
        return file.read_bytes(), "image/png", 200, url

    monkeypatch.setattr(base, "fetch", fake_download)
    with ThreadingHTTPServer(("127.0.0.1", 0), CountRequests) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            raw = tmp_path / "wechat_render.html"
            raw.write_text(
                """
            <!doctype html><html><head><link rel="stylesheet" href="//res.wx.qq.com/theme.css">
            <style>body {background:white;color:#111} #js_content {position:relative}</style>
            <script>
            window.Darkmode = {run(nodes, options) {
              if (options.mode === "dark" && localStorage) {
                const style = document.createElement("style");
                style.id = "mock-darkmode";
                style.textContent = "body {color:#eee;background:#191919} #js_content {color:#eee;background:#191919}";
                document.head.append(style);
              }
            }};
            </script></head><body>
            <div id="js_content" style="visibility:hidden;opacity:0">
              <div style="position:relative;height:50px">
                <span style="position:absolute;left:0;top:0;font-size:18px">Overlapping first</span>
                <span style="position:absolute;left:3px;top:3px;font-size:18px">Overlapping second</span>
              </div>
              <div id="overflow" style="width:700px">Overflow block</div>
              <div id="low" style="color:#a8a8a8;background:white">Low contrast sample</div>
              <div id="clip" style="height:8px;overflow:hidden">Clipped content<br>second line</div>
              <p style="font-size:10px">Tiny printed text</p>
              <p id="css-ok">Cached CSS</p>
              <p style="font-size:1px"><img width="50" height="50" data-src="//mmbiz.qpic.cn/transparent.png"></p>
              <img width="90" height="90" data-src="//mmbiz.qpic.cn/qr.png">
              <a style="opacity:0" href="https://example.org/">Invisible link</a>
              <iframe src="http://127.0.0.1:PORT/forbidden"></iframe>
              <div style="height:2000px"></div><p>Far footer</p>
            </div></body></html>
            """.replace("PORT", str(server.server_port)),
                encoding="utf-8",
            )
            bundle = ingest_source("https://mp.weixin.qq.com/s/sample", tmp_path / "snap", from_html=str(raw))
            report = render_document(parse_snapshot(bundle), tmp_path / "renders", max_slices_per_cell=1)
        finally:
            server.shutdown()
            thread.join()
    assert len(render_matrix("full")) == 10
    assert report.browser_version
    assert report.replay_mode == "wechat_native_darkmode"
    assert not connections
    assert len(report.cells) == 6
    light, dark = report.cells[:2]
    for cell in (light, dark):
        assert cell.status == "ok", (cell.reason, report.notes)
        assert len(cell.screenshot_paths) == 2
        assert all(Path(path).is_file() for path in cell.screenshot_paths)
        assert cell.loaded_images == 2
        assert cell.loaded_stylesheets == 2
        assert cell.broken_images == 0
        assert cell.probes["text_overlaps"]
        assert any(item["selector"] == "#overflow" for item in cell.probes["horizontal_overflows"])
        assert any(item["selector"] == "#low" for item in cell.probes["contrast_issues"])
        assert any(item["selector"] == "#clip" for item in cell.probes["clipped_elements"])
        assert cell.probes["whitespace_gaps"]
        assert cell.probes["hidden_link_hotspots"]
        assert {node["text"] for node in cell.probes["font_size_stats"]["tiny_text_nodes"]} == {"Tiny printed text"}
    assert not light.probes["darkmode_state"]["match_media_dark"]
    assert dark.probes["darkmode_state"]["match_media_dark"]
    assert dark.probes["darkmode_verified"]
    assert dark.computed_body_bg == "rgb(25, 25, 25)"
    assert any(
        item["selector"] == "#css-ok" and item["foreground"] == "rgb(11, 23, 37)"
        for item in dark.probes["contrast_issues"]
    )
    assert any(item["kind"] == "transparent_png_contrast_loss" for item in report.cross_theme_findings)
    assert any(item["status"] == "decoded" for item in report.qr_scan_results)
    assert "qr-private-token-123" not in json.dumps(report.to_dict())


def test_css_references_ignores_data_svg_fragments_and_sniffs_ttf_font(tmp_path: Path) -> None:
    css = """
    .icon { background-image: url("data:image/svg+xml,%3Csvg%3E%3Cpath fill='url(%23linearGradient-1)'/%3E%3C/svg%3E"); }
    .clip { mask: url(#clip0_107); background: url(%23grad-2); }
    @font-face { src: url("/fonts/WeChatNumber.ttf"); }
    .ok { background: url("//mmbiz.qpic.cn/demo.png"); }
    """
    refs = base.css_references(css, "https://res.wx.qq.com/a/style.css", scope="shell")
    urls = [r[0] for r in refs]
    assert all("%23" not in u and "#" not in u and not u.startswith("data:") for u in urls)
    assert "https://res.wx.qq.com/fonts/WeChatNumber.ttf" in urls
    assert "https://mmbiz.qpic.cn/demo.png" in urls

    from editorial_review.models import AssetRef

    store = base.AssetStore(tmp_path)
    font_ref = AssetRef("afont1", "font", "https://res.wx.qq.com/fonts/WeChatNumber.ttf", "0" * 64)
    fake_ttf = b"\x00\x01\x00\x00" + b"\x00" * 60
    persisted = store.persist(font_ref, fake_ttf, "application/octet-stream")
    assert persisted.status == "downloaded"
    assert persisted.mime_type == "font/ttf"
    assert persisted.local_path and persisted.local_path.endswith(".ttf")


def test_media_inspector_fadein_gif_darkmode_white_box_and_transparent_gif(tmp_path: Path) -> None:
    from PIL import Image, ImageDraw

    from editorial_review.models import AssetRef
    from editorial_review.render.media_inspector import inspect_media_assets

    # 1. 构造 6 帧白底渐入动图：第 0 帧纯白空白，第 5 帧出现深蓝主标题与图形
    frames = []
    for i in range(6):
        img = Image.new("RGB", (320, 120), (255, 255, 255))
        if i >= 3:
            draw = ImageDraw.Draw(img)
            for k in range(i - 2):
                draw.rectangle([30 + k * 55, 25, 75 + k * 55, 95], fill=(10, 60, 150))
            if i == 5:
                draw.rectangle([200, 20, 290, 100], fill=(180, 20, 30))
                draw.line([30, 105, 290, 105], fill=(10, 20, 40), width=4)
        frames.append(img)
    gif_buf = BytesIO()
    frames[0].save(gif_buf, format="GIF", save_all=True, append_images=frames[1:], duration=60, loop=0)
    gif_bytes = gif_buf.getvalue()

    # 2. 构造透明深色线稿 PNG（深色背景下对比度塌陷）
    tp = Image.new("RGBA", (120, 120), (0, 0, 0, 0))
    draw_tp = ImageDraw.Draw(tp)
    draw_tp.rectangle([20, 20, 100, 100], fill=(20, 20, 20, 255))
    tp_buf = BytesIO()
    tp.save(tp_buf, format="PNG")
    tp_bytes = tp_buf.getvalue()

    ref_gif = AssetRef(
        "agif1",
        "image",
        "https://mmbiz.qpic.cn/fade.gif",
        "1" * 64,
        local_path="assets/fade.gif",
        mime_type="image/gif",
        byte_size=len(gif_bytes),
        status="downloaded",
        width=320,
        height=120,
        block_ids=["b001"],
        extra={"scope": "article"},
    )
    ref_tp = AssetRef(
        "atp1",
        "image",
        "https://mmbiz.qpic.cn/dark.png",
        "2" * 64,
        local_path="assets/dark.png",
        mime_type="image/png",
        byte_size=len(tp_bytes),
        status="downloaded",
        width=120,
        height=120,
        block_ids=["b002"],
        extra={"scope": "article"},
    )

    anims, settled, qrs, dark_findings = inspect_media_assets(
        {"agif1": (ref_gif, gif_bytes), "atp1": (ref_tp, tp_bytes)}, tmp_path
    )
    assert len(anims) == 1
    assert anims[0]["n_frames"] >= 4
    assert anims[0]["blank_or_sparse_first_frame"] is True
    assert anims[0]["peak_frame_index"] == anims[0]["n_frames"] - 1
    assert Path(anims[0]["keyframe_sheet_path"]).is_file()
    assert Path(anims[0]["settled_frame_path"]).is_file()
    assert "agif1" in settled
    # GIF 通过 Pillow 解码不再抛 cv2.imdecode ValueError
    assert all(q["status"] != "unavailable" for q in qrs)
    kinds = {f["kind"] for f in dark_findings}
    assert "darkmode_white_box_glare" in kinds
    assert "transparent_png_contrast_loss" in kinds


def test_playwright_dynamic_components_interactive_svg_carousel_and_mid_token_wrap(tmp_path: Path) -> None:
    html_file = tmp_path / "dynamic.html"
    html_file.write_text(
        """<!doctype html>
    <html><head><style>
      @keyframes pulse { from { opacity: 0.4; } to { opacity: 1; } }
      .anim-box { animation: pulse 2s linear infinite; }
    </style></head><body>
      <div id="js_jump_wx_qrcode_dialog" style="display:none"><img src="https://example.invalid/hidden.png"></div>
      <div id="js_content" style="width:260px">
        <p style="width:24px;font-size:16px;word-break:break-all">2026</p>
        <div class="anim-box">CSS动画提示</div>
        <div style="opacity:0">初始隐藏动画层文案</div>
        <div id="carousel" style="width:220px;overflow-x:auto;white-space:nowrap">
          <span style="display:inline-block;width:200px">卡片一</span>
          <span style="display:inline-block;width:200px">卡片二</span>
        </div>
        <svg id="tap-svg" viewBox="0 0 200 60" width="200" height="60">
          <rect width="200" height="60" fill="#dbeafe">
            <animate attributeName="opacity" begin="click" dur="0.5s" from="1" to="0.4" fill="freeze" />
          </rect>
          <text x="10" y="35">点击展开</text>
        </svg>
        <video controls width="200" height="100"></video>
      </div>
    </body></html>""",
        encoding="utf-8",
    )
    bundle = ingest_source(str(html_file), tmp_path / "snap")
    doc = parse_snapshot(bundle)
    assert doc.stats["svg_smil_count"] == 1
    assert doc.stats["embedded_widget_count"] == 1
    report = render_document(doc, tmp_path / "out", matrix_preset="core", max_slices_per_cell=1)
    cell = report.cells[0]
    assert cell.broken_images == 0
    dyn = cell.probes["dynamic_components"]
    assert len(dyn["svg_smil_animations"]) == 1 and dyn["svg_smil_animations"][0]["interactive"] is True
    assert len(dyn["scroll_containers"]) == 1
    assert len(dyn["hidden_content_containers"]) == 1
    assert len(dyn["embedded_widgets"]) == 1
    assert len(dyn["css_animations"]) >= 1
    assert any(w["wrapped_text"] == "2026" for w in cell.probes["mid_token_wraps"])
    cap_kinds = {c["kind"] for c in report.dynamic_component_findings}
    assert "interactive_svg_state_capture" in cap_kinds
    assert "scroll_carousel_state_capture" in cap_kinds
    for c in report.dynamic_component_findings:
        assert Path(c["before_screenshot"]).is_file()
        assert Path(c["after_screenshot"]).is_file()


def test_playwright_negative_margin_box_occlusion_and_nested_dedup(tmp_path: Path) -> None:
    """验证负边距不透明卡片遮盖前方标题（如微信深色渐变转实底截断标题）与嵌套容器溢出/裁剪去重。"""
    html_file = tmp_path / "occlude.html"
    html_file.write_text(
        """<!doctype html>
    <html><body>
      <div id="js_content" style="width:320px">
        <section style="margin:10px 0 -24px;font-size:32px;line-height:42px">
          <p style="margin:0"><strong>02 活动亮点</strong></p>
        </section>
        <section style="display:flex;background-color:rgb(24,52,66);color:#eee;padding:24px 12px">
          <p style="margin:0">下方不透明深色卡片正文</p>
        </section>
        <section style="width:200px;overflow:hidden;height:22px">
          <section style="width:200px;overflow:hidden;height:22px">
            <p style="margin:0;line-height:24px">嵌套重复裁剪标题<br>第二行被裁</p>
          </section>
        </section>
      </div>
    </body></html>""",
        encoding="utf-8",
    )
    bundle = ingest_source(str(html_file), tmp_path / "snap")
    doc = parse_snapshot(bundle)
    report = render_document(doc, tmp_path / "out", matrix_preset="core", max_slices_per_cell=1)
    cell = report.cells[0]
    occlusions = cell.probes["text_box_occlusions"]
    assert any("02 活动亮点" in item["text"] for item in occlusions), occlusions
    # 嵌套同文本裁剪容器去重后仅保留 1 条
    clipped = [c for c in cell.probes["clipped_elements"] if "嵌套重复裁剪标题" in c["text"]]
    assert len(clipped) == 1


def test_cdn_resolver_cert_hostname_and_no_sni_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证无 SNI 回退时的 RFC 6125 证书校验、多桶轮询、并发防惊群与短失败缓存。"""
    import ssl
    from concurrent.futures import ThreadPoolExecutor

    from editorial_review.ingest import cdn_resolver as cr

    # 1. RFC 6125 通配符与精确匹配边界
    assert cr._dnsname_matches("*.qpic.cn", "mmbiz.qpic.cn")
    assert cr._dnsname_matches("mmbiz.qpic.cn", "MMBIZ.QPIC.CN")
    assert not cr._dnsname_matches("*.qpic.cn", "qpic.cn")
    assert not cr._dnsname_matches("*.qpic.cn", "a.b.qpic.cn")
    assert not cr._dnsname_matches("*.cn", "qpic.cn")

    good_cert = {"subjectAltName": (("DNS", "weixin.qq.com"), ("DNS", "*.qpic.cn"))}
    bad_cert = {"subjectAltName": (("DNS", "*.example.org"),)}
    cr._verify_no_sni_cert(good_cert, "mmbiz.qpic.cn")
    cr._verify_no_sni_cert(good_cert, "mmbiz.qlogo.cn")
    with pytest.raises(ssl.SSLCertVerificationError):
        cr._verify_no_sni_cert(bad_cert, "mmbiz.qpic.cn")
    with pytest.raises(ssl.SSLCertVerificationError):
        cr._verify_no_sni_cert(bad_cert, "mmbiz.qlogo.cn")

    # 2. 多桶轮询不因字符串排序饿死 223.* 等网段
    selected = cr._select_diverse_candidates(
        [["103.1.1.1", "103.1.1.2", "103.1.1.3"], ["223.247.121.114", "223.247.121.115"], ["61.54.94.113"]],
        limit=4,
    )
    assert selected == ["103.1.1.1", "223.247.121.114", "61.54.94.113", "103.1.1.2"]

    # 3. 系统 DNS 给 2 个失效 IP 时仍继续查 DoH，并在 SNI 全超时后自动切到无 SNI 验真模式；多线程并发只解析一次
    cr._VERIFIED_ENDPOINT_CACHE.clear()
    doh_calls = 0

    def fake_sys_ips(host: str) -> list[str]:
        return ["198.51.100.1", "198.51.100.2"]

    def fake_doh_buckets(host: str) -> list[list[str]]:
        nonlocal doh_calls
        doh_calls += 1
        return [["203.0.113.10"], ["203.0.113.20"]]

    def fake_probe(host: str, ip: str, timeout: float = 2.5, *, use_sni: bool = True):
        if use_sni:
            return None  # 模拟本机 TUN 代理嗅探 SNI 覆写到黑洞
        if ip == "203.0.113.20":
            return (0.05, cr._VerifiedEndpoint(ip=ip, use_sni=False))
        return None

    monkeypatch.setattr(cr, "_collect_system_ips", fake_sys_ips)
    monkeypatch.setattr(cr, "_collect_doh_ip_buckets", fake_doh_buckets)
    monkeypatch.setattr(cr, "_probe_tls_ip", fake_probe)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: cr._resolve_verified_cdn_endpoints("mmbiz.qpic.cn"), range(4)))

    assert doh_calls == 1
    assert all(r == [cr._VerifiedEndpoint(ip="203.0.113.20", use_sni=False)] for r in results)
    assert cr.resolve_verified_cdn_ips("mmbiz.qpic.cn") == ["203.0.113.20"]

    # 4. 全部探测失败时仅短缓存（_EMPTY_CACHE_TTL_SECONDS），过期后能自动恢复
    cr._VERIFIED_ENDPOINT_CACHE.clear()
    monkeypatch.setattr(cr, "_probe_tls_ip", lambda *a, **kw: None)
    assert cr._resolve_verified_cdn_endpoints("res.wx.qq.com") == []
    ts, cached_empty = cr._VERIFIED_ENDPOINT_CACHE["res.wx.qq.com"]
    assert cached_empty == []
    cr._VERIFIED_ENDPOINT_CACHE["res.wx.qq.com"] = (ts - cr._EMPTY_CACHE_TTL_SECONDS - 1.0, [])
    monkeypatch.setattr(
        cr, "_probe_tls_ip", lambda h, ip, timeout=2.5, *, use_sni=True: (0.02, cr._VerifiedEndpoint(ip, use_sni))
    )
    assert cr.resolve_verified_cdn_ips("res.wx.qq.com") != []


def test_fetch_wechat_cdn_survives_fake_ip_dns_and_accepts_image_jpg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fake-IP（198.18.0.0/15）下白名单微信 CDN 仍走直连，非白名单域名仍被 check_public_url 拦截。"""
    import socket

    from PIL import Image

    from editorial_review.ingest import cdn_resolver as cr

    def fake_getaddrinfo(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.0.5", 443))]

    monkeypatch.setattr(base.socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(
        cr,
        "fetch_wechat_cdn_direct",
        lambda url, *, limit, timeout=10.0: (b"ok-bytes", "image/jpeg", 200, url),
    )

    data, mime, status, _ = base.fetch("https://mmbiz.qpic.cn/demo/640", base.check_public_url, limit=1024)
    assert (data, mime, status) == (b"ok-bytes", "image/jpeg", 200)

    with pytest.raises(ValueError, match="公网地址"):
        base.fetch("https://example.org/demo.png", base.check_public_url, limit=1024)

    # image/jpg 归并至 image/jpeg
    jpg_buf = BytesIO()
    Image.new("RGB", (8, 8), "green").save(jpg_buf, "JPEG")
    from editorial_review.models import AssetRef

    ref = AssetRef("ajpg1", "image", "https://mmbiz.qpic.cn/a.jpg", "2" * 64)
    saved = base.AssetStore(tmp_path).persist(ref, jpg_buf.getvalue(), "image/jpg")
    assert saved.status == "downloaded"
    assert saved.mime_type == "image/jpeg"


def test_cdn_resolver_redirect_and_stale_cache_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 302 站内白名单跳转、越界跳转拦截及缓存节点失效后的自动刷新重试。"""
    from editorial_review.ingest import cdn_resolver as cr

    class FakeResp:
        def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
            self.status = status
            self._headers = {k.lower(): v for k, v in headers.items()}
            self._body = body

        def getheader(self, name: str, default: str | None = None) -> str | None:
            return self._headers.get(name.lower(), default)

        def read(self, n: int = -1) -> bytes:
            return self._body if n < 0 else self._body[:n]

    calls: list[tuple[str, bool, str]] = []

    class FakeConn:
        def __init__(self, target_ip: str, sni_host: str, *, use_sni: bool = True, timeout: float, context) -> None:
            self.target_ip = target_ip
            self.sni_host = sni_host
            self.use_sni = use_sni
            self.path = ""

        def request(self, method: str, path: str, headers: dict[str, str] | None = None) -> None:
            self.path = path
            calls.append((self.target_ip, self.use_sni, path))
            if self.target_ip == "203.0.113.1":
                raise TimeoutError("stale node")

        def getresponse(self) -> FakeResp:
            if self.path == "/redir":
                return FakeResp(302, {"Location": "https://mmbiz.qpic.cn/final"}, b"")
            if self.path == "/bad-redir":
                return FakeResp(302, {"Location": "https://example.org/evil"}, b"")
            return FakeResp(200, {"Content-Type": "image/png", "Content-Length": "4"}, b"PNG!")

        def close(self) -> None:
            pass

    cr._VERIFIED_ENDPOINT_CACHE.clear()
    cr._VERIFIED_ENDPOINT_CACHE["mmbiz.qpic.cn"] = (
        cr.time.monotonic(),
        [cr._VerifiedEndpoint("203.0.113.1", use_sni=True)],
    )

    def fake_resolve(host: str, *, force_refresh: bool = False):
        if force_refresh:
            eps = [cr._VerifiedEndpoint("203.0.113.2", use_sni=False)]
            cr._VERIFIED_ENDPOINT_CACHE[host] = (cr.time.monotonic(), eps)
            return eps
        return list(cr._VERIFIED_ENDPOINT_CACHE[host][1])

    monkeypatch.setattr(cr, "_PinnedHTTPSConnection", FakeConn)
    monkeypatch.setattr(cr, "_resolve_verified_cdn_endpoints", fake_resolve)

    data, ct, status, final_url = cr.fetch_wechat_cdn_direct("https://mmbiz.qpic.cn/redir", limit=1024)
    assert (data, ct, status, final_url) == (b"PNG!", "image/png", 200, "https://mmbiz.qpic.cn/final")
    assert ("203.0.113.1", True, "/redir") in calls
    assert ("203.0.113.2", False, "/redir") in calls
    assert ("203.0.113.2", False, "/final") in calls

    with pytest.raises(OSError, match="白名单"):
        cr.fetch_wechat_cdn_direct("https://mmbiz.qpic.cn/bad-redir", limit=1024)
