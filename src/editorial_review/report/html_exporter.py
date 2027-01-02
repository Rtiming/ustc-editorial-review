"""离线工作台；所有稿件数据只作为 JSON 文本进入页面。"""

import json
import os
from pathlib import Path
from urllib.parse import quote

from .json_exporter import clean_data, save
from .triage import PRIORITY_META, PRIORITY_ORDER, build_triage_summary

PAGE = r"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' file:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>团学审稿工作台</title><style>
:root{color-scheme:light;--bg:#f4f3ee;--card:#fff;--ink:#1b302b;--line:#bfcac2;--accent:#006749}
body.dark{color-scheme:dark;--bg:#17221f;--card:#23312d;--ink:#ecf5ed;--line:#50645a;--accent:#9be3bb}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 system-ui,sans-serif}
main{max-width:1170px;margin:auto;padding:2rem clamp(1rem,4vw,4rem)}header,nav,.cards,.pair,.filters,.controls,.hdr-btns{display:flex;gap:.7rem;flex-wrap:wrap;align-items:center}
header{justify-content:space-between;border-bottom:2px solid var(--accent)}h1{font:600 clamp(1.7rem,4vw,3rem)/1.2 Georgia,serif}h2{margin:2rem 0 .7rem}
button,select,input{border:1px solid var(--line);border-radius:.4rem;background:var(--card);color:var(--ink);padding:.6rem;font:inherit}
button,summary{cursor:pointer}.card,details,figure,.badge{background:var(--card);padding:.7rem 1rem;border:1px solid var(--line);border-radius:.5rem}
.badge{color:var(--accent);font-weight:bold}.pair{align-items:flex-start}.pair figure{flex:1 1 260px;margin:.5rem 0;min-width:0}figure img{max-width:100%;max-height:720px;object-fit:contain;display:block;margin:auto}
.kpi-row{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:.7rem;margin:.8rem 0}
.kpi{background:var(--card);border:1px solid var(--line);border-top:4px solid var(--accent);border-radius:.5rem;padding:.7rem .9rem}
.kpi b{font-size:1.5rem;display:block;line-height:1.15}
.kpi-P0{border-top-color:#b91c1c}.kpi-P1{border-top-color:#be123c}.kpi-P2{border-top-color:#c2410c}.kpi-P3{border-top-color:#1d4ed8}.kpi-Info{border-top-color:#0f766e}
table.triage-tbl{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:.5rem;margin:.7rem 0;font-size:.92rem}
table.triage-tbl th,table.triage-tbl td{border:1px solid var(--line);padding:.45rem .6rem;text-align:left}
table.triage-tbl td.num,table.triage-tbl th.num{text-align:center}
.pill{display:inline-block;padding:.1rem .45rem;border-radius:.3rem;font-size:.82rem;font-weight:700;margin-right:.35rem;border:1px solid var(--line)}
.pill-P0{background:#fef2f2;color:#b91c1c;border-color:#fca5a5}
.pill-P1{background:#fff1f2;color:#be123c;border-color:#fecdd3}
.pill-P2{background:#fff7ed;color:#c2410c;border-color:#fed7aa}
.pill-P3{background:#eff6ff;color:#1d4ed8;border-color:#bfdbfe}
.pill-Info{background:#f0fdfa;color:#0f766e;border-color:#99f6e4}
.anim-card{background:var(--card);border:1px solid var(--line);border-radius:.5rem;padding:.9rem 1rem;margin:.7rem 0}
.anim-grid{display:flex;gap:1rem;flex-wrap:wrap;align-items:flex-start;margin-top:.6rem}
.anim-grid figure{flex:1 1 280px;margin:0}
.ev-fig{margin:.7rem 0;padding:.6rem;background:var(--bg)}
.ev-thumb{max-width:440px;width:100%;max-height:460px;object-fit:contain;border:1px solid var(--line);border-radius:.35rem;cursor:zoom-in}
.chk{display:inline-flex;align-items:center;gap:.35rem;padding:.45rem .7rem;border:1px solid var(--line);border-radius:.4rem;background:var(--card);font-size:.92rem;cursor:pointer}
.kb-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:.8rem}
.kb-list{margin:.4rem 0 0;padding-left:1.2rem}
.kb-list li{margin:.3rem 0}
dialog#lightbox{border:1px solid var(--line);border-radius:.6rem;padding:.8rem;background:var(--card);color:var(--ink);max-width:94vw;max-height:94vh}
dialog#lightbox::backdrop{background:rgba(0,0,0,.72)}
dialog#lightbox img{max-width:88vw;max-height:80vh;display:block;margin:.5rem auto 0;object-fit:contain}
.lb-bar{display:flex;justify-content:space-between;align-items:center;gap:1rem}
details{margin:.6rem 0}pre{white-space:pre-wrap;overflow-wrap:anywhere}mark{background:#ffe6a1;color:#322810}summary{font-weight:600}small{display:block;color:var(--accent)}
@media print{.hdr-btns,.filters,.controls{display:none!important}body{background:#fff;color:#000}}
</style><main><header><h1 id="title"></h1><div class="hdr-btns"><button id="print-pdf">打印 / 另存 PDF</button><button id="theme">切换深浅色</button></div></header><p id="origin"></p><nav id="verdict"></nav><p id="reasons"></p>
<h2>轻重缓急与种类总览</h2><div class="kpi-row" id="priority-kpis"></div><div id="triage-matrix"></div><div class="cards" id="stats"></div><p id="coverage"></p><div class="card" id="context-box" hidden></div>
<h2>视觉复现</h2><div class="controls"><select id="width" aria-label="视口宽度"></select><select id="slice" aria-label="页面切片"></select></div><div class="pair" id="pair"></div>
<h2>动图与动态组件核查</h2><div id="animations"></div>
<h2>专名知识库与待核专名</h2><div class="kb-grid" id="kb-panel"></div>
<h2>修改清单</h2><div class="filters"><select id="prio" aria-label="轻重缓急"></select><select id="dim" aria-label="审校种类"></select><select id="role" aria-label="处置角色"></select><select id="exe" aria-label="执行器"></select><input id="query" aria-label="搜索问题" placeholder="搜索原文、建议、规则"><label class="chk"><input type="checkbox" id="only-ev"> 仅看带圈注截图</label><button id="expand-major">展开 P0/P1 必改项</button><button id="copy">复制当前改稿清单</button></div><small id="count" aria-live="polite"></small><div id="issues"></div>
<h2>未核验项与签发记录</h2><div id="gates"></div></main>
<dialog id="lightbox"><div class="lb-bar"><b id="lb-cap"></b><button id="lb-close" type="button">关闭</button></div><img id="lb-img" alt=""></dialog>
<script id="payload" type="application/json">__DATA__</script><script>
'use strict';
const d=JSON.parse(document.querySelector('#payload').textContent),s=d.summary,tr=d.triage_summary||{};
const $=id=>document.getElementById(id);
function add(parent,tag,text,cls){const el=document.createElement(tag);el.textContent=text;if(cls)el.className=cls;parent.append(el);return el}
function option(sel,value,label){const op=add(sel,'option',label);op.value=value}
$('title').textContent=d.document_title||'未命名文稿';
$('origin').textContent=[d.target_platform,d.organization,d.snapshot_sha256].filter(Boolean).join(' · ');
for(const [label,v] of [['内容',s.content_verdict],['发布',s.release_verdict]])add($('verdict'),'span',label+' '+v,'badge');
$('reasons').textContent=s.reasons.join(' · ');
const pMeta=tr.priority_meta||{};
for(const code of (tr.priority_order||['P0','P1','P2','P3','Info'])){
  const box=add($('priority-kpis'),'div','','kpi kpi-'+code);
  const m=pMeta[code]||{};
  add(box,'small',m.short_label||code);
  add(box,'b',String((tr.priority_counts||{})[code]||0));
  if(m.urgency)add(box,'span',m.urgency);
}
if((tr.matrix||[]).length){
  const tbl=document.createElement('table');tbl.className='triage-tbl';
  const thead=tbl.createTHead(),hr=thead.insertRow();
  for(const [idx,h] of ['审校种类（域）','P0 阻断','P1 必改','P2 复核','P3 优化','Info','合计','依据'].entries()){
    const th=document.createElement('th');th.textContent=h;if(idx>=1&&idx<=6)th.className='num';hr.append(th);
  }
  const tb=tbl.createTBody();
  for(const row of tr.matrix){
    const r=tb.insertRow();
    const cells=[row.label,row.counts.P0,row.counts.P1,row.counts.P2,row.counts.P3,row.counts.Info,row.total,row.standard_ref];
    cells.forEach((v,idx)=>{const td=r.insertCell();td.textContent=String(v);if(idx>=1&&idx<=6)td.className='num'});
  }
  $('triage-matrix').append(tbl);
}
if(d.stats&&d.stats.annotated_evidence_count)add($('stats'),'span','圈注证据图 '+d.stats.annotated_evidence_count,'card');
for(const ob of (tr.owner_breakdown||[]))add($('stats'),'span',ob.role+' · 待办 '+ob.actionable+' / 共 '+ob.total,'card');
$('coverage').textContent=Object.entries(d.coverage).map(([k,v])=>k+' '+v).join(' · ');
const ctxInfo=d.content_context||{};
if(ctxInfo.authorship_mode){
  const cb=$('context-box');cb.hidden=false;
  const zc=ctxInfo.zone_counts||{};
  add(cb,'b','内容语境：'+(ctxInfo.authorship_label||ctxInfo.authorship_mode)+(ctxInfo.entry_count?'（识别 '+ctxInfo.entry_count+' 组来稿/候选条目）':''));
  add(cb,'small','编者正文 '+(zc.editorial_frame||0)+' 块 · 来稿/投稿区块 '+(zc.contributed_entry||0)+' 块 · 账号固定页尾 '+(zc.account_template_footer||0)+' 块');
  if(ctxInfo.editorial_guidance)add(cb,'p',ctxInfo.editorial_guidance);
}
$('theme').onclick=()=>document.body.classList.toggle('dark');
$('print-pdf').onclick=()=>window.print();
const lb=$('lightbox'),lbImg=$('lb-img'),lbCap=$('lb-cap');
$('lb-close').onclick=()=>lb.close();
lb.onclick=e=>{if(e.target===lb)lb.close()};
function openLightbox(src,caption){lbImg.src=src;lbImg.alt=caption;lbCap.textContent=caption;if(typeof lb.showModal==='function')lb.showModal();else lb.setAttribute('open','')}
const widths=[...new Set(d.render_matrix.map(c=>c.width))].sort((a,b)=>a-b);
for(const w of widths)option($('width'),w,w+'px');
function refreshSlices(){
  const sel=$('slice'),prev=sel.value;
  sel.replaceChildren();
  const c=d.render_matrix.find(x=>x.width==$('width').value&&x.gallery_paths&&x.gallery_paths.length);
  const n=c?c.gallery_paths.length:0;
  for(let i=0;i<n;i++)option(sel,i,i===0?'首屏顶部（top）':'切片 '+i);
  if(prev!==''&&Number(prev)<n)sel.value=prev;
}
function gallery(){
  const el=$('pair');el.replaceChildren();
  if(!widths.length){add(el,'p','本次无渲染截图');return}
  const idx=Number($('slice').value||0);
  for(const mode of ['light','dark']){
    const c=d.render_matrix.find(c=>c.width==$('width').value&&c.color_scheme===mode),f=add(el,'figure','');
    add(f,'b',mode==='dark'?'深色':'浅色');
    if(!c){add(f,'p','无实测');continue}
    const probes=c.probes||{};
    add(f,'figcaption',[c.status,'内容宽 '+(c.article_content_width??'—'),'Darkmode '+c.darkmode_engine_detected,'加载图片 '+c.loaded_images,'断图 '+c.broken_images,'对比度异常 '+(probes.low_contrast||probes.contrast_failures||probes.contrast_issues||[]).length].join(' · '));
    const src=(c.gallery_paths&&c.gallery_paths[idx])||c.gallery_path;
    if(src){const im=document.createElement('img');im.alt=c.label+' '+mode+' slice '+idx;im.src=src;im.style.cursor='zoom-in';im.onclick=()=>openLightbox(src,im.alt);f.append(im)}else add(f,'p','无截图');
  }
}
$('width').onchange=()=>{refreshSlices();gallery()};
$('slice').onchange=gallery;
refreshSlices();gallery();
function renderAnimations(){
  const root=$('animations');root.replaceChildren();
  const anims=d.animation_inspections||[],dyns=d.dynamic_component_findings||[];
  if(!anims.length&&!dyns.length){add(root,'p','未检出多帧动图或交互式展开/轮播组件。');return}
  for(const a of anims){
    const box=add(root,'div','','anim-card');
    const dur=((a.total_duration_ms||0)/1000).toFixed(2)+'s',kb=((a.byte_size||0)/1024).toFixed(1)+'KB';
    add(box,'b','动图 '+a.asset_id+' · '+(a.format||'GIF')+' '+a.width+'x'+a.height+' · '+a.n_frames+' 帧 ('+dur+', '+kb+')');
    const tags=['出现 '+a.occurrence_count+' 次','峰值终态帧 #f'+a.peak_frame_index];
    if(a.blank_or_sparse_first_frame)tags.push('首帧空白/渐入（整页静态截图已替换终态帧）');
    if(a.has_transparency)tags.push('含透明通道');
    add(box,'small',tags.join(' · '));
    const grid=add(box,'div','','anim-grid');
    if(a.web_animated_path){
      const f1=add(grid,'figure','');add(f1,'figcaption','原动图实时播放（悬停/观察完整动效）');
      const im1=document.createElement('img');im1.alt='原动图 '+a.asset_id;im1.src=a.web_animated_path;f1.append(im1);
    }
    if(a.web_sheet_path){
      const f2=add(grid,'figure','');add(f2,'figcaption','浅色 #FFF / 深色 #191919 关键帧对照');
      const im2=document.createElement('img');im2.alt='关键帧 '+a.asset_id;im2.src=a.web_sheet_path;im2.style.cursor='zoom-in';im2.onclick=()=>openLightbox(a.web_sheet_path,im2.alt);f2.append(im2);
    }
  }
  for(const item of dyns){
    const box=add(root,'div','','anim-card');
    add(box,'b',(item.kind==='interactive_svg_state_capture'?'交互式 SVG 点击前后态':'内滚轮播容器首尾态')+' · '+(item.selector||''));
    const grid=add(box,'div','','anim-grid');
    for(const [k,lbl] of [['web_before_path','初始态'],['web_after_path','触发/滚动后态']]){
      if(item[k]){const f=add(grid,'figure','');add(f,'figcaption',lbl);const im=document.createElement('img');im.alt=lbl;im.src=item[k];f.append(im)}
    }
  }
}
renderAnimations();
function renderKb(){
  const root=$('kb-panel');root.replaceChildren();
  const hits=d.kb_matches||[],queue=d.entity_verification_queue||[];
  const c1=add(root,'div','','card');
  add(c1,'b','已命中本地专名知识库（'+hits.length+' 项）');
  if(!hits.length){add(c1,'p','本次未命中知识库词条。')}else{
    const ul=add(c1,'ul','','kb-list');
    for(const h of hits){add(ul,'li',h.canonical+' ['+h.status+']（命中：'+(h.matched_terms||[]).join('、')+'）'+(h.nuance_note?' — '+h.nuance_note.slice(0,80):''))}
  }
  const c2=add(root,'div','','card');
  add(c2,'b','待AI代理/人工核验的新专名队列（'+queue.length+' 项）');
  if(!queue.length){add(c2,'p','无新增待核专名。')}else{
    const ul=add(c2,'ul','','kb-list');
    for(const q of queue.slice(0,18)){add(ul,'li',q.term+' ['+q.entity_type+' · 出现 '+q.occurrences+' 次] — '+q.verify_focus)}
  }
}
renderKb();
let shown=[];
option($('prio'),'','全部轻重缓急');
for(const code of (tr.priority_order||['P0','P1','P2','P3','Info']))option($('prio'),code,(pMeta[code]?.short_label||code));
option($('dim'),'','全部审校种类');
for(const row of (tr.matrix||[]))option($('dim'),row.domain,row.label+' ('+row.total+')');
option($('role'),'','全部处置角色');
for(const ob of (tr.owner_breakdown||[]))option($('role'),ob.role,ob.role+' ('+ob.total+')');
option($('exe'),'','全部执行器');
for(const val of new Set(d.issues.map(i=>i.executor)))option($('exe'),val,val);
for(const id of ['prio','dim','role','exe'])$(id).onchange=list;
function pos(l){
  const vp=l.viewport?(l.viewport.split('x')[0]+'px'):'';
  const cs=l.color_scheme==='dark'?'深色':(l.color_scheme==='light'?'浅色':'');
  return [l.paragraph_index!=null?'第'+(l.paragraph_index+1)+'段':'',l.block_id,l.field_name,l.asset_id,vp,cs].filter(Boolean).join(' · ')||l.area||'正文';
}
function list(){const q=$('query').value.trim().toLowerCase(),onlyEv=$('only-ev').checked;
shown=d.issues.filter(i=>{const t=i.triage||{};return (!$('prio').value||$('prio').value===t.priority)&&(!$('dim').value||$('dim').value===i.dimension)&&(!$('role').value||$('role').value===t.owner_role)&&(!$('exe').value||$('exe').value===i.executor)&&(!onlyEv||Boolean(i.web_evidence_path))&&JSON.stringify(i).toLowerCase().includes(q)});
const root=$('issues');root.replaceChildren();$('count').textContent=shown.length+' 条';
for(const i of shown){const el=add(root,'details','');
const ev=i.evidence||{},t=i.triage||{};
const hasEv=Boolean(i.web_evidence_path);
const sum=add(el,'summary','');
add(sum,'span',t.priority_short||i.severity,'pill pill-'+(t.priority||'Info'));
sum.append(document.createTextNode(i.issue_id+' · '+i.title+(t.category_label?'（'+t.category_label+'）':'')+(hasEv?' [有圈注图]':'')));
const ctxMeta=[pos(i.location),t.domain_label||i.dimension,t.owner_role?'责任:'+t.owner_role:'',t.scope_label||'',ev.contributor_label?'来稿:'+ev.contributor_label:''].filter(Boolean).join(' · ');
add(el,'small',ctxMeta);
if(hasEv){
  const fig=add(el,'figure','','ev-fig');
  const capParts=['图文圈注证据（点击放大）',ev.annotated_color_scheme==='dark'?'深色模式':ev.annotated_color_scheme==='light'?'浅色模式':'',ev.annotated_viewport||''].filter(Boolean);
  add(fig,'figcaption',capParts.join(' · '));
  const im=document.createElement('img');im.className='ev-thumb';im.alt=i.issue_id+' '+i.title;im.src=i.web_evidence_path;
  im.onclick=()=>openLightbox(i.web_evidence_path,(t.priority_short||i.severity)+' · '+i.issue_id+' · '+i.title);
  fig.append(im);
}
if(i.location.quote)add(el,'mark',i.location.quote);
if(i.reason&&i.reason!==i.title)add(el,'p',i.reason);
if(i.suggestion)add(el,'p','建议：'+i.suggestion);
if(i.before||i.after)add(el,'pre',(i.before||'—')+' → '+(i.after||'待核'));
const shortRules=(ev.applicable_rules||[i.rule_ref]).map(r=>String(r||'').split('/').pop().split('@')[0]);
add(el,'small','依据：'+[...new Set(shortRules)].join(' · '));
if(Object.keys(ev).length||i.location.dom_selector){
  const tech=add(el,'details','');add(tech,'summary','技术定位与探针详情');
  add(tech,'pre',JSON.stringify({location:i.location,related_count:(i.related_locations||[]).length,evidence:ev},null,2));
}}}
$('query').oninput=list;$('only-ev').onchange=list;list();
$('expand-major').onclick=()=>{for(const det of $('issues').querySelectorAll('details')){const p=det.querySelector('.pill')?.textContent||'';det.open=p.startsWith('P0')||p.startsWith('P1')}};
$('copy').onclick=async()=>{const t=shown.map(i=>[(i.triage?.priority_short||i.severity),i.issue_id,i.triage?.owner_role,i.title,pos(i.location),i.location.quote,i.suggestion,i.after].filter(Boolean).join(' · ')).join('\n');
try{await navigator.clipboard.writeText(t);$('count').textContent='已复制 '+shown.length+' 条'}catch{const a=add($('issues'),'textarea',t);a.select();if(document.execCommand('copy'))a.remove()}};
for(const u of d.unverified)add($('gates'),'p',[u.item_id,u.required?'[必核]':'[参考]',u.reason,u.next_action].join(' · '));
const gateGroups=[];
for(const g of d.human_gates){
  const last=gateGroups[gateGroups.length-1];
  if(last&&last.rule_id===g.rule_id&&last.title===g.title&&last.status===g.status){last.ids.push(g.gate_id);last.roles.push(g.role);}
  else gateGroups.push({rule_id:g.rule_id,title:g.title,status:g.status,ids:[g.gate_id],roles:[g.role]});
}
for(const g of gateGroups){
  const idLbl=g.ids.length>1?(g.ids[0]+'~'+g.ids[g.ids.length-1]):g.ids[0];
  add($('gates'),'p',[idLbl,g.roles.join(' / '),g.title,g.status].join(' · '));
}
</script></html>"""


def _safe_rel_image(root: Path, html_dir: Path, ref: str | None) -> str | None:
    if not ref:
        return None
    source = (root / ref).resolve()
    if (
        source.is_relative_to(root)
        and source.suffix.lower() in {".png", ".gif", ".webp", ".jpg", ".jpeg"}
        and source.is_file()
    ):
        return quote(os.path.relpath(source, html_dir))
    return None


def write_html_report(report, path, *, base_dir=None):
    root = Path(base_dir or Path(path).parent).resolve()
    html_dir = Path(path).parent.resolve()
    data = clean_data(report.to_dict())
    triage = build_triage_summary(data)
    data["issues"] = triage["enriched_issues"]
    data["triage_summary"] = {
        "priority_order": list(PRIORITY_ORDER),
        "priority_meta": PRIORITY_META,
        "priority_counts": triage["priority_counts"],
        "domain_counts": triage["domain_counts"],
        "scope_counts": triage["scope_counts"],
        "matrix": triage["matrix"],
        "owner_breakdown": triage["owner_breakdown"],
    }
    for cell in data["render_matrix"]:
        paths = []
        for ref in [cell["full_page_screenshot"], *cell["screenshot_paths"]]:
            rel = _safe_rel_image(root, html_dir, ref)
            if rel and rel not in paths:
                paths.append(rel)
        if paths:
            cell["gallery_paths"] = paths
            cell["gallery_path"] = paths[0]
    for anim in data.get("animation_inspections", []):
        anim["web_sheet_path"] = _safe_rel_image(root, html_dir, anim.get("keyframe_sheet_path"))
        anim["web_animated_path"] = _safe_rel_image(root, html_dir, anim.get("animated_asset_path"))
    for item in data.get("dynamic_component_findings", []):
        item["web_before_path"] = _safe_rel_image(root, html_dir, item.get("before_screenshot"))
        item["web_after_path"] = _safe_rel_image(root, html_dir, item.get("after_screenshot"))
    for issue in data.get("issues", []):
        ev = issue.get("evidence") or {}
        ref = ev.get("annotated_evidence_path") or (issue.get("location") or {}).get("screenshot_ref")
        issue["web_evidence_path"] = _safe_rel_image(root, html_dir, ref)
    payload = (
        json.dumps(data, ensure_ascii=False, allow_nan=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )
    save(path, PAGE.replace("__DATA__", payload))
