"""Dense code-chunk manifest keeps exact loader semantics and string chunk IDs."""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from services import miniapp_lazy as lz


def _chunks():
    code = [
        lz.Chunk("test", False, ["looseFn"], "", hash="0000000000000000", lengths={"looseFn": 1}),
        lz.Chunk("test", True, ["strictFn", "otherFn"], "", hash="0000000000000001",
                 lengths={"strictFn": 2, "otherFn": 0}),
        lz.Chunk("test", False, ["lastFn"], "", hash="0000000000000002"),
    ]
    markup = [lz.Chunk("markup", False, ["s-test"], "", hash="0000000000000008")]
    return code, markup


def _manifest(loader, name):
    match = re.search(r"\bvar\s+" + name + r"\s*=\s*", loader)
    assert match, name
    return json.JSONDecoder().raw_decode(loader[match.end():])[0]


def test_code_manifest_is_dense_and_preserves_chunk_metadata():
    code, markup = _chunks()
    loader = lz._loader(code, markup, {"s-test": ["test-input"]}, ["widget"])
    assert _manifest(loader, "M") == [
        ["lazy/0000000000000000.js", 0, "looseFn/1"],
        ["lazy/0000000000000001.js", 1, "strictFn/2", "otherFn"],
        ["lazy/0000000000000002.js", 0, "lastFn"],
    ]
    # The independently named HTML chunks and identifier/token maps do not change.
    assert _manifest(loader, "H") == {"h0": ["lazy/0000000000000008.js", "s-test"]}
    assert _manifest(loader, "I") == {"s-test": ["test-input"]}
    assert _manifest(loader, "T") == ["widget"]
    assert _manifest(lz._loader([], markup, {}, []), "M") == []


_HARNESS = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const loader = process.argv[1];
const urls = ['lazy/0000000000000000.js','lazy/0000000000000001.js','lazy/0000000000000002.js'];
const code = {
  [urls[0]]: 'function looseFn(a){return this===globalThis && a===7}',
  [urls[1]]: '"use strict";function strictFn(a,b){return this===undefined && a+b===3}function otherFn(){return "other"}',
  [urls[2]]: 'function lastFn(){return "last"}',
};
const json = x => JSON.parse(JSON.stringify(x));
function session({missing='',failAsync='',store={},auto=false}={}) {
  const w={}, requests=[], redirects=[], jobs=[], sessionValues={};
  let failOnce=!!failAsync, loadEvent;
  class Element {}
  class Document {
    getElementById(){return null;}
    querySelector(){return null;}
    createElement(){return {remove(){}};}
  }
  const doc=new Document();
  doc.head=doc.documentElement=doc.body={appendChild(s){
    if(s.src){
      requests.push('async:'+s.src);
      if(failOnce&&s.src===failAsync){failOnce=false;s.onerror();return;}
      if(!code[s.src]){s.onerror();return;}
      vm.runInContext(code[s.src],w);s.onload();
    } else vm.runInContext(s.text,w);
  }};
  class XMLHttpRequest {
    open(method,url,async){assert.equal(method,'GET');assert.equal(async,false);this.url=url;}
    send(){requests.push('sync:'+this.url);this.status=this.url===missing?404:200;this.responseText=code[this.url]||'';}
  }
  const storage=obj=>({getItem:k=>obj[k]??null,setItem:(k,v)=>{obj[k]=String(v);}});
  Object.assign(w,{
    document:doc,Document,Element,XMLHttpRequest,localStorage:storage(store),sessionStorage:storage(sessionValues),
    location:{href:'https://fixture.invalid/miniapp?x=1',replace:url=>redirects.push(url)},
    setTimeout:fn=>jobs.push(fn),requestIdleCallback:fn=>jobs.push(fn),
    addEventListener:(name,fn)=>{if(name==='load')loadEvent=fn},__lzNoIdle:!auto,
  });
  w.window=w;
  vm.createContext(w);
  // An enumerable Array.prototype property is not an actual chunk.
  vm.runInContext('Array.prototype.strayChunk=["unexpected",0,"ghostFn"]',w);
  vm.runInContext(loader,w);
  const drain=()=>{let n=0;while(jobs.length){assert.ok(n++<30);jobs.shift()();}};
  return {w,requests,redirects,sessionValues,loadEvent,drain};
}

const store={};
let s=session({store}),w=s.w;
assert.deepEqual(json(w.__lazyState()),{total:4,loaded:1,markup_left:0,order:['0','1','2'],markup_order:[]});
assert.equal(typeof w.ghostFn,'undefined');
assert.equal(w.looseFn.name,'looseFn');assert.equal(w.looseFn.length,1);
assert.equal(w.strictFn.name,'strictFn');assert.equal(w.strictFn.length,2);
assert.equal(w.otherFn.name,'otherFn');assert.equal(w.otherFn.length,0);
assert.equal(Reflect.apply(w.strictFn,undefined,[1,2]),true);
assert.equal(w.otherFn(),'other');
assert.deepEqual(s.requests,['sync:'+urls[1]]);
assert.equal(w.__lazyState().loaded,2);
assert.equal(Reflect.apply(w.looseFn,undefined,[7]),true);
assert.equal(Reflect.apply(w.looseFn,undefined,[7]),true);
assert.deepEqual(s.requests,['sync:'+urls[1],'sync:'+urls[0]]);
w.__lazyLoadAll();w.__lazyLoadAll();
assert.deepEqual(s.requests,['sync:'+urls[1],'sync:'+urls[0],'sync:'+urls[2]]);
assert.deepEqual(json(w.__lazyState()),{total:4,loaded:4,markup_left:0,order:['0','1','2'],markup_order:[]});
assert.equal(w.lastFn(),'last');
assert.deepEqual(JSON.parse(store.__lz_hot).f,['looseFn','strictFn']);
s=session({store});
assert.deepEqual(json(s.w.__lazyState().order),['0','1','2']);

s=session({auto:true,failAsync:urls[0]});
s.loadEvent();s.drain();
assert.deepEqual(s.requests,['async:'+urls[0],'async:'+urls[1],'async:'+urls[2],'async:'+urls[0]]);
assert.equal(s.w.__lazyState().loaded,4);
assert.deepEqual(json(s.w.__lazyState().order),[]);
assert.deepEqual(s.redirects,[]);
assert.equal(s.w.lastFn(),'last');
assert.equal(s.requests.length,4);

s=session({missing:urls[2]});
assert.throws(()=>s.w.lastFn(),/lazy 404/);
assert.deepEqual(s.redirects,['https://fixture.invalid/miniapp?x=1&full=1']);
assert.equal(s.sessionValues.__lz_fail,'1');
assert.throws(()=>s.w.lastFn(),/lazy 404/);
assert.equal(s.redirects.length,1,'full fallback is latched and does not loop');
assert.equal(s.w.__lazyState().loaded,1);
assert.deepEqual(s.requests,['sync:'+urls[2],'sync:'+urls[2]]);
console.log('loader runtime identities, cache, idle retry, fallback and diagnostics OK');
"""


def test_manifest_runtime_preserves_dispatch_cache_order_and_fallback():
    if not shutil.which("node"):
        pytest.skip("нужен node")
    code, _ = _chunks()
    proc = subprocess.run(["node", "-e", _HARNESS, lz._loader(code, [], {}, [])],
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr[-4000:]
