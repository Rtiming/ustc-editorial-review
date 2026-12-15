import json
import re
from pathlib import Path

from ..models import IssueLocation
from ..redaction import find_secret_leaks
from ..report.json_exporter import clean_text
from .base import make_issue, pending, registry


def field_issue(ctx, r, field, title, reason, suggestion, severity="suggestion"):
    value = getattr(ctx.doc.metadata, field, "")
    return make_issue(
        ctx,
        r,
        field,
        title,
        reason,
        suggestion,
        severity=severity,
        location=IssueLocation("metadata", field_name=field, quote=str(value or "")[:180]),
    )


@registry.register("offline.meta.title_and_digest")
def title_digest(ctx, r):
    m, out = ctx.doc.metadata, []
    if not m.title.strip():
        out.append(field_issue(ctx, r, "title", "缺少标题", "标题为空", "填写本期标题", "major"))
    elif len(m.title) > 32:
        out.append(
            field_issue(
                ctx,
                r,
                "title",
                "标题偏长",
                f"共 {len(m.title)} 个字符",
                "将主题与关键信息前置",
                "minor" if len(m.title) > 64 else "suggestion",
            )
        )
    if len({v.strip() for v in m.title_sources.values() if v.strip()}) > 1:
        out.append(
            field_issue(
                ctx,
                r,
                "title_sources",
                "标题来源不一致",
                str(m.title_sources),
                "逐项对齐本期标题",
                "minor",
            )
        )
    if ctx.rule_bundle.target_platform == "wechat_mp" and (not m.digest.strip() or m.digest.strip() == m.title.strip()):
        out.append(
            field_issue(ctx, r, "digest", "简介缺少独立信息", "简介为空或复述标题", "补充读者需要知道的活动要点")
        )
    return out, []


@registry.register("offline.meta.cover_and_author")
def cover(ctx, r):
    m = ctx.doc.metadata
    if ctx.rule_bundle.target_platform != "wechat_mp":
        return [], []
    authorship = (ctx.doc.extra.get("content_context") or {}).get("authorship_mode", "staff_original")
    issues = []
    if not (m.cover_url or any(m.cover_variants.values())):
        issues.append(field_issue(ctx, r, "cover_url", "待补封面图", "封面图未填写", "在发布界面核对并补齐"))
    if not m.author.strip():
        if authorship in ("multi_contributor_compilation", "official_notice"):
            issues.append(
                field_issue(
                    ctx,
                    r,
                    "author",
                    "作者栏留空（多人汇编/通知类常见）",
                    "多人投稿汇编或正式通知常留空作者栏，或填写组织/供稿单位合署",
                    "按本号惯例决定留空或填写组织/供稿单位名称",
                    "info",
                )
            )
        else:
            issues.append(field_issue(ctx, r, "author", "待补作者栏", "作者栏未填写", "在发布界面核对并补齐"))
    return issues, []


@registry.register("offline.meta.original_and_aigc")
def original(ctx, r):
    if ctx.rule_bundle.target_platform != "wechat_mp":
        return [], []
    authorship = (ctx.doc.extra.get("content_context") or {}).get("authorship_mode", "staff_original")
    c_stat = ctx.doc.metadata.copyright_stat
    if c_stat == 0 and authorship in ("multi_contributor_compilation", "contributed_submission", "authorized_reprint"):
        orig_reason = f"采集值 {c_stat}（未标原创）；本文属投稿/汇编/转载类内容，不勾选微信原创声明通常符合平台规范"
        orig_action = "保留来稿或转载授权记录即可，非独创汇编稿无需勾选原创"
    else:
        orig_reason = f"采集值 {c_stat}"
        orig_action = "核对原创声明或转载授权记录"
    return [
        field_issue(ctx, r, "copyright_stat", "原创声明状态", orig_reason, orig_action, "info"),
        field_issue(
            ctx,
            r,
            "aigc_type",
            "生成合成内容标识状态",
            f"采集值 {ctx.doc.metadata.aigc_type}",
            "与作者核实素材来源及标注义务",
            "info",
        ),
    ], []


@registry.register("offline.meta.footer_credits", "offline.regex.footer_credits")
def credits(ctx, r):
    m = ctx.doc.metadata
    footer = "\n".join(b.text for b in ctx.doc.blocks[-8:])
    labels = r.params.get("required_labels", [])
    present = set(m.footer_credits) | set(
        re.findall(
            r"(编辑|校对|校审|审校|审阅|初审|复审|终审|审核|责编|文案|图文|文字|图片|摄影|排版|美编|供稿)\s*[：:丨|｜]",
            footer,
        )
    )
    missing = [k for k in labels if k not in present]
    issues = []
    if missing or not present:
        issues.append(
            field_issue(
                ctx,
                r,
                "footer_credits",
                "核对文末署名",
                "未找到" + ("、".join(missing) or "署名栏"),
                "按本组织本期分工核对署名",
            )
        )
    if re.search("如.{0,4}侵权.{0,10}删除", footer + m.copyright_notice_text):
        issues.append(
            field_issue(
                ctx,
                r,
                "copyright_notice_text",
                "核对事前授权",
                "事后删除声明不足以证明已取得许可",
                "补核原作者授权记录",
                "minor",
            )
        )
    return issues, []


@registry.register("offline.ingest.wx_preview_safety")
def preview(ctx, r):
    out, missing = [], []
    if ctx.doc.metadata.is_temp_preview:
        out.append(
            field_issue(
                ctx,
                r,
                "is_temp_preview",
                "临时预览",
                "预览通常约12小时或500次浏览有效，改稿可能使链接失效",
                "以本次快照定位，改稿后复审",
                "info",
            )
        )
    texts = [json.dumps(ctx.doc.to_dict(), ensure_ascii=False)]
    if ctx.doc.sanitized_html_path:
        path = Path(ctx.doc.sanitized_html_path)
        if not path.is_absolute() and ctx.doc.snapshot_dir:
            path = Path(ctx.doc.snapshot_dir) / path
        try:
            texts.append(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            missing.append(pending(r, "无法读取脱敏快照", "核对快照文件"))
    elif ctx.doc.metadata.is_temp_preview:
        missing.append(pending(r, "缺少快照正文", "检查脱敏后的快照文件"))
    doc_text = re.sub(r"%5bREDACTED%5d", "[REDACTED]", texts[0], flags=re.I)
    html_texts = [re.sub(r"%5bREDACTED%5d", "[REDACTED]", t, flags=re.I) for t in texts[1:]]
    # 仅对结构化文档 JSON 同时执行严格清洗差分；4MB 压缩网页脚本中含有合法的 key/token 变量语法，
    # 因此对 HTML 正本采用高精准度的 find_secret_leaks 检查实际未脱敏凭据。
    has_leak = bool(find_secret_leaks(doc_text) or clean_text(doc_text) != doc_text) or any(
        bool(find_secret_leaks(t)) for t in html_texts
    )
    if has_leak:
        out.append(
            field_issue(
                ctx,
                r,
                "source_url",
                "快照含未脱敏凭据",
                "检测到凭据字段仍有值",
                "重新脱敏并替换该快照",
                "blocker",
            )
        )
    return out, missing
