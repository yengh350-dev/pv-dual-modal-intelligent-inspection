![光巡智检 · 光伏双模态智能巡检平台](docs/visuals/cover.webp)

# 光巡智检 · Sentinel RGBT

面向光伏场站的无人机影像检测与运维平台。上传同一场景的两张原图，平台完成可见光与热红外独立检测、图像配准和跨模态位置关联，并将证据、人工复核、派单、验收与复测串联起来。

[本地启动](#本地启动) · [界面导览](#界面导览) · [检测原理](docs/项目技术图解.md) · [双图操作与验收](docs/双图分析使用与验收.md) · [API](docs/API规范.md) · [研究成果与数据](docs/成果与复现.md)

## 从现场影像到运维工单

![现场工作流程，包含任务、采集检测、复核派工和验收复测](docs/visuals/workflow.webp)

| 工作场景 | 对应入口 | 产出 |
| --- | --- | --- |
| 现场采集与组织 | 任务与航线、视频巡检指挥台 | 场站与任务记录、视频取帧、现场原图 |
| RGB 与热红外分析 | 证据分析队列 | 两路候选、配准结果、空间关联、原图证据包 |
| 异常处置 | 运维中心 | 人工复核、工单、验收与审计记录 |
| 少发排查与复测 | 发电诊断 | 计量对照、有效区间、巡检事件关联、作业后核验 |
| 资产与成果 | 资产档案、报告中心 | 组件档案、历史证据、结果导出 |

## 界面导览

以下界面来自本地测试环境，展示实际平台操作与样例数据。

![运维中心界面，展示待办、在办工单及筛选操作](docs/visuals/operations.webp)

| 双模态证据操作 | 发电诊断 |
| --- | --- |
| [![移动端证据入口](docs/visuals/evidence-mobile.webp)](docs/visuals/evidence-mobile.webp) | [![发电诊断界面](docs/visuals/energy-review.webp)](docs/visuals/energy-review.webp) |
| 从任务样例直接进入现场双图分析。 | 从两表 CSV 排查少发，关联巡检与工单。[查看时段核对界面](docs/visuals/evidence-time.webp) |

### 双模态证据复核

![双模态证据复核页面，展示热红外与 RGB 滑杆对照和右侧证据质量区](docs/visuals/dual-evidence.webp)

样例界面展示对照交互、候选标注与复核入口。可以通过顶部按钮上传现场双图。

### 视频巡检指挥台

[![视频巡检指挥台，展示视频来源、采样控制及当前帧分析](docs/visuals/video-command.webp)](docs/visuals/video-command.webp)

可接入局域网 HLS、打开巡检录像并采样分析。截图为等待视频接入状态。

[产品演示视频](frontend/public/assets/platform-tour.mp4) · [现场场景演示视频](frontend/public/assets/field-shift.mp4)

## 双图分析原理

![双模态影像处理流程，包含原图校验、独立检测、配准、空间关联和复核](docs/visuals/fusion.webp)

后端使用两路检测模型。RGB 和热红外候选在共同可视区域内进行几何关联，系统同时记录图像来源、配准状态、位置稳定性和人工复核信息。缺失时间戳或温度标定时，平台保留相应的证据限制。热异常进入工程处置前需人工核实。

## 本地启动

建议使用 Python 3.11 或 3.12、Node.js 22 和 Git。首次安装依赖需要联网。

```bash
git clone https://github.com/yengh350-dev/pv-dual-modal-intelligent-inspection.git
cd pv-dual-modal-intelligent-inspection
```

### macOS

双击 `打开平台.command`。启动脚本会准备环境、启动前后端并打开浏览器。终端窗口用于运行服务。

### Windows 11

完整解压或克隆仓库后，从项目根目录运行以下命令构建网页，再双击 `01-install.cmd` 和 `02-start.cmd`。`03-check.cmd` 用于检查运行环境。脚本按 Windows 11 x64 / Python 3.11 组织。

```powershell
npm --prefix frontend ci
npm --prefix frontend run build
```

### 手动启动

在项目根目录安装后端依赖。完整推理需要安装 ML 依赖。LoFTR 配准使用独立依赖，SIFT 与手动对应点也可使用。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r backend/requirements.txt
.venv/bin/python -m pip install -r backend/requirements-ml.txt
.venv/bin/python -m pip install --no-deps -r backend/requirements-registration.txt
cd backend
../.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

在另一个终端，从项目根目录运行前端：

```bash
npm --prefix frontend ci
npm --prefix frontend run dev -- --host 127.0.0.1
```

打开本地工作台 `http://127.0.0.1:5173`。初始本地演示账号使用 `admin@sentinel-rgbt.com`，口令为 `Sentinel123!`。共享部署前配置独立数据库、随机 JWT 密钥、明确的前端来源与管理员账号。模型微服务、无人机和 AI 配置见下方文档。

## 目录与配置

| 目录 | 内容 |
| --- | --- |
| [frontend](frontend/) | React / TypeScript / Vite 工作台、页面素材、视频与浏览器测试 |
| [backend](backend/) | FastAPI / SQLAlchemy、队列、现场证据、发电诊断、模型卡与推理权重 |
| [training_pipeline_v2](training_pipeline_v2/) | 数据准备、训练、评估和候选发布检查 |
| [artifacts](artifacts/) | 模型筛选、配准与双图工作流的结构化记录 |
| [deploy](deploy/) · [scripts](scripts/) | 容器、局域网媒体网关与维护脚本 |
| [docs](docs/) | 系统架构、接口、操作、图示和成果索引 |

- [AI 服务配置](docs/AI模型接入.md)
- [DJI Air 3S / SRS 接入与本地联调](docs/DJI-Air3-SRS接入.md)
- [安全与部署](docs/安全与部署.md)
- [第三方图像、数据来源与使用范围](docs/成果与复现.md)
