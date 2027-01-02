(() => {
    "use strict";

    const selector = element => {
        const path = [];
        for (let el = element; el; el = el.parentElement) {
            if (el.id && document.getElementById(el.id) === el) {
                path.unshift("#" + CSS.escape(el.id));
                break;
            }
            let index = 1;
            for (let prior = el.previousElementSibling; prior; prior = prior.previousElementSibling) {
                if (prior.localName === el.localName && prior.namespaceURI === el.namespaceURI) index++;
            }
            path.unshift(CSS.escape(el.localName) + ":nth-of-type(" + index + ")");
        }
        return path.join(" > ");
    };
    const bounds = rect => ({x: rect.left + scrollX, y: rect.top + scrollY,
        width: rect.width, height: rect.height});
    const limit = (items, n = 30) => items.slice(0, n);
    const rgb = value => {
        const m = value.match(/^rgba?\(\s*([\d.]+)[, ]+([\d.]+)[, ]+([\d.]+)(?:\s*[,/]\s*([\d.]+))?\s*\)$/);
        return m ? [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])] : null;
    };
    const over = (fg, bg) => {
        const alpha = fg[3] + bg[3] * (1 - fg[3]);
        if (!alpha) return [0, 0, 0, 0];
        return [...fg.slice(0, 3).map((value, i) => (value * fg[3] + bg[i] * bg[3] * (1 - fg[3])) / alpha), alpha];
    };
    const luminance = color => color.slice(0, 3).reduce((total, channel, i) => {
        const v = channel / 255;
        return total + [0.2126, 0.7152, 0.0722][i] * (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
    }, 0);

    window.__runEditorialProbes = () => {
        const root = document.querySelector("#js_content") || document.body;
        const html = document.documentElement;
        const style = new WeakMap();
        const css = el => {
            if (!style.has(el)) style.set(el, getComputedStyle(el));
            return style.get(el);
        };
        const visibility = new WeakMap();
        const hidden = el => {
            if (!el) return [];
            if (!visibility.has(el)) {
                const own = css(el);
                const reasons = [...hidden(el.parentElement)];
                if (own.display === "none") reasons.push("display:none");
                if (own.visibility !== "visible") reasons.push("visibility:" + own.visibility);
                if (+own.opacity === 0) reasons.push("opacity:0");
                if (own.contentVisibility === "hidden") reasons.push("content-visibility:hidden");
                visibility.set(el, [...new Set(reasons)]);
            }
            return visibility.get(el);
        };
        const background = el => {
            let color = [0, 0, 0, 0];
            let complex = false;
            const fo = el.closest?.("foreignObject");
            if (fo) {
                const hostSvg = fo.closest("svg");
                if (hostSvg && (css(hostSvg).backgroundImage !== "none" ||
                    hostSvg.querySelector("image, use, linearGradient, radialGradient, rect[fill]:not([fill='none']), path[fill]:not([fill='none'])"))) {
                    complex = true;
                }
            }
            for (let item = el; item && color[3] < 0.999; item = item.parentElement) {
                const current = css(item);
                complex ||= current.backgroundImage !== "none" || Number(current.opacity) < 1;
                color = over(color, rgb(current.backgroundColor) || [0, 0, 0, 0]);
            }
            return {color: over(color, [255, 255, 255, 1]), kind: complex ? "complex" : "solid"};
        };
        const hasStrokeOrShadow = appearance => {
            const sw = parseFloat(appearance.webkitTextStrokeWidth || "0");
            if (Number.isFinite(sw) && sw >= 0.5) {
                const sc = rgb(appearance.webkitTextStrokeColor || "");
                if (!sc || sc[3] > 0.15) return true;
            }
            const ts = (appearance.textShadow || "").trim();
            return Boolean(ts && ts !== "none");
        };
        const textNodes = [];
        const hasText = new Set();
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
            const el = node.parentElement;
            const text = node.nodeValue.trim();
            if (!text || !el || el.closest("script,style,noscript,template,svg title,svg desc") || hidden(el).length) continue;
            const size = parseFloat(css(el).fontSize);
            if (!size) continue;
            const range = document.createRange();
            range.selectNodeContents(node);
            const rects = [...range.getClientRects()].filter(rect => rect.width > 0.5 && rect.height > 0.5);
            if (!rects.length) continue;
            for (let item = el; item && root.contains(item); item = item.parentElement) hasText.add(item);
            textNodes.push({el, text, size, rects});
        }
        const describe = (item, rect = item.rects[0]) => ({
            text: item.text.slice(0, 180), selector: selector(item.el), bbox: bounds(rect),
        });

        const text_overlaps = [];
        const fragments = textNodes.flatMap(item => item.rects.map(rect => ({item, rect})));
        fragments.sort((a, b) => a.rect.top - b.rect.top || a.rect.left - b.rect.left);
        const seenPairs = new Set();
        for (let i = 0; i < fragments.length && text_overlaps.length < 30; i++) {
            const a = fragments[i];
            for (let j = i + 1; j < fragments.length && text_overlaps.length < 30; j++) {
                const b = fragments[j];
                if (b.rect.top >= a.rect.bottom - 2) break;
                const x = Math.min(a.rect.right, b.rect.right) - Math.max(a.rect.left, b.rect.left);
                const y = Math.min(a.rect.bottom, b.rect.bottom) - Math.max(a.rect.top, b.rect.top);
                if (x <= 0 || y <= 2) continue;
                const first = a.item.el, second = b.item.el;
                if (first.contains(second) || second.contains(first)) continue;
                if (first.closest('[aria-hidden="true"], [data-editorial-decoration]') ||
                    second.closest('[aria-hidden="true"], [data-editorial-decoration]')) continue;
                const ratio = x * y / Math.min(a.rect.width * a.rect.height, b.rect.width * b.rect.height);
                if (ratio <= 0.15) continue;
                const one = describe(a.item, a.rect), two = describe(b.item, b.rect);
                const key = JSON.stringify([one.selector, two.selector, one.text, two.text].sort());
                if (!seenPairs.has(key)) {
                    seenPairs.add(key);
                    text_overlaps.push({first: one, second: two, overlap_ratio: ratio, overlap_height: y,
                        text_a: one.text, text_b: two.text, selector: one.selector, bbox: one.bbox});
                }
            }
        }

        const raw_horizontal_overflows = [];
        const raw_clipped_elements = [];
        const horizontalScroller = element => {
            for (let el = element.parentElement; el && el !== document.body; el = el.parentElement) {
                if (/^(auto|scroll)$/.test(css(el).overflowX) && el.scrollWidth > el.clientWidth + 2) return el;
            }
            return null;
        };
        const clippedByAncestor = element => {
            for (let el = element.parentElement; el && el !== document.body; el = el.parentElement) {
                if (/^(hidden|clip)$/.test(css(el).overflowX)) return true;
            }
            return false;
        };
        if (html.scrollWidth > html.clientWidth + 2) {
            raw_horizontal_overflows.push({el: html, data: {selector: "html", scroll_width: html.scrollWidth, client_width: html.clientWidth,
                overflow_px: html.scrollWidth - html.clientWidth, bbox: bounds(html.getBoundingClientRect())}});
        }
        for (const el of [root, ...root.querySelectorAll("*")]) {
            if (hidden(el).length) continue;
            const rect = el.getBoundingClientRect();
            if (!rect.width || !rect.height || (el.closest("svg") && rect.width <= 1 && rect.height <= 1)) continue;
            const parent = el.parentElement;
            const parentRect = parent?.getBoundingClientRect();
            const contained = parentRect && parentRect.width > 0 && el !== root;
            const exceedsParent = contained && rect.width > parentRect.width + 2 && css(parent).display !== "inline";
            const exceedsViewport = rect.right > html.clientWidth + 2 || rect.left < -2;
            const ownScroll = /^(auto|scroll)$/.test(css(el).overflowX);
            const overflowsSelf = !ownScroll && css(el).overflowX === "visible" &&
                el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 2;
            // 排除装饰性极细分割条、小装饰图标盒以及已被外层 overflow:hidden 刻意裁切的视觉背景元素
            const isSmallDecor = !hasText.has(el) && (rect.height <= 4 || rect.width < 60);
            const inClippedBanner = !hasText.has(el) && clippedByAncestor(el);
            if (!isSmallDecor && !inClippedBanner && raw_horizontal_overflows.length < 60 && !horizontalScroller(el) && (exceedsParent || exceedsViewport || overflowsSelf)) {
                raw_horizontal_overflows.push({el, data: {selector: selector(el), text: hasText.has(el) ? el.textContent.trim().slice(0, 120) : "",
                    bbox: bounds(rect), scroll_width: el.scrollWidth,
                    client_width: el.clientWidth, overflow_px: Math.max(0, rect.right - html.clientWidth,
                        -rect.left, el.scrollWidth - el.clientWidth, exceedsParent ? rect.width - parentRect.width : 0)}});
            }
            const clippedX = /^(hidden|clip)$/.test(css(el).overflowX) && el.scrollWidth > el.clientWidth + 3;
            const clippedY = /^(hidden|clip)$/.test(css(el).overflowY) && el.scrollHeight > el.clientHeight + 3;
            if (raw_clipped_elements.length < 60 && hasText.has(el) && (clippedX || clippedY)) {
                raw_clipped_elements.push({el, data: {selector: selector(el), bbox: bounds(rect), text: el.textContent.trim().slice(0, 180),
                    clipped_x: clippedX, clipped_y: clippedY, scroll_width: el.scrollWidth, scroll_height: el.scrollHeight,
                    client_width: el.clientWidth, client_height: el.clientHeight}});
            }
        }
        // 秀米/135 排版常含 4–6 层嵌套 <section>，同文本祖孙容器只保留最内层具体元素，避免同一卡片重复刷屏
        const dedupNested = entries => entries.filter((entry, idx) => {
            const txt = (entry.data.text || "").trim();
            if (!txt) return true;
            return !entries.some((other, j) =>
                j !== idx && entry.el.contains(other.el) && (other.data.text || "").trim() === txt
            );
        }).slice(0, 30).map(e => e.data);
        const horizontal_overflows = dedupNested(raw_horizontal_overflows);
        const clipped_elements = dedupNested(raw_clipped_elements);

        // 检测不透明色块/负边距卡片遮盖前方文字（典型如秀米 margin-bottom:-26px 标题在深色模式下被下方卡片截断）
        const text_box_occlusions = [];
        const filledBoxes = [];
        const parseZ = st => {
            const z = Number(st.zIndex);
            return Number.isFinite(z) ? z : 0;
        };
        const isDarkTheme = matchMedia("(prefers-color-scheme: dark)").matches;
        const darkmode_white_bg_containers = [];
        for (const el of root.querySelectorAll("*")) {
            if (hidden(el).length) continue;
            const rect = el.getBoundingClientRect();
            if (rect.width < 50 || rect.height < 16) continue;
            const st = css(el);
            const bg = rgb(st.backgroundColor);
            const bgAlpha = bg ? bg[3] : 0;
            // 微信 Darkmode 会把原浅色半透明渐变改写为不透明 rgb(...) 实底 linear-gradient，导致负边距卡片截断前方标题
            const hasOpaqueGradient =
                /gradient\(/i.test(st.backgroundImage) &&
                !/transparent|rgba\(\s*\d+\s*,\s*\d+\s*,\s*\d+\s*,\s*0(?:\.[0-4]\d*)?\s*\)/i.test(st.backgroundImage);
            const hasOpaqueBg = bgAlpha >= 0.55 || hasOpaqueGradient;
            if (hasOpaqueBg) {
                const parentSt = el.parentElement ? css(el.parentElement) : null;
                const paintsOverFlowText =
                    st.position !== "static" ||
                    /flex|grid/.test(st.display) ||
                    (parentSt && /flex|grid/.test(parentSt.display)) ||
                    Number(st.opacity) < 1 ||
                    st.transform !== "none" ||
                    st.zIndex !== "auto";
                if (paintsOverFlowText) {
                    filledBoxes.push({
                        el, rect, z: parseZ(st),
                        bg: bgAlpha >= 0.55 ? st.backgroundColor : st.backgroundImage.slice(0, 80),
                    });
                }
            }
            // 深色模式下带背景图容器却保留不透明纯白底（如秀米署名卡 PNG 背景在 #191919 上露白框）
            if (
                isDarkTheme &&
                darkmode_white_bg_containers.length < 15 &&
                rect.width >= 150 &&
                rect.height >= 45 &&
                st.backgroundImage !== "none" &&
                bg &&
                bg[3] >= 0.85 &&
                bg[0] >= 240 &&
                bg[1] >= 240 &&
                bg[2] >= 240
            ) {
                darkmode_white_bg_containers.push({
                    selector: selector(el),
                    bbox: bounds(rect),
                    background: st.backgroundColor,
                    text: (el.textContent || "").trim().slice(0, 80),
                    reason: `深色模式下带背景图容器仍保留纯白底色（${st.backgroundColor}），在深色背景上形成明显白框`,
                });
            }
        }
        const seenOccluded = new Set();
        for (const item of textNodes) {
            if (text_box_occlusions.length >= 25) break;
            const tEl = item.el;
            if (tEl.closest('[aria-hidden="true"], [data-editorial-decoration]')) continue;
            const tZ = parseZ(css(tEl));
            for (const tRect of item.rects) {
                if (tRect.height < 11 || tRect.width < 12) continue;
                let best = null;
                for (const box of filledBoxes) {
                    if (box.el === tEl || box.el.contains(tEl) || tEl.contains(box.el)) continue;
                    const later = Boolean(tEl.compareDocumentPosition(box.el) & Node.DOCUMENT_POSITION_FOLLOWING);
                    if (!(box.z > tZ || (box.z === tZ && later))) continue;
                    const ovX = Math.min(tRect.right, box.rect.right) - Math.max(tRect.left, box.rect.left);
                    const ovY = Math.min(tRect.bottom, box.rect.bottom) - Math.max(tRect.top, box.rect.top);
                    if (ovX < Math.max(10, tRect.width * 0.25) || ovY < Math.max(4, tRect.height * 0.22)) continue;
                    const ratio = (ovX * ovY) / Math.max(tRect.width * tRect.height, 1);
                    if (ratio < 0.18) continue;
                    if (!best || ratio > best.ratio) {
                        best = {box, ovY, ratio};
                    }
                }
                if (best) {
                    const blockHost = tEl.closest("p,h1,h2,h3,h4,h5,h6,li,td,th") || tEl;
                    const key = selector(blockHost) + "|" + selector(best.box.el);
                    const displayText = (blockHost.textContent || item.text).trim().slice(0, 120);
                    if (!seenOccluded.has(key)) {
                        seenOccluded.add(key);
                        text_box_occlusions.push({
                            text: displayText,
                            selector: selector(blockHost),
                            occluder_selector: selector(best.box.el),
                            occluder_bg: best.box.bg,
                            overlap_height: Number(best.ovY.toFixed(1)),
                            overlap_ratio: Number(best.ratio.toFixed(2)),
                            bbox: bounds(tRect),
                            reason: `文字「${displayText.slice(0, 30)}」被后续不透明色块（${best.box.bg}）遮挡约 ${Math.round(best.ratio * 100)}%`,
                        });
                    }
                    break;
                }
            }
        }

        const histogram = new Map();
        const tiny_text_nodes = [];
        const contrast_issues = [];
        let complexBackgroundCount = 0;
        let total = 0;
        for (const item of textNodes) {
            const weight = Array.from(item.text.replace(/\s/g, "")).length;
            histogram.set(item.size, (histogram.get(item.size) || 0) + weight);
            total += weight;
            if (item.size < 12 && tiny_text_nodes.length < 30) tiny_text_nodes.push({...describe(item), font_size_px: item.size});
            const appearance = css(item.el);
            const fg = rgb(item.el instanceof SVGElement ? appearance.fill : appearance.color);
            const bg = background(item.el);
            if (bg.kind === "complex" || !fg || hasStrokeOrShadow(appearance)) {
                complexBackgroundCount++;
                continue;
            }
            const levels = [luminance(over(fg, bg.color)), luminance(bg.color)].sort((a, b) => a - b);
            const ratio = (levels[1] + 0.05) / (levels[0] + 0.05);
            const threshold = item.size >= 24 || (item.size >= 18.6667 && Number(appearance.fontWeight) >= 700) ? 3 : 4.5;
            if (ratio < threshold && contrast_issues.length < 40) contrast_issues.push({
                ...describe(item), foreground: appearance.color, background: "rgb(" + bg.color.slice(0, 3).join(", ") + ")",
                bg_kind: bg.kind, ratio, contrast_ratio: ratio, threshold, font_size_px: item.size,
            });
        }
        const weighted = [...histogram].sort((a, b) => a[0] - b[0]);
        let cumulative = 0;
        const median = weighted.find(([, count]) => (cumulative += count) >= total / 2)?.[0] ?? null;
        const font_size_stats = {median_px: median, min_px: weighted[0]?.[0] ?? null,
            max_px: weighted.at(-1)?.[0] ?? null, histogram: Object.fromEntries(weighted), tiny_text_nodes};

        const image_checks = [];
        const visibleContent = fragments.map(({rect}) => rect);
        for (const img of document.images) {
            const rect = img.getBoundingClientRect();
            const natural_ratio = img.naturalHeight ? img.naturalWidth / img.naturalHeight : 0;
            const rendered_ratio = rect.height ? rect.width / rect.height : 0;
            const visible = !hidden(img).length && rect.width > 0 && rect.height > 0;
            const inArticle = root.contains(img);
            // 忽略正文区域外且不可见的微信页面壳层占位 <img>（如隐藏跳转弹窗、小说封面、PC二维码空壳）
            if (!inArticle && !visible) continue;
            if (visible && inArticle && rect.width > 1 && rect.height > 1) visibleContent.push(rect);
            const broken = !img.complete || !img.naturalWidth;
            image_checks.push({
                selector: selector(img), bbox: bounds(rect), complete: img.complete, broken, visible,
                in_article: inArticle,
                natural_width: img.naturalWidth, natural_height: img.naturalHeight,
                rendered_width: rect.width, rendered_height: rect.height,
                natural_ratio, rendered_ratio, object_fit: css(img).objectFit,
                distorted: visible && natural_ratio > 0 && css(img).objectFit !== "cover" &&
                    Math.abs(rendered_ratio - natural_ratio) / natural_ratio > 0.18,
                tiny: rect.width <= 2 || rect.height <= 2,
                transparent_background: (rgb(css(img).backgroundColor)?.[3] ?? 0) === 0,
                replay_asset: img.getAttribute("data-review-asset") || "",
                animated_settled_frame: img.getAttribute("data-review-settled-frame") || "",
            });
        }

        const whitespace_gaps = [];
        visibleContent.sort((a, b) => a.top - b.top);
        let lastBottom = visibleContent[0]?.bottom ?? 0;
        for (const rect of visibleContent) {
            const gap = rect.top - lastBottom;
            if (gap > innerHeight * 0.6 && whitespace_gaps.length < 30) {
                whitespace_gaps.push({start_y: lastBottom + scrollY, end_y: rect.top + scrollY, gap_px: gap, height: gap,
                    bbox: {x: 0, y: lastBottom + scrollY, width: html.clientWidth, height: gap}});
            }
            lastBottom = Math.max(lastBottom, rect.bottom);
        }

        const hidden_link_hotspots = [];
        for (const el of document.querySelectorAll("*")) {
            if (!el.matches("a,area,[data-href],[data-linktype],[data-miniprogram-appid],mpprofile") &&
                !el.localName.startsWith("mp-")) continue;
            const rect = el.getBoundingClientRect();
            const reasons = [...hidden(el)];
            if (rect.width <= 0 || rect.height <= 0) reasons.push("zero_area");
            const text = el.textContent.trim();
            if (text && !el.querySelector("img,svg,image")) {
                const fg = rgb(css(el).color);
                const bg = background(el);
                if (fg && (fg[3] === 0 || (bg.kind === "solid" &&
                    fg.slice(0, 3).every((channel, i) => Math.abs(channel - bg.color[i]) < 1)))) {
                    reasons.push("same_foreground_background");
                }
            }
            if (reasons.length) hidden_link_hotspots.push({selector: selector(el), text: text.slice(0, 180),
                bbox: bounds(rect), hidden_reasons: reasons, click_area_px2: rect.width * rect.height});
        }
        const dynamicStyles = [...document.querySelectorAll("style")].filter(el =>
            /darkmode|data_color_scheme_dark|__darkmode/i.test(el.id + " " + el.className + " " +
                el.getAttributeNames().join(" ") + " " + el.textContent)).length;

        // 动态/交互组件与异常数字折行探针：覆盖 CSS 动画、SVG SMIL（含点击展开）、内滚轮播、零高隐藏内容、富媒体组件及跨行拆断年份数字
        const css_animations = [];
        const seenAnimSel = new Set();
        if (typeof document.getAnimations === "function") {
            for (const anim of document.getAnimations()) {
                const target = anim.effect?.target;
                if (!target || !root.contains(target)) continue;
                const sel = selector(target);
                if (seenAnimSel.has(sel)) continue;
                seenAnimSel.add(sel);
                const timing = anim.effect?.getTiming?.() || {};
                css_animations.push({
                    selector: sel,
                    animation_name: anim.animationName || css(target).animationName || "web-animation",
                    duration_ms: typeof timing.duration === "number" ? timing.duration : null,
                    iterations: timing.iterations === Infinity ? "infinite" : timing.iterations ?? null,
                    play_state: anim.playState || "",
                    bbox: bounds(target.getBoundingClientRect()),
                    text: (target.textContent || "").trim().slice(0, 80),
                });
            }
        }
        for (const el of root.querySelectorAll("*")) {
            const aname = css(el).animationName;
            if (aname && aname !== "none") {
                const sel = selector(el);
                if (!seenAnimSel.has(sel) && css_animations.length < 30) {
                    seenAnimSel.add(sel);
                    css_animations.push({
                        selector: sel, animation_name: aname, duration_ms: parseFloat(css(el).animationDuration) * 1000 || null,
                        iterations: css(el).animationIterationCount, play_state: css(el).animationPlayState,
                        bbox: bounds(el.getBoundingClientRect()), text: (el.textContent || "").trim().slice(0, 80),
                    });
                }
            }
        }

        const svg_smil_animations = [];
        for (const smil of root.querySelectorAll("animate, animateTransform, animateMotion, set")) {
            if (svg_smil_animations.length >= 40) break;
            const begin = smil.getAttribute("begin") || "";
            const parentSvg = smil.closest("svg");
            svg_smil_animations.push({
                tag: smil.localName,
                attribute_name: smil.getAttribute("attributeName") || "",
                begin,
                dur: smil.getAttribute("dur") || "",
                repeat_count: smil.getAttribute("repeatCount") || "",
                interactive: /click|touch|mousedown|pointerdown/i.test(begin),
                selector: selector(smil),
                parent_svg_selector: parentSvg ? selector(parentSvg) : null,
                bbox: parentSvg ? bounds(parentSvg.getBoundingClientRect()) : null,
                text: parentSvg ? (parentSvg.textContent || "").trim().slice(0, 120) : "",
            });
        }

        const scroll_containers = [];
        const hidden_content_containers = [];
        for (const el of root.querySelectorAll("*")) {
            const st = css(el);
            const ox = /^(auto|scroll)$/.test(st.overflowX) && el.scrollWidth > el.clientWidth + 4 && el.clientWidth > 20;
            const oy = /^(auto|scroll)$/.test(st.overflowY) && el.scrollHeight > el.clientHeight + 4 && el.clientHeight > 20;
            if ((ox || oy) && scroll_containers.length < 20) {
                scroll_containers.push({
                    selector: selector(el),
                    axis: ox && oy ? "both" : ox ? "horizontal" : "vertical",
                    client_width: el.clientWidth, scroll_width: el.scrollWidth,
                    client_height: el.clientHeight, scroll_height: el.scrollHeight,
                    hidden_ratio: ox ? Number(((el.scrollWidth - el.clientWidth) / el.scrollWidth).toFixed(2))
                        : Number(((el.scrollHeight - el.clientHeight) / el.scrollHeight).toFixed(2)),
                    bbox: bounds(el.getBoundingClientRect()),
                    text: (el.textContent || "").trim().slice(0, 80),
                });
            }
            // 检测正文内含有效文本或图片却初始透明度为0或高度被折叠为0的容器（常见于点击展开/动画揭示模板）
            if (hidden_content_containers.length < 20 && !el.closest("script,style,noscript,template")) {
                const ownOpacityZero = Number(st.opacity) === 0;
                const collapsedHeight = /^(hidden|clip)$/.test(st.overflowY) &&
                    ((el.getBoundingClientRect().height <= 1 && el.scrollHeight > 12) || st.maxHeight === "0px");
                if (ownOpacityZero || collapsedHeight) {
                    const txt = (el.textContent || "").trim();
                    const imgs = el.querySelectorAll("img").length;
                    if ((txt.length >= 2 || imgs > 0) && !el.parentElement?.matches('[style*="opacity: 0"],[style*="opacity:0"]')) {
                        hidden_content_containers.push({
                            selector: selector(el),
                            reason: ownOpacityZero ? "opacity:0" : "collapsed_height",
                            text: txt.slice(0, 120),
                            image_count: imgs,
                            bbox: bounds(el.getBoundingClientRect()),
                        });
                    }
                }
            }
        }

        const embedded_widgets = [];
        for (const el of root.querySelectorAll(
            "video, audio, iframe, canvas, mpvoice, qqmusic, mp-miniprogram, mpprofile, " +
            "mp-common-vote, mp-common-mpaudio, mp-common-videosnap, mp-common-profile, mp-common-product"
        )) {
            if (embedded_widgets.length >= 30) break;
            const rect = el.getBoundingClientRect();
            embedded_widgets.push({
                tag: el.localName,
                selector: selector(el),
                visible: !hidden(el).length && rect.width > 0 && rect.height > 0,
                bbox: bounds(rect),
                text: (el.textContent || "").trim().slice(0, 80),
            });
        }

        // 检测年份/多位数字在中文行尾被硬折断（如 “2\n026” 或 “12\n:00”），常见于 word-break: break-all
        const mid_token_wraps = [];
        const seenWrap = new Set();
        const tokenRe = /(?:(?:19|20)\d{2}|\d{2,}[:：]\d{2}|\d{3,}(?:\.\d+)?)/g;
        const wrapWalker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        for (let node = wrapWalker.nextNode(); node && mid_token_wraps.length < 25; node = wrapWalker.nextNode()) {
            const el = node.parentElement;
            const raw = node.nodeValue || "";
            if (!el || !raw.trim() || el.closest("script,style,noscript,template,svg title,svg desc") || hidden(el).length) continue;
            tokenRe.lastIndex = 0;
            let m;
            while ((m = tokenRe.exec(raw)) !== null && mid_token_wraps.length < 25) {
                const rng = document.createRange();
                rng.setStart(node, m.index);
                rng.setEnd(node, m.index + m[0].length);
                const rlist = [...rng.getClientRects()].filter(r => r.width > 0.5 && r.height > 0.5);
                if (rlist.length >= 2 && (rlist[rlist.length - 1].top - rlist[0].top) > 4) {
                    const sel = selector(el);
                    const key = sel + "|" + m[0];
                    if (!seenWrap.has(key)) {
                        seenWrap.add(key);
                        mid_token_wraps.push({
                            selector: sel,
                            wrapped_text: m[0],
                            text: raw.trim().slice(0, 120),
                            word_break: css(el).wordBreak,
                            bbox: bounds(rlist[0]),
                        });
                    }
                }
            }
        }

        return {
            darkmode_state: {
                match_media_dark: matchMedia("(prefers-color-scheme: dark)").matches,
                has_window_darkmode: Boolean(window.Darkmode), dynamic_style_count: dynamicStyles,
                body_bg: css(document.body).backgroundColor, body_color: css(document.body).color,
                js_content_bg: css(root).backgroundColor, js_content_color: css(root).color,
                js_content_visibility: css(root).visibility, js_content_opacity: Number(css(root).opacity),
                article_content_width: root.getBoundingClientRect().width,
            },
            text_overlaps, text_box_occlusions, horizontal_overflows, clipped_elements, font_size_stats, contrast_issues,
            darkmode_white_bg_containers,
            contrast_complex_background_count: complexBackgroundCount, image_checks, whitespace_gaps,
            hidden_link_hotspots: limit(hidden_link_hotspots),
            mid_token_wraps,
            dynamic_components: {
                css_animations: limit(css_animations),
                svg_smil_animations: limit(svg_smil_animations),
                scroll_containers: limit(scroll_containers),
                hidden_content_containers: limit(hidden_content_containers),
                embedded_widgets: limit(embedded_widgets),
            },
        };
    };
})();
