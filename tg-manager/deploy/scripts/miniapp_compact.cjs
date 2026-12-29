// Build-time whitespace-only compaction. The TypeScript oracle checks every
// node, flag and token (including literal bytes). A parser disagreement leaves
// the earlier variant unchanged. No source execution or runtime dependency.
const ts = require(process.argv[2]);
const fs = require('node:fs');
if (ts.version !== '5.9.3') throw Error('Expected TypeScript 5.9.3');
const pairs = JSON.parse(fs.readFileSync(0, 'utf8'));
const parse = s => ts.createSourceFile('asset.js', s, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
function same(a, b, pa, pb) {
  if (a.kind !== b.kind || a.flags !== b.flags) return false;
  const l = a.getChildren(pa).filter(n => !ts.isJSDoc(n));
  const r = b.getChildren(pb).filter(n => !ts.isJSDoc(n));
  return l.length === r.length && (!l.length ? a.getText(pa) === b.getText(pb)
    : l.every((n, i) => same(n, r[i], pa, pb)));
}
function valid(a, b) {
  return !a.parseDiagnostics.length && !b.parseDiagnostics.length && same(a, b, a, b);
}
function leaves(p) {
  const out = [];
  function visit(n) {
    const c = n.getChildren(p).filter(n => !ts.isJSDoc(n));
    if (c.length) { c.forEach(visit); return; }
    const s = n.getStart(p), e = n.getEnd();
    if (e > s) out.push({s, e, k:n.kind, t:p.text.slice(s, e)});
  }
  visit(p); return out;
}
const word = c => c && /[\p{ID_Continue}$]/u.test(c);
const punct = /[+\-<>=!&|?*/%:^.]/;
function needsSep(a, b) {
  const x=a.t.slice(-1), y=b.t[0];
  return (word(x) && word(y)) || (/[0-9]/.test(x) && y === '.') ||
    (x === '.' && /[0-9]/.test(y)) || (punct.test(x) && punct.test(y)) ||
    (a.k === ts.SyntaxKind.RegularExpressionLiteral && word(y));
}
function transform(s, accept) {
  const tokens=leaves(parse(s)), chunks=[];
  let pos=0;
  for (let i=0; i<tokens.length; i++) {
    const b=tokens[i], a=tokens[i-1];
    if (b.s < pos) return s;
    const gap=s.slice(pos,b.s);
    chunks.push(a && gap && /^\s+$/.test(gap) && accept(a,b,gap) ? (needsSep(a,b) ? ' ' : '') : gap, b.t);
    pos=b.e;
  }
  return chunks.join('') + s.slice(pos);
}
if (process.argv[3] === 'verify') {
  const bad=pairs.filter(([,a,b])=>!valid(parse(a),parse(b))).map(([name])=>name);
  process.stdout.write(JSON.stringify(bad));
} else {
  const modes=[(a,b,g)=>!/[\r\n\u2028\u2029]/.test(g),
    (a,b)=>a.t === ';' || b.t === '}',
    (a,b)=>['{','(','[',',','=',':','=>','?','+','-','*','/','&&','||','??'].includes(a.t),
    (a,b)=>[')',']',',',';',':'].includes(b.t), ()=>true];
  const result=[];
  for (const [name,raw,source] of pairs) {
    const start=parse(raw);
    if (!valid(start,parse(source))) throw Error('Existing minifier changed syntax: '+name);
    let current=source;
    const variants=[source];
    for (const mode of modes) {
      const candidate=transform(current,mode);
      if (candidate!==current && valid(start,parse(candidate))) {current=candidate;variants.push(candidate);}
    }
    result.push([name,variants]);
  }
  process.stdout.write(JSON.stringify(result));
}
