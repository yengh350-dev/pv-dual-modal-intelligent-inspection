import { downloadText } from './actions';
import type { Scene, Plan, Visit } from './spatial';

export function downloadHandoff(missionId:string,scene:Scene,plan:Plan,latestSurvey:number,latestRoute:number,visits:Visit[]) {
  const {metrics}=plan;
  const items=new Map(scene.items.map(item=>[item.id,item]));
  const terrain=new Set(metrics.terrainMissing??[]);
  const conflicts=new Map(metrics.issues.map(issue=>[issue.segment,issue.message]));
  const reports=new Map(visits.map(v=>[v.panelId,v]));
  const lines=[
    '巡检任务现场交接单',scene.mission+' · '+missionId, '场站　'+scene.site,
    '航线 v'+scene.routeRevision+' / 测绘底图 v'+scene.surveyRevision,
    '页面最近读取的版本　航线 v'+latestRoute+' / 场站底图 v'+latestSurvey,
    scene.surveyRevision!==latestSurvey||scene.routeRevision!==latestRoute?'版本已变化，请先重新读取和校核。':'交接时请核对现场最新变化。',
    '底图来源　'+(scene.metadata?.kind==='example'?'教学示例 · ':'')+(scene.metadata?.source??'未知'),
    '测量日期　'+(scene.metadata?.surveyedOn??'未知')+'　导出时间　'+new Date().toISOString(),
    '计划到访 '+metrics.targets+' / '+metrics.panelCount+' 块，水平里程 '+metrics.horizontalM+' m。',
    '需调整 '+metrics.issues.length+' 段，缺地形或航点高程 '+terrain.size+' 段。',
    '预留水平距离 '+plan.lateralMarginM+' m；最低地形净空 '+plan.minTerrainM+' m；垂直误差上界 '+(metrics.verticalErrorM==null?'未知':metrics.verticalErrorM+' m')+'。',
    '', '依次到访 · WGS84 经纬度 / 计划绝对椭球高'
  ];
  metrics.points.forEach((point,i)=>{
    const item=items.get(point.id);
    const label=item?.kind==='panel'?item.row+' 排 / '+item.position+' 位':'转折点';
    lines.push((i+1)+'. '+point.id+' · '+label+'　'+point.lonLat.map(v=>v.toFixed(7)+'°').join(', ')+'　'+(point.height==null?'高程待测':point.height.toFixed(2)+' m'));
    const report=reports.get(point.id);
    if(item?.kind==='panel')lines.push(report?'   最新现场回执　'+report.outcome+' · '+report.author+' · '+report.recordedAt+'　'+report.note:'   现场回执待登记');
    if(i>0&&conflicts.has(i))lines.push('   来向航段 '+i+' 需调整　'+conflicts.get(i));
    if(i>0&&terrain.has(i))lines.push('   来向航段 '+i+' 缺地形或航点高程，净空待核。');
  });
  lines.push('','本单记录规划点位。实际起降、返航、线缆及空域由现场人员在地面站复核。');
  downloadText(missionId+'-航线v'+scene.routeRevision+'-现场交接单.txt','\ufeff'+lines.join('\r\n'));
}

