import { useEffect, useRef, useState } from 'react';
import study from './field-film-case.json';

export type BranchId = 'gate' | 'reading';
export type FilmDecision = { at: number; step: string; choice: string };

interface Props {
  id: BranchId;
  choose: (chapter: string, choice: string, repeat?: boolean) => void;
  skip: () => void;
}

export function FieldGateExercise({ id, choose, skip }: Props) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [sample, setSample] = useState<number | null>(null);
  useEffect(() => { heading.current?.focus(); }, []);
  const before = study.readings[0];
  const observation = sample === null ? null : study.readings[sample];
  return <section className="shift-exercise gate-practice" aria-labelledby="field-check-title">
    <div className="shift-exercise-head"><span>跟岗练习 · A-03 / 18-07</span><button type="button" onClick={skip}>跳过本次</button></div>
    <h3 ref={heading} tabIndex={-1} id="field-check-title">{id === 'gate' ? '这组影像能派单吗？' : '哪组记录能和作业前比较？'}</h3>
    {id === 'gate' ? <>
      <p>首次采集的候选置信度为 {study.bad.confidence}。结合采集记录，决定值班台下一步怎么做。</p>
      <dl className="gate-readings">{[['采集时差', study.bad.sync + ' ms'], ['重投影误差', study.bad.error + ' px'], ['持续观测', study.bad.frames + ' 帧']].map(([k,v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}</dl>
      <div className="shift-buttons">
        <button type="button" onClick={() => choose('复采与复算', '隔离首组影像，重新采集')}>隔离并复采</button>
        <button type="button" onClick={() => choose('查看阻断依据', '查看首组影像的阻断依据')}>逐项核对门控</button>
        <button type="button" onClick={() => choose('查看阻断依据', '尝试直接派单，门控已拦截')}>直接派单</button>
      </div>
    </> : <>
      <p>作业前辐照度为 {before.sun} W/m²，目标与参照组件温差为 {before.delta} °C。两次复测使用同一参照组件。</p>
      <div className="gate-samples" role="group" aria-label="选择复测记录">{study.readings.slice(1).map((r,i) =>
        <button type="button" key={r.name} aria-pressed={sample===i+1} onClick={() => setSample(i+1)}>
          <strong>{r.name}</strong><span>辐照 {r.sun} W/m²</span><span>目标 {r.target} °C · 参照 {r.reference} °C</span>
        </button>)}</div>
      <p role="status">{observation ? '复测相对温差　'+observation.target+' − '+observation.reference+' = '+observation.delta+' °C' : '请选择准备作为验收依据的记录。'}</p>
      <button type="button" className="shift-next" disabled={sample===null} onClick={() => {
        if (sample === 1) choose('退回补测', '选用低辐照初测，退回补测', true);
        if (sample === 2) choose('回填可比记录', '选用同条件补测，温差缩小 '+study.reduction+' °C');
      }}>提交判断</button>
    </>}
  </section>;
}

