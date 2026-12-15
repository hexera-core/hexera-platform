// Responsibility: Format and escape text for display.
// Owns: the escape every piece of backend text crosses before it is written into innerHTML.
// Boundaries: pure functions - no DOM, no network, no state.

/* Pure formatting and escaping. No DOM, no network, no state.
   `esc` is the boundary every piece of backend text crosses before it is written into
   innerHTML, so it is load-bearing for safety, not merely for looks. */
export function esc(s){return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}

/* NO CAD OR INTERNAL ID ON SCREEN (VER-mark24: "Confirmed: ID_1", "Case ID_1 Static stress FEA", "PART_1", 10 Dec).
   A name that is only an id (ID_1, PART_1, Body_2, Solid_3, Mid_7, Volume_4) is said as "Your part" when it is the
   only one (`alone`), else "Part 2"; a real name ("Bracket") stays as it is. `strip`: the id tokens taken out of a
   longer label instead ("ID_1 Static stress FEA" -> "Static stress FEA"). */
const ID_TOKEN = /\b(?:id|part|body|solid|mid|volume|shell)[_ ]?(\d+)\b/gi;
export function plainName(s, { alone = true, strip = false } = {}) {
  const t = String(s == null ? '' : s).trim();
  if (strip) return t.replace(ID_TOKEN, '').replace(/\s{2,}/g, ' ').trim();
  const m = t.match(/^(?:id|part|body|solid|mid|volume|shell)[_ ]?(\d+)$/i);
  if (!m) return t;
  return alone ? 'Your part' : `Part ${m[1]}`;
}
/* The file's part name only when it is a real name; '' for an id ("Confirmed: ID_1" -> "Confirmed") or a name a
   CAD exporter gives when nobody named the part ("Confirmed: UNIDENTIFIED_PRODUCT", a propeller, 15 Dec) - the same
   list as cad/fea_assembly._GENERIC_BODY. */
const GENERIC_NAME = /^(?:\d+|solid|body|part|compound|component|shape|assembly|product|unnamed|noname|default|unknown|none|unidentified[_\s]*product|open cascade.*|solidworks.*|feature|brep|mesh|item|object|document|untitled|new\s+part|new\s+body)\s*[#<(\[_\-\s]*\d*\s*[>)\]]?$/i;
export function realName(s) {
  const t = String(s == null ? '' : s).trim();
  return /^(?:id|part|body|solid|mid|volume|shell|face)[_ ]?\d+$/i.test(t) || GENERIC_NAME.test(t) ? '' : t;
}
function mdInline(t){return esc(t).replace(/\*\*(.+?)\*\*/g,'<strong>$1</strong>').replace(/`(.+?)`/g,'<code>$1</code>');}
export function mdBlock(raw){if(!raw)return'';const lines=String(raw).split('\n');let out='',inUl=false,inTbl=false;
  for(let i=0;i<lines.length;i++){let l=lines[i];
    if(/^\|.+\|/.test(l)){if(!inTbl){out+='<table>';inTbl=true;}if(/^\|[-| :]+\|$/.test(l))continue;
      const tag=(i===0||/^\|[-| :]+\|$/.test(lines[i-1]||''))?'th':'td';
      out+='<tr>'+l.replace(/^\||\|$/g,'').split('|').map(c=>`<${tag}>${mdInline(c.trim())}</${tag}>`).join('')+'</tr>';continue;}
    else if(inTbl){out+='</table>';inTbl=false;}
    if(!/^[-*] /.test(l)&&inUl){out+='</ul>';inUl=false;}
    if(/^[-*] /.test(l)){if(!inUl){out+='<ul style="padding-left:18px;margin:4px 0">';inUl=true;}out+='<li>'+mdInline(l.slice(2))+'</li>';continue;}
    const h=l.match(/^(#{1,3}) (.+)/);if(h){out+=`<strong>${esc(h[2])}</strong><br>`;continue;}
    if(l.trim()===''){out+='<br>';continue;}out+=mdInline(l)+'<br>';}
  if(inTbl)out+='</table>';if(inUl)out+='</ul>';
  return out.replace(/(<br>){3,}/g,'<br><br>').replace(/<br>$/,'');}
/* A REPLY AS FORMATTED TEXT (Areen, 15 Dec: "feel like ChatGPT / Claude, not one pasted blob"). A safe markdown
   subset, pure: paragraphs, bullet and numbered lists, bold, italic, `code`, small headings and tables. Every piece
   of text crosses esc() first and no HTML the reply carries is ever passed through. A reply whose bullets were run
   into one line by an older store ("36,016 nodes. - **Plate:** ... - **Holes:** ...") is shown as the list it was. */
function mdSpan(t) {
  return esc(t)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[\s(])\*(?!\s)([^*]+?)\*(?=[\s).,;:!?]|$)/g, "$1<em>$2</em>")
    .replace(/`([^`]+?)`/g, "<code>$1</code>");
}
const BULLET = /^\s*[-*•]\s+(.*)$/, NUMBERED = /^\s*(\d{1,3})[.)]\s+(.*)$/, ROW = /^\s*\|.*\|\s*$/,
  RULE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/, HEAD = /^\s*#{1,4}\s+(.+)$/;
/* "Lead. - **A:** x. - **B:** y." -> the lead and its bullets, when at least two bullets were run in */
function unflatten(line) {
  const parts = String(line).split(/(?<=[.:!?])\s+-\s+(?=\*\*|[A-Z0-9])/);
  if (parts.length < 3) return [line];
  return [parts[0], ...parts.slice(1).map((p) => "- " + p)];
}
function cells(row) { return row.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim()); }
export function mdChat(raw) {
  if (!raw) return "";
  const lines = String(raw).replace(/\r\n?/g, "\n").split("\n").flatMap(unflatten);
  const out = [];
  let para = [], list = null;
  const endPara = () => { if (para.length) out.push(`<p>${para.map(mdSpan).join("<br>")}</p>`); para = []; };
  const endList = () => {
    if (list) out.push(`<${list.tag} class="md-list">${list.items.map((i) => `<li>${mdSpan(i)}</li>`).join("")}</${list.tag}>`);
    list = null;
  };
  for (let i = 0; i < lines.length; i++) {
    const l = lines[i];
    if (!l.trim()) { endPara(); endList(); continue; }
    if (ROW.test(l) && i + 1 < lines.length && RULE.test(lines[i + 1])) {
      endPara(); endList();
      const head = cells(l);
      const body = [];
      i += 2;
      while (i < lines.length && ROW.test(lines[i])) body.push(cells(lines[i++]));
      i--;
      out.push(`<table class="md-table"><thead><tr>${head.map((c) => `<th>${mdSpan(c)}</th>`).join("")}</tr></thead>`
        + `<tbody>${body.map((r) => `<tr>${r.map((c) => `<td>${mdSpan(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`);
      continue;
    }
    const h = l.match(HEAD);
    if (h) { endPara(); endList(); out.push(`<p class="md-h"><strong>${mdSpan(h[1].replace(/\*\*/g, ""))}</strong></p>`); continue; }
    const b = l.match(BULLET), n = !b && l.match(NUMBERED);
    if (b || n) {
      const tag = b ? "ul" : "ol";
      endPara();
      if (list && list.tag !== tag) endList();
      if (!list) list = { tag, items: [] };
      list.items.push(b ? b[1] : n[2]);
      continue;
    }
    if (list && /^\s{2,}\S/.test(l)) { list.items[list.items.length - 1] += " " + l.trim(); continue; }
    endList();
    para.push(l.trim());
  }
  endPara(); endList();
  // one plain paragraph stays a plain line, as a short reply always was
  if (out.length === 1 && out[0].startsWith("<p>") && out[0].indexOf("<p>", 1) < 0) return out[0].slice(3, -4);
  return out.join("");
}

/** A figure rounded HALF UP on its written digits, as a person rounds the number they read: 1.065 to two places is
 *  1.07. JS's toFixed / toPrecision round the binary value (1.065 is 1.06499... there): the panel said 1.06 beside the
 *  chat's 1.07 for one measured median (live run 1, 15 Dec). The chat and the panel both round here. */
export function halfUp(v, places) {
  const n = Number(v);
  if (!Number.isFinite(n) || n === 0) return n;
  const a = Math.abs(n), s = String(a);
  if (/e/i.test(s)) return Number(n.toFixed(Math.max(0, Math.min(100, places))));
  return Math.sign(n) * Number(`${Math.round(Number(`${s}e${places}`))}e${-places}`);
}
/** The same, to `sig` significant figures (1.065 -> 1.07 at three). */
export function sigHalfUp(v, sig) {
  const n = Number(v);
  if (!Number.isFinite(n) || n === 0) return n;
  return halfUp(n, sig - 1 - Math.floor(Math.log10(Math.abs(n))));
}
export function fmtBytes(b){if(!b)return'-';if(b<1024)return b+' B';if(b<1048576)return(b/1024).toFixed(1)+' KB';return(b/1048576).toFixed(1)+' MB';}


/* A RUN'S TIME IN WORDS: "42 s", "17 min 58 s", "1 h 5 min" - never "17:58", which reads as a time of day (R-13);
   nothing at all under a second, where "0:00" read as a step that was skipped (S07-12) */
export function fmtDur(ms){const t=Math.max(0,Math.round(ms/1000));
  if(!t)return'';if(t<60)return t+' s';
  const h=Math.floor(t/3600),m=Math.floor(t%3600/60),sec=t%60;
  if(h)return h+' h'+(m?' '+m+' min':'');
  return m+' min'+(sec?' '+sec+' s':'');}
