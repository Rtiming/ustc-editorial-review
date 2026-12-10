"""全包共享的核心数据契约定义。

所有采集、解析、渲染、规则加载、审校与报告模块仅通过本文件定义的数据结构交互，
避免把微信公众号或单一来源的内部实现细节耦合进审校逻辑。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

SCHEMA_VERSION = "2.0"

VALID_DIMENSIONS = (
    "compliance",
    "fact",
    "language",
    "layout_visual",
    "release_readiness",
)

VALID_SEVERITIES = ("blocker", "major", "minor", "suggestion", "info")
VALID_LEGACY_SEVERITIES = ("blocker", "warning", "suggestion")
VALID_EXECUTORS = (
    "deterministic_offline",
    "render_visual",
    "semantic_llm",
    "human_gate",
)
VALID_COVERAGE_STATES = ("complete", "partial", "unavailable", "not_applicable")


def severity_to_legacy(severity: str) -> str:
    """将 5 档细粒度严重度映射回旧规范库兼容的 3 档枚举。"""
    if severity == "blocker":
        return "blocker"
    if severity in ("major", "minor"):
        return "warning"
    return "suggestion"


@dataclass
class AssetRef:
    """文档引用的图片、样式表或媒体资产（全链路脱敏引用）。"""

    asset_id: str
    kind: str  # image | stylesheet | cover | icon | svg_external | media
    original_url: str  # 已脱敏URL或相对路径
    url_hash: str
    local_path: str | None = None
    sha256: str | None = None
    mime_type: str | None = None
    byte_size: int | None = None
    status: str = "referenced"  # downloaded | referenced | missing | failed
    width: int | None = None
    height: int | None = None
    data_ratio: float | None = None
    alt: str = ""
    occurrence_count: int = 1
    block_ids: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AssetRef":
        return cls(**data)


@dataclass
class LinkEntity:
    """正文、元数据或交互组件中的可见与隐藏链接/跳转实体。"""

    link_id: str
    kind: str  # anchor | hidden_anchor | read_more | miniprogram | mp_profile | vote | audio | video | iframe | svg_link | raw_text_url | qr_code
    url: str = ""
    text: str = ""
    block_id: str | None = None
    dom_selector: str | None = None
    is_hidden: bool = False
    hidden_reasons: list[str] = field(default_factory=list)
    target_appid: str | None = None
    target_path: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LinkEntity":
        return cls(**data)


@dataclass
class ContentBlock:
    """源通道无关的稳定正文块，供确定性/语义/视觉检查统一锚定。"""

    block_id: str
    paragraph_index: int  # 0-based
    role: str  # title | heading | subheading | paragraph | caption | footer | svg_text | list_item | quote | table_cell
    text: str
    html_snippet: str = ""
    dom_selector: str | None = None
    in_svg_foreign_object: bool = False
    inline_font_sizes_px: list[float] = field(default_factory=list)
    inline_colors: list[str] = field(default_factory=list)
    inline_bg_colors: list[str] = field(default_factory=list)
    has_bold: bool = False
    asset_ids: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ContentBlock":
        return cls(**data)


@dataclass
class DocumentMetadata:
    """统一文档元数据（兼容微信预览、正式推文、秀米、DOCX/MD 等多源）。"""

    title: str = ""
    title_sources: dict[str, str] = field(default_factory=dict)
    digest: str = ""
    author: str = ""
    account_name: str = ""
    account_id: str = ""
    account_alias: str = ""
    cover_url: str = ""
    cover_variants: dict[str, str] = field(default_factory=dict)
    copyright_stat: int | None = None
    is_original: bool | None = None
    original_statement: str = ""
    claim_source: dict[str, Any] = field(default_factory=dict)
    aigc_type: int | None = None
    aigc_wording: str = ""
    source_url: str = ""  # 微信“阅读原文”链接
    create_time_iso: str | None = None
    publish_time_iso: str | None = None
    server_time_iso: str | None = None
    ip_wording: dict[str, Any] = field(default_factory=dict)
    is_temp_preview: bool = False
    has_vote_widget: bool = False
    vote_info: dict[str, Any] = field(default_factory=dict)
    footer_credits: dict[str, str] = field(default_factory=dict)
    copyright_notice_text: str = ""
    raw_field_states: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DocumentMetadata":
        return cls(**data)


@dataclass
class SnapshotBundle:
    """采集阶段生成的本地不可变脱敏快照包。"""

    snapshot_id: str
    source_kind: str  # wechat_mp_preview | wechat_mp_article | xiumi_preview | html | markdown | docx | text
    source_ref: str  # 脱敏来源标识
    captured_at: str
    status: str  # ok | verification_required | expired | permission_required | error
    snapshot_dir: str
    raw_file: str | None = None
    sanitized_file: str | None = None
    raw_sha256: str = ""
    sanitized_sha256: str = ""
    http_status: int | None = None
    error_message: str | None = None
    assets: list[AssetRef] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SnapshotBundle":
        d = dict(data)
        d["assets"] = [AssetRef.from_dict(a) for a in d.get("assets", [])]
        return cls(**d)


@dataclass
class NormalizedDocument:
    """所有审核检查器消费的统一归一化文稿表示（NormalizedDocument/v2）。"""

    schema_version: str = SCHEMA_VERSION
    doc_id: str = ""
    source_kind: str = "unknown"
    source_ref: str = ""
    captured_at: str = ""
    snapshot_sha256: str = ""
    snapshot_dir: str | None = None
    sanitized_html_path: str | None = None
    metadata: DocumentMetadata = field(default_factory=DocumentMetadata)
    blocks: list[ContentBlock] = field(default_factory=list)
    links: list[LinkEntity] = field(default_factory=list)
    assets: list[AssetRef] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    coverage: dict[str, str] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def full_text(self) -> str:
        return "\n".join(b.text for b in self.blocks if b.text.strip())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "NormalizedDocument":
        d = dict(data)
        d["metadata"] = DocumentMetadata.from_dict(d.get("metadata", {}))
        d["blocks"] = [ContentBlock.from_dict(b) for b in d.get("blocks", [])]
        d["links"] = [LinkEntity.from_dict(x) for x in d.get("links", [])]
        d["assets"] = [AssetRef.from_dict(a) for a in d.get("assets", [])]
        return cls(**d)


@dataclass
class RenderCell:
    """单个视口 × 色系渲染验收格的实测结果。"""

    cell_id: str
    profile_name: str  # mobile_small_320 | mobile_se_375 | mobile_std_390 | mobile_large_430 | desktop_1280
    label: str
    width: int
    height: int
    dpr: float
    is_mobile: bool
    color_scheme: str  # light | dark
    status: str  # ok | partial | unavailable | failed
    reason: str | None = None
    screenshot_paths: list[str] = field(default_factory=list)
    full_page_screenshot: str | None = None
    page_scroll_height: int = 0
    article_content_width: float | None = None
    darkmode_engine_detected: bool = False
    darkmode_styles_applied: int = 0
    computed_body_bg: str | None = None
    computed_body_color: str | None = None
    loaded_images: int = 0
    broken_images: int = 0
    loaded_stylesheets: int = 0
    missing_assets: list[str] = field(default_factory=list)
    probes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RenderCell":
        return cls(**data)


@dataclass
class RenderReport:
    """整篇文稿多端/深浅色渲染复现总报告。"""

    schema_version: str = SCHEMA_VERSION
    doc_id: str = ""
    replay_mode: str = "skipped"  # wechat_native_darkmode | generic_html | skipped
    browser_executable: str = ""
    browser_version: str = ""
    rendered_at: str = ""
    cells: list[RenderCell] = field(default_factory=list)
    cross_theme_findings: list[dict[str, Any]] = field(default_factory=list)
    qr_scan_results: list[dict[str, Any]] = field(default_factory=list)
    animation_inspections: list[dict[str, Any]] = field(default_factory=list)
    dynamic_component_findings: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RenderReport":
        d = dict(data)
        d["cells"] = [RenderCell.from_dict(c) for c in d.get("cells", [])]
        return cls(**d)


@dataclass
class IssueLocation:
    """精确到块/字符区间/DOM选择器/视口截图坐标的可移植定位结构。"""

    area: str  # metadata | title | digest | body | footer | link | image | visual | workflow
    block_id: str | None = None
    paragraph_index: int | None = None  # 0-based
    char_span: list[int] | None = None  # [start, end) Unicode 码点偏移
    quote: str = ""
    context_before: str = ""
    context_after: str = ""
    dom_selector: str | None = None
    field_name: str | None = None
    asset_id: str | None = None
    viewport: str | None = None  # 例如 "375x667@2x"
    color_scheme: str | None = None  # light | dark
    bbox: list[float] | None = None  # [x, y, w, h] CSS px
    screenshot_ref: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "IssueLocation":
        return cls(**data)


@dataclass
class AuditIssue:
    """单条结构化审校意见（兼顾机器处理、SARIF 导出与编辑直接改稿）。"""

    issue_id: str
    fingerprint: str
    dimension: str  # compliance | fact | language | layout_visual | release_readiness
    category: str
    rule_id: str
    rule_ref: str
    title: str
    reason: str
    suggestion: str
    executor: str  # deterministic_offline | render_visual | semantic_llm | human_gate
    severity: str  # blocker | major | minor | suggestion | info
    legacy_severity: str = ""
    confidence: str = "high"  # high | medium | low
    state: str = "confirmed"  # confirmed | suspected | unverifiable
    resolution: str = "open"  # open | accepted | fixed | rejected
    fix_effort: str = "local_edit"  # one_click | local_edit | needs_source | human_decision
    auto_fixable: bool = False
    rule_status: str = "confirmed"  # confirmed | candidate
    location: IssueLocation = field(default_factory=lambda: IssueLocation(area="body"))
    related_locations: list[IssueLocation] = field(default_factory=list)
    before: str | None = None
    after: str | None = None
    source_refs: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.legacy_severity:
            self.legacy_severity = severity_to_legacy(self.severity)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AuditIssue":
        d = dict(data)
        d["location"] = IssueLocation.from_dict(d.get("location", {"area": "body"}))
        d["related_locations"] = [IssueLocation.from_dict(loc) for loc in d.get("related_locations", [])]
        return cls(**d)


@dataclass
class UnverifiedItem:
    """显式记录因缺素材、未接后台、权限受限或需人工确认而无法闭环的项。"""

    item_id: str
    dimension: str
    check_ref: str
    required: bool
    reason: str
    next_action: str
    rule_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "UnverifiedItem":
        return cls(**data)


@dataclass
class HumanGateItem:
    """三审三校、授权确认、真机扫码终验等人工门控登记项。"""

    gate_id: str
    title: str
    rule_id: str
    role: str
    required: bool = True
    status: str = "pending"  # pending | approved | rejected | waived
    reviewer: str | None = None
    decided_at: str | None = None
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "HumanGateItem":
        return cls(**data)


@dataclass
class AuditReport:
    """单次审校运行的完整主报告，供 JSON / SARIF / Markdown / HTML 同源导出。"""

    schema_version: str = SCHEMA_VERSION
    run_id: str = ""
    generated_at: str = ""
    engine_version: str = "2.0.0"
    doc_id: str = ""
    source_kind: str = ""
    source_ref: str = ""
    snapshot_sha256: str = ""
    document_title: str = ""
    target_platform: str = "wechat_mp"
    document_kind: str = "general"
    organization: str | None = None
    profiles_applied: list[dict[str, Any]] = field(default_factory=list)
    profile_conflicts: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    coverage: dict[str, str] = field(default_factory=dict)
    metadata_snapshot: dict[str, Any] = field(default_factory=dict)
    content_context: dict[str, Any] = field(default_factory=dict)
    stats: dict[str, Any] = field(default_factory=dict)
    render_matrix: list[dict[str, Any]] = field(default_factory=list)
    animation_inspections: list[dict[str, Any]] = field(default_factory=list)
    dynamic_component_findings: list[dict[str, Any]] = field(default_factory=list)
    kb_matches: list[dict[str, Any]] = field(default_factory=list)
    entity_verification_queue: list[dict[str, Any]] = field(default_factory=list)
    issues: list[AuditIssue] = field(default_factory=list)
    unverified: list[UnverifiedItem] = field(default_factory=list)
    human_gates: list[HumanGateItem] = field(default_factory=list)
    semantic_packet_ref: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AuditReport":
        d = dict(data)
        d["issues"] = [AuditIssue.from_dict(x) for x in d.get("issues", [])]
        d["unverified"] = [UnverifiedItem.from_dict(x) for x in d.get("unverified", [])]
        d["human_gates"] = [HumanGateItem.from_dict(x) for x in d.get("human_gates", [])]
        return cls(**d)
