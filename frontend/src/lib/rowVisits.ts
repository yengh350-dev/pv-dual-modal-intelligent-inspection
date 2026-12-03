import type { SiteItem } from './spatial';

export function surveyedRows(items:SiteItem[]) {
  const grouped=new Map<string,SiteItem[]>();
  for(const item of items){
    if(item.kind!=='panel'||!item.row||!item.center)continue;
    const row=grouped.get(item.row);
    if(row)row.push(item);else grouped.set(item.row,[item]);
  }
  return [...grouped].sort(([a],[b])=>a.localeCompare(b,'zh',{numeric:true})).map(([id,panels])=>({
    id, panels:panels.sort((a,b)=>a.position!-b.position!)
  }));
}

export function rowVisits(rows:ReturnType<typeof surveyedRows>,from:string,to:string) {
  const first=from?rows.findIndex(row=>row.id===from):0;
  const last=to?rows.findIndex(row=>row.id===to):rows.length-1;
  if(first<0||last<first)throw Error('结束排须位于起始排之后或与其相同。');
  const visits:string[]=[];
  let previous:SiteItem|null=null;
  for(const row of rows.slice(first,last+1)){
    let panels=row.panels;
    if(visits.length+panels.length>2000)throw Error('所选范围超过 2000 个航点，请缩小本次任务的起止排。');
    if(previous){
      const [x,y]=previous.center!;
      const distance=(item:SiteItem)=>Math.hypot(item.center![0]-x,item.center![1]-y);
      if(distance(panels[panels.length-1])<distance(panels[0]))panels=[...panels].reverse();
    }
    visits.push(...panels.map(item=>item.id));previous=panels[panels.length-1];
  }
  return visits;
}

