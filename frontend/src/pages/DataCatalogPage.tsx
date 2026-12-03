import { useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowRight, CloudUpload, Download, Search } from 'lucide-react';
import { Button, Drawer, Status } from '../components/ui';
import { downloadJson } from '../lib/actions';

const datasets = [
  ['pv-visible-defect-v1','光伏板可见光裂纹、栅线与斑点标注','2,400 张 / 2,628 框','已划分','本地研究数据'],
  ['pv-panel-segmentation-v1','航拍组件多边形分割，已按原始图组去泄漏','9,614 张 / 76,897 实例','已清洗','本地研究数据'],
  ['distributed-pv-detection-v1','分布式光伏航拍组件定位','4,007 张 / 8,794 实例','已清洗','本地研究数据'],
  ['cell-anomaly-v1','电致发光电池片多标签异常','2,000 张','已训练','本地研究数据'],
  ['pv-power-sample-v1','环境、辐照与组件功率时序','10,000 行','已训练','本地研究数据'],
  ['grid-fault-waveform-v1','16 类并网光伏仿真工况波形','2,226,510 行','已训练','本地研究数据'],
  ['solar-thermal-yolo-v1','光伏热红外缺陷检测数据，按连续航拍帧组划分','1,428 张 / 4,287 框','已验证','本地研究数据'],
  ['dataset-2026-09-05','盐城一期双模态演示结构','4,286 对','标注中','本地私有'],
  ['pvf10-metadata','PVF-10 来源登记','5,579 张','仅登记','公开页面'],
  ['thermal-panel-demo','Thermal Panel 演示清单','353 张','未下载','Zenodo'],
  ['field-calibration','相机标定与配准样本','48 对','待采集','本地私有']
];

export default function DataCatalogPage() {
  const [query, setQuery] = useState(''), [category, setCategory] = useState('research');
  const [selected, setSelected] = useState<(typeof datasets)[number] | null>(null);
  const visible = datasets.filter((item, index) => {
    const group = index < 7 ? 'research' : index === 7 ? 'demo' : 'pending';
    return (category === 'all' || category === group) && item.join(' ').toLowerCase().includes(query.toLowerCase().trim());
  });
  return <div className="resource-section">
    <div className="resource-toolbar"><div className="resource-controls"><label className="inline-search"><Search /><input aria-label="搜索数据目录" placeholder="数据名称、用途或来源" value={query} onChange={event => setQuery(event.target.value)} /></label><select aria-label="数据目录类别" value={category} onChange={event => setCategory(event.target.value)}><option value="research">本地研究数据</option><option value="demo">演示结构</option><option value="pending">来源与采集计划</option><option value="all">全部目录</option></select></div><Link className="button button-primary" to="/analysis?submit=1"><CloudUpload />导入巡检原图</Link></div>
    <div className="resource-note"><p>研究目录来自已有数据登记，不是实时文件扫描。原图导入后的哈希、配对质量与检测结果以分析任务记录为准。</p><Link to="/analysis">查看接入记录<ArrowRight /></Link></div>
    <div className="resource-table-wrap"><table className="resource-table dataset-catalog"><thead><tr><th>数据集 / 用途</th><th>登记规模</th><th>登记状态</th><th>来源</th><th>记录</th></tr></thead><tbody>{visible.map(item => <tr key={item[0]}><td><strong>{item[0]}</strong><small>{item[1]}</small></td><td>{item[2]}</td><td><Status tone={['仅登记','未下载','待采集'].includes(item[3]) ? 'warn' : 'neutral'}>{item[3]}</Status></td><td>{item[4]}</td><td><Button variant="ghost" onClick={() => setSelected(item)}>数据卡<ArrowRight /></Button></td></tr>)}</tbody></table></div>
    {!visible.length ? <p className="resource-message">没有符合当前条件的数据记录。</p> : null}
    <details className="resource-disclosure"><summary>待补充的现场证据<span>融合验证前置条件</span></summary><ul className="resource-checklist"><li>同一时刻、同一场景的 RGB 与热红外原图及标注。</li><li>设备采集时钟、相机标定、坐标映射与配准误差记录。</li><li>可读辐射测温数据、现场电气复测及人工复核结论。</li><li>跨场站测试集与数据来源许可；缺失项不能用演示图片代替。</li></ul></details>
    <Drawer open={Boolean(selected)} title="研究数据卡" onClose={() => setSelected(null)}>{selected ? <div className="detail-drawer"><Status tone="neutral">登记记录 · 非实时验证</Status><h3>{selected[0]}</h3><p>{selected[1]}</p><dl className="evidence-facts"><div><dt>登记规模</dt><dd>{selected[2]}</dd></div><div><dt>登记状态</dt><dd>{selected[3]}</dd></div><div><dt>来源</dt><dd>{selected[4]}</dd></div><div><dt>哈希清单</dt><dd>本页未核验</dd></div></dl><div className="resource-row-actions"><Button onClick={() => downloadJson(`${selected[0]}-dataset-card.json`, { id:selected[0], description:selected[1], registeredSize:selected[2], registeredStatus:selected[3], source:selected[4], verification:'catalog_only', hashesVerified:false })}><Download />下载数据卡</Button><Link className="button button-secondary" to="/data?view=models">关联模型<ArrowRight /></Link></div></div> : null}</Drawer>
  </div>;
}
