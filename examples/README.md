# 快速体验与自定义规则包示例

本目录提供无需真实微信链接即可开箱试跑的样稿，以及不绑定任何特定学校的自定义团队规则包范例。

## 1. 一条命令体验全链路审稿（含一页式意见单PDF）

在仓库根目录执行（以当前时间为2027-01-02为例，样稿内置了典型真实隐患与散文诗导语）：

```bash
editorial-review run examples/sample_post.html --org org_general_team --brief
```

运行完成后，输出目录会生成可直接转发给作者/美编的一页精简意见单`audit_brief.pdf`（及`audit_brief.md`）：
- 自动保护开篇6行散文诗式短句（不把承前省略主语“我们”误判为病句）；
- 检出“截止目前”（应为“截至目前”）、未定稿多选占位符`【东馆报告厅/西馆研讨室】`、起止日期误用破折号`——`、2027年1月5日星期写错（应为星期二而非星期三）、声称“三个投稿方向”但只列了2项、中英文间距体例不统一，以及文末蓝色署名底卡高度固定44px导致“审核｜周明远”被裁切。

## 2. 支持的全部稿源格式速查

```bash
# 微信公众号已发布文章或临时预览链接
editorial-review run "https://mp.weixin.qq.com/s?..." --brief

# 秀米排版预览链接（v.xiumi.us / h5.xiumi.us / v.xiumius.cn 等均支持多端渲染与红框圈注）
editorial-review run "https://v.xiumi.us/board/v5/..." --brief

# 任意公开网页链接（新闻网预览页、135编辑器分享页、专栏文章、远程Markdown）
editorial-review run "https://news.example.org/2027/post.html" --brief

# 浏览器“另存为单一文件”导出的 .mhtml / .mht 归档，或本地 .html（含秀米/135复制出的纯HTML片段）
editorial-review run "./保存的预览页.mhtml" --brief
editorial-review run "./xiumi_fragment.html" --brief

# 本地 Word (.docx)、Markdown (.md) 或纯文本 (.txt)
editorial-review run "./新闻初稿.docx" --skip-render --no-pdf --brief
```

## 3. 三十秒创建属于自己团队的规则包

无论你是高校学生媒体、学院/部门公众号、政务号还是企业技术博客，默认规则库均不绑定任何特定学校：

```bash
editorial-review workspace init "./我的审稿工作区" \
  --create-org org_my_team \
  --org-title "星海青年新媒体中心" \
  --bind
```

随后参考本目录的`custom_org_profile.json`，打开`./我的审稿工作区/规范库/profiles/org_my_team.json`，在`canonical_terms`填入你们团队和常设栏目的标准写法与常见错写即可生效。
