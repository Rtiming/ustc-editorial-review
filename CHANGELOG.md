# 更新记录

## 2.6.0（2027-01-02）

- 去单一高校绑定与通用项目命名（`editorial-review`）：默认审稿规则集与PDF/HTML报告表头全面改为机构中立的通用中文新媒体规范（特定高校示范层如`ustc_campus_media`仅在显式指定或自动命中对应账号时按继承链加载）；新增通用新媒体编辑部开箱预设`org_general_team`与可运行示例目录`examples/`，同时保留`ustc-editorial-review`命令别名与旧配置目录平滑兼容。
- 秀米、通用网页链接与富HTML/MHTML格式支持：秀米适配器扩展覆盖`*.xiumi.us`与`*.xiumius.cn`全域名并自动合成离线回放HTML以支持手机深浅色渲染与红框圈注；新增`WebArticleAdapter`支持任意公网新闻网、编辑器分享页与远程Markdown链接（含公网SSRF防护与验证页即停）；本地文件新增浏览器“另存为单一文件”`.mhtml`/`.mht`归档解包及秀米/135纯HTML片段自动补全。

## 2.5.0（2027-01-02）

- 成熟三审三校边界与极简修改单：自动识别导语/结语散文诗式抒情短句（`rhetorical_register="lyrical"`），遵循“错必改、疑则商、可改可不改坚决不改”豁免修辞省主语与节令过渡挑刺；校准SVG描边艺术标题与页尾免责声明对比度分级；重构为页边短批注呈现，并在完整报告外同步导出一页式精简修改单（`audit_brief.pdf` / `audit_brief.md`）。
- 审核层次与组织专项扩展：按公众号主体自动匹配组织规则包与文稿体裁，新增中国科学技术大学学生会专项`org_ustc_xsh`；折叠`#js_content`顶层容器级联溢出重复告警，将问题划分为“本稿必改层/账号模板层/来稿原貌层”；新增“即将开启”与已过起始日时间线矛盾、起止日期误用破折号及同篇中英混排间距一致性离线检查。
- 便捷编排与三级可交付部署：`editorial-review run`支持省略`--out`自动建档；新增`apply-semantic`（原地合并语义查证并续接`draft_id`）、`summary`（按编辑角色与作用域一屏分流）、`workspace init`（含`--create-org`快速初始化新学院/社团）、`mcp-config`、`doctor --tier`（`standalone`/`team`/`full`）及跨平台一键部署脚本`tools/bootstrap.sh`、`tools/bootstrap.ps1`与`docs/部署与交接指南.md`。

## 2.4.0（2026-12-15）

- 微信静态CDN拉取修复：为白名单静态资源域名增加两阶段TLS探测（标准SNI优先，代理嗅探黑洞时回退严格`CERT_REQUIRED`+SAN校验无SNI直连）、按主机加锁与分桶轮询、短空缓存重试及Fake-IP快通，彻底解决TUN代理SNI覆写导致的图片与样式表加载失败。
- 语义审校引擎升级：`semantic_review_packet.json`补充完整`metadata`、`block.role`、组织事实与7类预筛线索`semantic_signals`（匿名直引、列举后接“等地”、时间线与阶段过渡、数目清单、图注衔接、科普原理），重写8项审稿提示词并支持外标题/摘要原文落地与同轮去重；新增独立语义规则`editorial.semantic_logic_science_and_prose`。
- 离线文本与解析增强：解除对微信/秀米`blockquote`卡片的整段跳过；新增`offline.text.direct_quote_and_prose`初筛匿名直引（含AI腔特征）与声称数目不符；扩充高频搭配错词表；支持研支团穷尽服务地误加“等地”与在训阶段时间线离线检出；语义升级项自动折叠同位置离线初筛并补齐中文分类标签；扩展页尾“图文/审校/美编”等署名栏识别。

## 2.3.0（2026-12-10）首个公开版本

- 以AGPL-3.0-or-later开源。
- 随包发布脱敏后的公开基线规范库；未绑定业务工作区时自动使用，测试默认也只用它，不读本机配置。
- 外部知识库与公众号归档库MCP通道改为默认关闭，命令只从本机配置`brain_mcp_cmd`、`wemp_mcp_cmd`或环境变量读取。
- 版本号统一由`editorial_review.__version__`提供；非可编辑安装时随包带上渲染探针脚本与基线规范库；Pillow改为必需依赖，修复不装可选组件时无法启动。
- 新增公开发布卫生测试、三系统CI与`tools/export_baseline_rules.py`。
- Windows：外部通道命令字符串保留反斜杠路径；MCP子进程统一UTF-8收发；公众号归档通道改用读线程，修复`select`不支持管道导致的不可用。

## 2.2.0（2026-12-03）

- 政治表述词库、社团管指委专项、`review-only` MCP模式与Windows支持。
