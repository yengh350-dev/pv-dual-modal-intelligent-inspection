const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('../frontend/node_modules/typescript');
const source = fs.readFileSync(path.join(__dirname, '../frontend/src/lib/reportArchive.ts'), 'utf8');
const moduleObject = { exports: {} };
vm.runInNewContext(ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText,
  { exports: moduleObject.exports, module: moduleObject });
const { readReportArchive, collectReportQueues, queueMarkdown } = moduleObject.exports;
const record = {id:'r',title:'报告',scope:'场站',createdAt:'2026-10-08',markdown:'# 草稿'};
const counts = {review:3,orders:3,missions:3,dispatch:0,acceptance:0,overdue:0};
const item = id => ({id,title:'组件 | 热斑\n复核',location:'A-03',status:'待复核',owner:null,dueAt:null});
const page = (items,total=3,values=counts) => ({items,total,counts:values,checkedAt:'now',environment:'demo'});

test('corrupt or incompatible local archives are discarded', () => {
  assert.equal(readReportArchive('bad').length,0);
  assert.equal(readReportArchive('{"id":"x"}').length,0);
  assert.equal(readReportArchive(JSON.stringify([record,{...record,markdown:7}])).length,1);
});
test('local archive has bounded history and payload size', () => {
  assert.equal(readReportArchive(JSON.stringify(Array.from({length:25},()=>record))).length,20);
  assert.equal(readReportArchive(JSON.stringify([{...record,markdown:'x'.repeat(1_000_000)}])).length,0);
});
test('report reads every page in every queue, not only the visible table', async () => {
  const calls=[];
  const result = await collectReportQueues(async(queue,index)=>{calls.push([queue,index]);return page(index===1?[item(queue+'1'),item(queue+'2')]:[item(queue+'3')]);});
  assert.equal(result.queues.orders.length,3);
  assert.equal(calls.length,7);
});
test('empty queues generate truthful empty sections', async () => {
  const result = await collectReportQueues(async()=>page([],0,{...counts,review:0,orders:0,missions:0}));
  assert.equal(result.queues.review.length,0);
  assert.match(queueMarkdown([]),/暂无记录/);
});
test('changing totals prevent publication of a partial report', async () => {
  await assert.rejects(collectReportQueues(async(_,index)=>page([item('one')],index===1?3:4)),/发生变化/);
});
test('truncated pages are rejected', async () => {
  await assert.rejects(collectReportQueues(async()=>page([],3)),/未完整读取/);
});
test('duplicate paging records are rejected', async () => {
  await assert.rejects(collectReportQueues(async()=>page([item('same'),item('same'),item('same')])),/不一致/);
});
test('changed final workspace counts require regeneration', async () => {
  let calls=0;
  await assert.rejects(collectReportQueues(async()=>{calls++;return page([],0,calls===4?{...counts,orders:4}:counts);}),/状态已变化/);
});
test('markdown table values escape delimiters and line breaks', () => {
  assert.match(queueMarkdown([item('one')]),/组件 \\\| 热斑 复核/);
  assert.match(queueMarkdown([item('one')]),/未记录/);
});

function downloadHarness(failClick = false) {
  const events=[], timers=[];
  const anchor={click:()=>{events.push('click');if(failClick)throw new Error('click failed');},remove:()=>events.push('remove')};
  const output={exports:{}};
  const idModule={exports:{}};
  vm.runInNewContext(ts.transpileModule(fs.readFileSync(path.join(__dirname,'../frontend/src/lib/requestId.ts'),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText,{
    exports:idModule.exports,module:idModule,crypto:{randomUUID:()=> 'notice'},
  });
  const input=fs.readFileSync(path.join(__dirname,'../frontend/src/lib/actions.ts'),'utf8');
  vm.runInNewContext(ts.transpileModule(input,{compilerOptions:{module:ts.ModuleKind.CommonJS}}).outputText,{
    exports:output.exports,module:output,require:name=>{if(name==='./requestId')return idModule.exports;throw new Error('Unexpected module');},Blob:class {},crypto:{randomUUID:()=> 'notice'},CustomEvent:class {},
    URL:{createObjectURL:()=> 'blob:test',revokeObjectURL:()=>events.push('revoke')},
    document:{createElement:()=>anchor,body:{append:()=>events.push('append')}},
    window:{setTimeout:(fn,delay)=>timers.push({fn,delay}),dispatchEvent:()=>events.push('notice')},
  });
  return {download:output.exports.downloadText,events,timers,anchor};
}
test('download attaches an anchor and retains the blob until WebView can consume it', () => {
  const h=downloadHarness();h.download('report.md','# 草稿');
  assert.deepEqual(h.events,['append','click','remove','notice']);
  assert.equal(h.anchor.download,'report.md');assert.equal(h.anchor.hidden,true);
  assert.equal(h.timers[0].delay,60_000);h.timers[0].fn();assert.equal(h.events.at(-1),'revoke');
});
test('failed download still releases its anchor and blob without reporting success', () => {
  const h=downloadHarness(true);assert.throws(()=>h.download('report.md','draft'),/click failed/);
  assert.deepEqual(h.events,['append','click','remove']);h.timers[0].fn();assert.equal(h.events.at(-1),'revoke');
});
