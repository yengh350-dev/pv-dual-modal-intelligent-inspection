// Run with Playwright available on NODE_PATH; CHROME_PATH may select an installed browser.
// All data below are test fixtures, never runtime fallback data.
const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const os=require('node:os');
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const {chromium}=require('playwright');
let server,browser,fixtureDir,url;
const frontDir=path.resolve(__dirname,'..');
before(async()=>{
  fixtureDir=await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(),'paired-ui-tests-')));
  await fs.symlink(path.join(frontDir,'src'),path.join(fixtureDir,'src'),'dir');
  await fs.symlink(path.join(frontDir,'node_modules'),path.join(fixtureDir,'node_modules'),'dir');
  await fs.writeFile(path.join(fixtureDir,'index.html'),'<html lang="zh-CN" data-theme="light"><meta name="viewport" content="width=device-width, initial-scale=1"><div id="root"></div><script type="module" src="/main.tsx"></script></html>');
  await fs.writeFile(path.join(fixtureDir,'main.tsx'),`import React from 'react';import{createRoot}from'react-dom/client';import{QueryClient,QueryClientProvider}from'@tanstack/react-query';import{BrowserRouter}from'react-router-dom';import Page from '/src/pages/AnalysisTasksPage';import '/src/styles.css';import '/src/product-polish.css';import '/src/workspace-refinement.css';import '/src/workflow.css';import '/src/field-workspace.css';const queryClient=new QueryClient({defaultOptions:{queries:{retry:false}}});createRoot(document.getElementById('root')!).render(<React.StrictMode><QueryClientProvider client={queryClient}><BrowserRouter><Page/></BrowserRouter></QueryClientProvider></React.StrictMode>);`);
  const {createServer}=await import(pathToFileURL(require.resolve('vite')).href);
  server=await createServer({root:fixtureDir,publicDir:path.join(frontDir,'public'),configFile:false,envFile:false,cacheDir:path.join(fixtureDir,'.vite'),esbuild:{jsx:'automatic'},server:{host:'127.0.0.1',port:5273,fs:{allow:[fixtureDir,frontDir,await fs.realpath(path.join(frontDir,'node_modules'))]}},logLevel:'error'});
  await server.listen();url=server.resolvedUrls.local[0];
  browser=await chromium.launch({headless:true,...(process.env.CHROME_PATH?{executablePath:process.env.CHROME_PATH}:{})});
});
after(async()=>{await browser?.close();await server?.close();if(fixtureDir)await fs.rm(fixtureDir,{recursive:true,force:true});});
const polygon=[[.15,.2],[.7,.2],[.7,.7],[.15,.7]];
const support=[[.1,.1],[.9,.1],[.9,.85],[.1,.85]];
function prediction(modality){const width=modality==='RGB'?900:640,height=modality==='RGB'?540:512;return {modelId:'test-model-'+modality,modality,image:{width,height},detections:[{className:'test-candidate',confidence:.83,box:{x1:width*.15,y1:height*.2,x2:width*.7,y2:height*.7},boxNormalized:{x:.15,y:.2,width:.55,height:.5}}],count:1};}
function task(id='accepted',state='accepted'){
  return {id,missionId:'MSN-TEST',state:'succeeded',attempts:1,paired:true,createdAt:'2026-11-08T10:00:00Z',completedAt:'2026-11-08T10:00:01Z',error:null,observationId:null,config:{confidence:.4},result:{schemaVersion:'test',predictions:{RGB:prediction('RGB'),THERMAL:prediction('THERMAL')},failures:{},registration:state==='legacy'?undefined:{version:'test',method:'test-control-points',state,homography:state==='rejected'?null:[1,0,0,0,1,0,0,0,1],rmsePx:state==='accepted'?1.1:null,reasons:state==='accepted'?[]:['INSUFFICIENT_GEOMETRY_SUPPORT','REGISTRATION_POLICY_CHANGED','REGISTRATION_MODEL_CHANGED','FUTURE_CODE'],metrics:{},boundary:'测试配准边界，非现场证据。',supportPolygons:{rgb:support,thermal:support}},fusion:{state:state==='accepted'?'associated':'held',matches:state==='accepted'?[{rgbIndex:0,thermalIndex:0,spatialIoU:.8}]:[],reasons:state==='accepted'?[]:['REGISTRATION_UNVERIFIED'],warnings:['CAPTURE_CLOCK_UNVERIFIED'],temporalStatus:'unverified',regions:state==='accepted'?[{id:'pair-0-0',kind:'co_observed',rgbIndex:0,thermalIndex:0,rgbPolygon:polygon,thermalPolygon:polygon}]:[]},pairSummary:{conclusion:'测试：发现两路候选，请结合原图复核。',boundary:'测试边界：不提供温度。',modelScopeWarnings:['测试：RGB 近景训练，未验证航拍场景。']},timing:{queueWaitMs:20,processingMs:50},lineage:[],boundary:'测试结果，不代表真实推理。'}};
}
async function harness(selected=task(), imageDelay=0, missions=[{id:'MSN-TEST',name:'测试任务'}]) {
  const page=await browser.newPage({viewport:{width:1440,height:1000}});page.setDefaultTimeout(10000);const requests=[],submissions=[],errors=[];
  page.on('pageerror',error=>errors.push(error.message));
  await page.addInitScript(()=>{
    window.sessionStorage.setItem('sentinel_access_token','test-token');
    window.__urls={created:[],revoked:[]};
    const create=URL.createObjectURL.bind(URL),revoke=URL.revokeObjectURL.bind(URL);
    URL.createObjectURL=blob=>{const url=create(blob);window.__urls.created.push(url);return url;};
    URL.revokeObjectURL=url=>{window.__urls.revoked.push(url);revoke(url);};
  });
  // Generate deliberately synthetic, non-medical, non-radiometric PNG test inputs.
  const pngs=await page.evaluate(()=>Object.fromEntries(['RGB','THERMAL'].map(channel=>{
    const c=document.createElement('canvas');c.width=channel==='RGB'?900:640;c.height=channel==='RGB'?540:512;
    const ctx=c.getContext('2d');ctx.fillStyle=channel==='RGB'?'#30474d':'#614d37';ctx.fillRect(0,0,c.width,c.height);
    ctx.strokeStyle='#aab7b3';for(let x=50;x<c.width;x+=100){for(let y=50;y<c.height;y+=100)ctx.strokeRect(x,y,80,70);}
    ctx.fillStyle='white';ctx.font='20px sans-serif';ctx.fillText('SYNTHETIC UI TEST — '+channel,20,30);return[channel,c.toDataURL('image/png').split(',')[1]];
  })));
  await page.route('**/api/v1/**',async route=>{
    const request=route.request(),pathname=new URL(request.url()).pathname;requests.push({path:pathname,auth:request.headers().authorization});
    if(request.method()==='POST'&&pathname.endsWith('/analysis/tasks')){
      const form=await new Request('http://test',{method:'POST',headers:request.headers(),body:request.postDataBuffer()}).formData();submissions.push(form);
      return route.fulfill({json:{data:task('new-job')}});
    }
    if(pathname.includes('/frames/')||pathname.endsWith('/fusion-image')){
      if(imageDelay&&pathname.includes('/frames/'))await new Promise(resolve=>setTimeout(resolve,imageDelay));
      return route.fulfill({contentType:'image/png',body:Buffer.from(pngs[pathname.endsWith('/THERMAL')?'THERMAL':'RGB'],'base64')});
    }
    if(pathname.endsWith('/missions'))return route.fulfill({json:{data:missions}});
    if(pathname.endsWith('/analysis/tasks'))return route.fulfill({json:{data:[selected]}});
    if(pathname.includes('/analysis/tasks/'))return route.fulfill({json:{data:selected}});
    return route.fulfill({status:404,json:{detail:'Test route not found'}});
  });
  const open=async query=>{await page.goto(url+'?'+query,{waitUntil:'domcontentloaded'});await page.getByRole('heading',{name:'证据分析队列'}).waitFor();};
  const upload=async()=>{
    const inputs=page.locator('input[type=file]');
    await inputs.nth(0).setInputFiles({name:'RGB.png',mimeType:'image/png',buffer:Buffer.from(pngs.RGB,'base64')});
    await inputs.nth(1).setInputFiles({name:'THERMAL.png',mimeType:'image/png',buffer:Buffer.from(pngs.THERMAL,'base64')});
  };
  return {page,requests,submissions,errors,open,upload,pngs};
}
async function settleCapture(page){await page.evaluate(async()=>{document.activeElement?.blur();window.scrollTo(0,0);await document.fonts.ready;await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));});}
async function waitFor(testFn){for(let i=0;i<100;i++){if(await testFn())return;await new Promise(r=>setTimeout(r,30));}assert.fail('Expected condition not reached');}
test('default paired submission needs two explicit files and sends automatic options without JSON',async()=>{
  const h=await harness();try{
    await h.open('submit=1');const submit=h.page.getByRole('button',{name:'进入分析队列'});
    assert.equal(await submit.isDisabled(),true);await h.upload();assert.equal(await h.page.locator('textarea').count(),0);
    await submit.click();await waitFor(()=>h.submissions.length===1);
    assert.equal(h.submissions[0].get('modality'),'RGB');assert.deepEqual(JSON.parse(h.submissions[0].get('pair_options')),{mode:'auto'});
    assert.equal(h.submissions[0].has('paired_image'),true);assert.deepEqual(h.errors,[]);
  }finally{await h.page.close();}
});
test('manual editor supports keyboard points, fit/check requirements, undo/reset and clearing on file replacement',async()=>{
  const h=await harness();try{
    await h.open('submit=1');await h.upload();await h.page.getByLabel('配准方式').selectOption('control_points');
    const rgb=h.page.getByRole('button',{name:'可见光 RGB对应点画布'}),thermal=h.page.getByRole('button',{name:'热红外 Thermal对应点画布'});
    await waitFor(async()=>await rgb.isEnabled()&&await thermal.isEnabled());
    await rgb.focus();await rgb.press('ArrowRight');await rgb.press('Enter');await thermal.press('ArrowRight');await thermal.press('Enter');
    assert.equal(await h.page.locator('.paired-point-list li').count(),1);
    await h.page.getByRole('button',{name:'撤销',exact:true}).click();assert.equal(await h.page.locator('.paired-point-list li').count(),0);
    const add=async(i)=>{for(const canvas of [rgb,thermal]){const box=await canvas.boundingBox();await canvas.click({position:{x:box.width*(.15+(i%3)*.3),y:box.height*(.2+Math.floor(i/3)*.25)}});}};
    for(let i=0;i<6;i++)await add(i);
    const submit=h.page.getByRole('button',{name:'进入分析队列'});assert.equal(await submit.isDisabled(),true);
    await h.page.getByLabel('下一对点用途').selectOption('check');await add(6);await add(7);assert.equal(await submit.isEnabled(),true);
    if(process.env.PAIRED_SCREENSHOTS){
      await fs.mkdir(process.env.PAIRED_SCREENSHOTS,{recursive:true});
      await settleCapture(h.page);await h.page.screenshot({path:path.join(process.env.PAIRED_SCREENSHOTS,'manual-desktop.png'),fullPage:true,animations:'disabled'});
      await h.page.setViewportSize({width:390,height:844});
      assert(await h.page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await settleCapture(h.page);await h.page.screenshot({path:path.join(process.env.PAIRED_SCREENSHOTS,'manual-mobile.png'),fullPage:true,animations:'disabled'});
      await h.page.setViewportSize({width:1440,height:1000});
    }
    await submit.click();await waitFor(()=>h.submissions.length===1);
    const points=JSON.parse(h.submissions[0].get('pair_options')).points;
    assert.equal(points.filter(p=>p.role==='fit').length,6);assert.equal(points.filter(p=>p.role==='check').length,2);
    assert(points.every(p=>[...p.rgb,...p.thermal].every(v=>v>=0&&v<=1)));
    await h.page.getByRole('button',{name:'提交原图',exact:true}).click();
    await h.page.getByRole('button',{name:'重置',exact:true}).click();assert.equal(await h.page.locator('.paired-point-list li').count(),0);
    await add(0);await h.page.locator('input[type=file]').first().setInputFiles({name:'new.png',mimeType:'image/png',buffer:Buffer.from(h.pngs.RGB,'base64')});
    assert.equal(await h.page.locator('.paired-point-list li').count(),0);
    assert.deepEqual(h.errors,[]);
  }finally{await h.page.close();}
});
test('single upload and advanced legacy mapping omit automatic pair options',async()=>{
  const h=await harness();try{
    await h.open('submit=1');await h.upload();await h.page.getByLabel('配准方式').selectOption('advanced');
    const matrix={homography:[1,0,0,0,1,0,0,0,1],reference:'test',rmse_px:1.5};
    await h.page.getByRole('textbox',{name:/配准 JSON/}).fill(JSON.stringify(matrix));await h.page.getByRole('button',{name:'进入分析队列'}).click();await waitFor(()=>h.submissions.length===1);
    assert.equal(h.submissions[0].has('pair_options'),false);assert.deepEqual(JSON.parse(h.submissions[0].get('registration')),matrix);
    await h.open('submit=1');await h.page.getByLabel('分析方式').selectOption('single');
    await h.page.locator('input[type=file]').setInputFiles({name:'thermal.png',mimeType:'image/png',buffer:Buffer.from(h.pngs.THERMAL,'base64')});
    await h.page.getByRole('button',{name:'进入分析队列'}).click();await waitFor(()=>h.submissions.length===2);
    assert.equal(h.submissions[1].get('modality'),'THERMAL');assert.equal(h.submissions[1].has('paired_image'),false);assert.equal(h.submissions[1].has('pair_options'),false);
    assert.deepEqual(h.errors,[]);
  }finally{await h.page.close();}
});
test('accepted results load authenticated images, align overlays, link selections and release URLs',async()=>{
  const h=await harness();try{
    await h.open('task=accepted');await waitFor(()=>h.page.locator('.paired-fusion-layer').count().then(n=>n===1));
    await waitFor(()=>h.page.locator('.paired-frame > img').evaluateAll(images=>images.every(img=>img.complete&&img.naturalWidth>0)));
    assert(h.requests.filter(r=>r.path.includes('/frames/')||r.path.endsWith('/fusion-image')).every(r=>r.auth==='Bearer test-token'));
    assert.equal(await h.page.locator('.paired-support').count(),3);
    await h.page.getByText('模型适用范围提醒 · 当前结果不能作为组件健康结论').click();
    assert.equal(await h.page.getByText('测试：RGB 近景训练，未验证航拍场景。').isVisible(),true);
    const alignment=await h.page.locator('.paired-channel .paired-frame').evaluateAll(frames=>frames.map(frame=>{const image=frame.querySelector('img').getBoundingClientRect(),overlay=frame.querySelector('svg').getBoundingClientRect();return Math.abs(image.width-overlay.width)<1&&Math.abs(image.height-overlay.height)<1;}));assert(alignment.every(Boolean));
    await h.page.getByRole('list',{name:'可见光 RGB候选列表'}).getByRole('button').click();
    assert.equal(await h.page.getByRole('list',{name:'热红外 Thermal候选列表'}).getByRole('button').getAttribute('aria-pressed'),'true');
    const slider=h.page.getByRole('slider',{name:'热红外叠加不透明度'});await slider.fill('25');assert.equal(await h.page.locator('.paired-fusion-layer').evaluate(el=>getComputedStyle(el).opacity),'0.25');
    const screenshots=process.env.PAIRED_SCREENSHOTS;
    if(screenshots){await fs.mkdir(screenshots,{recursive:true});await h.page.screenshot({path:path.join(screenshots,'desktop.png'),fullPage:true});}
    await h.page.setViewportSize({width:390,height:844});
    assert(await h.page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    if(screenshots)await h.page.screenshot({path:path.join(screenshots,'mobile.png'),fullPage:true});
    await h.page.getByRole('button',{name:'收起分析详情'}).click();await waitFor(()=>h.page.evaluate(()=>window.__urls.created.every(url=>window.__urls.revoked.includes(url))));
    assert.deepEqual(h.errors,[]);
  }finally{await h.page.close();}
});
test('accepted geometry with conflicting capture times hides projections from archived results',async()=>{
  const record=task();
  record.result.fusion={...record.result.fusion,state:'held',matches:[],temporalStatus:'outside_tolerance',reasons:['CAPTURE_SKEW_EXCEEDED'],regions:[{id:'rgb-0',kind:'rgb_only',rgbIndex:0,thermalIndex:null,rgbPolygon:polygon,thermalPolygon:polygon}]};
  const h=await harness(record);
  try{
    await h.open('task=accepted');
    await h.page.getByText('两路证据的关联已暂停。',{exact:false}).waitFor();
    await waitFor(()=>h.page.locator('.paired-channel .paired-frame img').count().then(n=>n===2));
    assert.equal(await h.page.locator('.paired-fusion,.paired-overlay .is-projected').count(),0);
    assert(!h.requests.some(r=>r.path.endsWith('/fusion-image')));
  }finally{await h.page.close();}
});
test('stale archived pairs do not cross-select candidates after the time gate fails',async()=>{
  const record=task();record.result.fusion.temporalStatus='outside_tolerance';
  record.reviews=[{observationId:'obs',modality:'RGB',reviewSummary:{pending:0,dismissed:1,recapture:0,dispatched:0},
    candidateReviews:[{detectionIndex:0,decision:'dismissed'}],candidateOrders:[]}];
  const h=await harness(record);
  try{
    await h.open('task=accepted');
    const list=h.page.getByRole('list',{name:'可见光 RGB候选列表'});
    await list.getByRole('button',{name:/已排除/}).click();
    await h.page.getByText('已选：RGB #1 · Thermal 无关联候选',{exact:true}).waitFor();
    assert.equal(await h.page.locator('.paired-fusion,.paired-overlay .is-projected').count(),0);
    assert.equal(await h.page.getByRole('list',{name:'热红外 Thermal候选列表'}).getByRole('button').first().getAttribute('aria-pressed'),'false');
    assert(!h.requests.some(r=>r.path.endsWith('/fusion-image')));
  }finally{await h.page.close();}
});
test('field handoff downloads the archive and displays a recoverable integrity error',async()=>{
  const h=await harness();
  try{
    await h.open('task=accepted');
    const path='**/api/v1/analysis/tasks/*/field-package';
    await h.page.route(path,route=>{
      assert.match(route.request().headers().authorization,/Bearer test-token/);
      return route.fulfill({contentType:'application/zip',body:Buffer.from([80,75,3,4])});
    });
    const waiting=h.page.waitForEvent('download');
    await h.page.getByRole('button',{name:'下载现场证据包'}).click();
    const download=await waiting;
    assert.equal(download.suggestedFilename(),'inspection-accepted.zip');
    await h.page.unroute(path);
    await h.page.route(path,route=>route.fulfill({status:409,json:{error:{message:'原图完整性校验失败'}}}));
    await h.page.getByRole('button',{name:'下载现场证据包'}).click();
    await h.page.getByText('原图完整性校验失败',{exact:true}).waitFor();
    assert.equal(await h.page.getByRole('button',{name:'导出分析 JSON'}).isEnabled(),true);
    assert.deepEqual(h.errors,[]);
  }finally{await h.page.close();}
});
test('regional validation tells reviewers where to place independent checks',async()=>{
  const record=task('local-offset','needs_review');
  record.result.registration.reasons=['SPATIAL_HOLDOUT_REQUIRES_REVIEW'];
  record.result.registration.metrics.spatialHoldout={status:'needs_review',testedCount:75,totalCount:75,folds:[{sector:3,status:'unstable',testCount:16,medianThermalPx:7.9}]};
  const h=await harness(record);
  try{
    await h.open('task=local-offset');
    const instruction=h.page.getByText('优先核对 RGB 特征分布的右下区域。',{exact:false});
    await instruction.waitFor();
    assert.match(await instruction.innerText(),/16 对特征点，中位偏差为 7.9 个红外像素/);
    assert(!h.requests.some(r=>r.path.endsWith('/fusion-image')));
    assert(await h.page.getByRole('button',{name:'校正这组照片'}).isEnabled());
  }finally{await h.page.close();}
});
test('a held candidate explains its own spatial uncertainty on selection',async()=>{
  const record=task();
  record.result.fusion.matches=[];
  record.result.fusion.regions=[{id:'thermal-0',kind:'thermal_only',thermalIndex:0,rgbIndex:null,thermalPolygon:polygon,rgbPolygon:null,reviewReasons:['ASSOCIATION_SHIFT_SENSITIVE']}];
  const h=await harness(record);
  try{
    await h.open('task=accepted');
    await h.page.getByRole('list',{name:'热红外 Thermal候选列表'}).getByRole('button').click();
    assert.match(await h.page.getByRole('list',{name:'当前候选的复核提示'}).innerText(),/重叠可能跌破门槛/);
  }finally{await h.page.close();}
});
test('all registration states allow correction with original frames; held and legacy results keep independent panes',async()=>{
  for(const state of ['accepted','rejected','needs_review','legacy']){
    const h=await harness(task(state,state));try{
      await h.open('task='+state);await h.page.getByRole('button',{name:'校正这组照片'}).waitFor();
      assert.equal(await h.page.locator('.paired-fusion').count(),state==='accepted'?1:0);if(state!=='accepted')assert(!h.requests.some(r=>r.path.endsWith('/fusion-image')));
      if(state!=='legacy')assert.equal(await h.page.getByText('单应性映射仅适用于近似平面的共同支持区域；重复板纹理和视差可能造成错配。几何通过不保证实际对齐，须人工检查叠加结果。',{exact:true}).isVisible(),true);
      if(state!=='legacy'&&state!=='accepted'){
        const content=await h.page.locator('.paired-results').innerText();
        assert(content.includes('需核对配准或采集条件（FUTURE_CODE）'));
        assert(content.includes('配准验收规则已变更，请用原图重新提交以验证配准。'));
        assert(content.includes('配准模型与留档版本不一致，请用原图重新提交以验证配准。'));
      }
      await h.page.getByRole('button',{name:'校正这组照片'}).click();await h.page.getByLabel('配准方式').waitFor();
      assert.equal(await h.page.getByLabel('配准方式').inputValue(),'control_points');
      assert.equal(await h.page.locator('.paired-file-name').count(),2);
      await h.page.getByLabel('配准方式').selectOption('auto');await h.page.getByRole('button',{name:'进入分析队列'}).click();await waitFor(()=>h.submissions.length===1);
      assert(h.submissions[0].has('image')&&h.submissions[0].has('paired_image'));assert(!h.requests.some(r=>r.path.endsWith('/retry')));
      assert.deepEqual(h.errors,[]);
    }finally{await h.page.close();}
  }
});

test('per-channel review links include RGB when thermal is empty and preserve single-channel navigation',async()=>{
  const record=task();record.result.reviewObservations=[{id:'rgb-observation',modality:'RGB',count:2},{id:'thermal-observation',modality:'THERMAL',count:0}];
  const h=await harness(record);try{
    await h.open('task=accepted');await h.page.getByRole('link',{name:'复核 RGB 候选'}).waitFor();
    assert.equal(await h.page.getByRole('link',{name:'复核 RGB 候选'}).getAttribute('href'),'/command-center?mission=MSN-TEST&observation=rgb-observation');
    assert.equal(await h.page.getByRole('link',{name:'复核热红外候选'}).count(),0);
    assert.equal(await h.page.locator('.analysis-facts').getByText('1.100 px').count(),1);
    assert.equal(await h.page.getByText('配准残差（红外像素）',{exact:true}).count(),1);
  }finally{await h.page.close();}
  record.paired=false;record.observationId='single-observation';
  const single=await harness(record);try{
    await single.open('task=accepted');await single.page.getByRole('link',{name:'人工复核与工单'}).waitFor();
    assert.equal(await single.page.getByRole('link',{name:'人工复核与工单'}).getAttribute('href'),'/command-center?mission=MSN-TEST&observation=single-observation');
    assert.equal(await single.page.getByRole('link',{name:'复核 RGB 候选'}).count(),0);
  }finally{await single.page.close();}
});

test('fusion waits until both authenticated original image requests resolve',async()=>{
  const h=await harness(task(),500);try{
    await h.open('task=accepted');await waitFor(()=>h.requests.filter(r=>r.path.includes('/frames/')).length===2);
    assert.equal(h.requests.filter(r=>r.path.endsWith('/fusion-image')).length,0);
    await waitFor(()=>h.requests.some(r=>r.path.endsWith('/fusion-image')));
    assert.deepEqual(h.errors,[]);
  }finally{await h.page.close();}
});
test('zoomed and scrolled point canvases preserve full-image normalized coordinates',async()=>{
  const h=await harness();try{
    await h.open('submit=1');await h.upload();await h.page.getByLabel('配准方式').selectOption('control_points');
    const rgb=h.page.getByTestId('rgb-point-canvas'),thermal=h.page.getByTestId('thermal-point-canvas');
    await waitFor(async()=>await rgb.isEnabled()&&await thermal.isEnabled());
    const originalWidth=(await rgb.boundingBox()).width;
    await h.page.getByLabel('可见光 RGB放大比例').selectOption('200');
    await h.page.getByLabel('热红外 Thermal放大比例').selectOption('300');
    assert(Math.abs((await rgb.boundingBox()).width/originalWidth-2)<.01);
    const expected=[];
    for(const [index,canvas]of [rgb,thermal].entries()){
      const viewport=h.page.getByRole('region',{name:index===0?'可见光 RGB图像滚动视口':'热红外 Thermal图像滚动视口'});
      await viewport.scrollIntoViewIfNeeded();await viewport.evaluate(el=>{el.scrollLeft=100;el.scrollTop=80;});
      const view=await viewport.boundingBox(),rect=await canvas.boundingBox();
      const x=view.x+view.width*.3,y=view.y+view.height*.3;
      expected.push([(x-rect.x)/rect.width,(y-rect.y)/rect.height]);await h.page.mouse.click(x,y);
    }
    assert.equal(await h.page.locator('.paired-point-list li').count(),1);
    const markers=await h.page.locator('.paired-point-mark').evaluateAll(nodes=>nodes.map(el=>[parseFloat(el.style.left)/100,parseFloat(el.style.top)/100]));
    for(let i=0;i<2;i++)for(let axis=0;axis<2;axis++)assert(Math.abs(markers[i][axis]-expected[i][axis])<.002);
    assert.deepEqual(h.errors,[]);
  }finally{await h.page.close();}
});


test('paired submissions require an explicit destination when multiple missions are available',async()=>{
  const h=await harness(task(),0,[{id:'MSN-TEST',name:'测试任务'},{id:'MSN-OTHER',name:'第二现场'}]);
  try{
    await h.open('submit=1');
    await h.upload();
    const submit=h.page.getByRole('button',{name:'进入分析队列'});
    assert.equal(await submit.isDisabled(),true);
    await h.page.locator('.analysis-submit select').first().selectOption('MSN-OTHER');
    await submit.click();
    await waitFor(()=>h.submissions.length===1);
    assert.equal(h.submissions[0].get('mission_id'),'MSN-OTHER');
    assert.deepEqual(h.errors,[]);
  }finally{await h.page.close();}
});

test('pending review filter hides decided candidates without hiding the other modality',async()=>{
  const selected=task();
  selected.reviews=[{observationId:'rgb-obs',modality:'RGB',reviewSummary:{pending:0,dismissed:1,recapture:0,dispatched:0},
    candidateReviews:[{detectionIndex:0,decision:'dismissed'}],candidateOrders:[]}];
  const h=await harness(selected);
  try{
    await h.open('task='+selected.id);
    const filter=h.page.getByRole('checkbox',{name:'只看待复核候选'});
    const rgb=h.page.getByRole('list',{name:'可见光 RGB候选列表'}).getByRole('button');
    const thermal=h.page.getByRole('list',{name:'热红外 Thermal候选列表'}).getByRole('button');
    await filter.check();
    assert.equal(await rgb.count(),0);
    assert.equal(await thermal.count(),1);
    await filter.uncheck();
    assert.equal(await rgb.count(),1);
    assert.deepEqual(h.errors,[]);
  }finally{await h.page.close();}
});
