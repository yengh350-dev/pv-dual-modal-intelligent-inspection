const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const ts=require('typescript');
const axios=require('axios');
const source=file=>fs.readFileSync(path.join(__dirname,'../src/lib',file),'utf8');
function compile(code,dependencies,extra={}) {
  const module={exports:{}};
  vm.runInNewContext(ts.transpileModule(code,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022,esModuleInterop:true}}).outputText,{
    module,exports:module.exports,require:name=>dependencies[name]??require(name),Blob,FormData,File,AbortController,...extra,
  });
  return module.exports;
}
function harness(){
  const revoked=[],requests=[];
  const apiModule=compile(source('api.ts').replace('import.meta.env.VITE_API_BASE_URL','undefined'),{'./requestId':{createRequestId:()=> 'trace-test'}},{
    window:{sessionStorage:{getItem:key=>key==='sentinel_access_token'?'test-token':null}},
  });
  apiModule.api.defaults.adapter=config=>{requests.push(config);return Promise.resolve({status:200,headers:{},config,data:config.responseType==='blob'?new Blob(['png'],{type:'image/png'}):{data:{id:'new-job'}}});};
  const tasks=compile(source('analysisTasks.ts'),{'./api':apiModule},{URL:{revokeObjectURL:url=>revoked.push(url)}});
  return {tasks,requests,revoked,api:apiModule.api};
}
const input=()=>({image:new File(['rgb'],'rgb.png',{type:'image/png'}),pairedImage:new File(['thermal'],'thermal.png',{type:'image/png'}),missionId:'mission',modality:'RGB',confidence:.4,key:'submission'});
test('paired automatic upload serializes pair_options and preserves modality and files',async()=>{
  const {tasks,requests}=harness();
  await tasks.submitAnalysis({...input(),pairOptions:{mode:'auto'}});
  assert.equal(requests[0].data.get('pair_options'),'{"mode":"auto"}');
  assert.equal(requests[0].data.get('modality'),'RGB');
  assert.equal(await requests[0].data.get('image').text(),'rgb');
  assert.equal(await requests[0].data.get('paired_image').text(),'thermal');
});
test('recapture preserves its specific source and normal submissions remain independent',async()=>{
  const {tasks,requests}=harness(), followup={observationId:'obs-field',detectionIndex:2,revision:3};
  await tasks.submitAnalysis({...input(),followup});
  await tasks.submitAnalysis(input());
  assert.deepEqual(JSON.parse(requests[0].data.get('follow_up')),followup);
  assert.equal(requests[1].data.has('follow_up'),false);
});
test('manual upload retains normalized coordinates and independent check roles',async()=>{
  const {tasks,requests}=harness();
  const points=Array.from({length:8},(_,i)=>({rgb:[i/10,.2],thermal:[i/12,.4],role:i<6?'fit':'check'}));
  await tasks.submitAnalysis({...input(),pairOptions:{mode:'control_points',points}});
  assert.deepEqual(JSON.parse(requests[0].data.get('pair_options')),{mode:'control_points',points});
});
test('legacy matrix and single channel omit pair_options',async()=>{
  const {tasks,requests}=harness();const registration={homography:[1,0,0,0,1,0,0,0,1],rmse_px:1.5,reference:'record'};
  await tasks.submitAnalysis({...input(),registration});
  await tasks.submitAnalysis({...input(),pairedImage:undefined,modality:'THERMAL'});
  assert.equal(requests[0].data.has('pair_options'),false);
  assert.deepEqual(JSON.parse(requests[0].data.get('registration')),registration);
  assert.equal(requests[1].data.has('paired_image'),false);
  assert.equal(requests[1].data.has('pair_options'),false);
});
test('protected image helpers use shared session auth, blob response, abort signal and encoded IDs',async()=>{
  const {tasks,requests}=harness();const signal=new AbortController().signal;
  const blob=await tasks.getAnalysisFrame('job/a','RGB',signal);
  await tasks.getAnalysisFrame('job/a','THERMAL',signal);
  await tasks.getAnalysisFusionImage('job/a',signal);
  assert.equal(blob.type,'image/png');
  assert.deepEqual(requests.map(request=>request.url),['/analysis/tasks/job%2Fa/frames/RGB','/analysis/tasks/job%2Fa/frames/THERMAL','/analysis/tasks/job%2Fa/fusion-image']);
  for(const request of requests){assert.equal(request.headers.Authorization,'Bearer test-token');assert.equal(request.responseType,'blob');assert.equal(request.signal,signal);}
});
test('blob HTTP errors preserve readable server detail',async()=>{
  const {tasks,api}=harness();api.defaults.adapter=config=>Promise.reject(new axios.AxiosError('request failed',undefined,config,undefined,{status:409,data:new Blob([JSON.stringify({detail:'Registration is not accepted'})],{type:'application/json'}),headers:{},config}));
  await assert.rejects(tasks.getAnalysisFusionImage('legacy'),error=>error.response.status===409&&error.response.data.detail==='Registration is not accepted');
});
test('URL cleanup only releases owned blob URLs',()=>{
  const {tasks,revoked}=harness();tasks.releaseURLs(['blob:rgb',undefined,null,'/assets/no.png','https://example.invalid/no.png','blob:thermal']);
  assert.deepEqual(revoked,['blob:rgb','blob:thermal']);
});
