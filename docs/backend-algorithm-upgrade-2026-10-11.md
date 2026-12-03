# 后端强化与模型候选验收

## 已生效的后端改进

- 分析任务提交、重试和取消共用数据库事务门控；全局 32 项、单账号 8 项在同一事务内校验和落库，不再依赖进程内 Python 锁维护入队限额。SQLite 独立连接和真实双进程并发测试通过；PostgreSQL 使用冲突安全插入与行锁策略，但本轮没有 PostgreSQL 实例验收。
- 入队数据库操作在线程池执行，避免等待数据库写锁阻塞异步事件循环。锁竞争返回可重试的 503，配额耗尽返回 429，异常会回滚新证据和限额事务。
- 请求流接收阶段限制总大小 20 MB，覆盖没有 Content-Length 的流式请求；波形 CSV 接口总请求允许 32 MB，保留原有 30 MB 文件上限。超大分块 multipart 上传立即关闭已创建的临时文件并返回可追踪的 413，不继续接收剩余块。每张原图仍限制 8 MB、1600 万像素。原图解码并发最多 2 项，防止集中解码放大内存占用。
- 新增 GET /api/v1/analysis/queue：按真实数据库状态返回排队/执行数量、最早排队时间、过期租约、容量与告警标志。不把本机处理耗时当作无线传输延迟。
- 结果新增 runtimeTiming，分别记录完整性与解码、模型产物检查、模型调用耗时；任务同时记录空间关联耗时，明确不包含网络与最终发布提交时间。
- 配对任务必须包含提交时的主原图，且通道、场站任务关系正确，防止同任务内串错证据。
- 生产环境拒绝开发密钥、少于 32 字节的 JWT_SECRET 和通配 CORS 来源；没有修改用户现有密钥。模型报告结构损坏时不再因空摘要而崩溃。
- 冒烟测试明确选择 demo AI 路由，不会因用户配置了密钥而自动调用外部付费模型。

## 实际模型试验

原始图片、标注、现用权重和业务数据库均未覆盖。候选训练采用本地镜像链接，所有训练缓存留在平台 artifacts 目录；训练前后核对数据内容指纹及源权重。验证集用于候选选择，测试集仅在候选通过验证门槛后才允许作为上线否决检查。

1. SAHI 重叠切片：320 像素切片、20% 重叠、原生 416 推理、最多 64 个切片、每批 4 张；按原图坐标恢复热斑，NMS 去重，保留其他类别原生候选。140 张验证图上热斑 Precision 从 76.6% 降到 54.3%，Recall 从 65.9% 到 66.7%。未通过，正式入口不启用。
2. 原生 640 候选：在现用权重基础上实际训练 8 轮，使用 1148 张训练图和 140 张验证图。验证 mAP50-95 从 0.2824 到 0.2746；固定阈值 0.4 下热斑 Precision 从 76.6% 到 80.4%，Recall 从 65.9% 到 45.1%。精确率的局部改善不能掩盖漏检和其他类别回退，候选未替换上线。
3. 双模型热斑补检：保留原模型其他类别，只合并新模型的热斑候选，不平均分数。验证热斑 Recall 没有提升，增加了误检，也被拒绝。

三项试验均未通过预先设置的验证门槛，因此没有用测试集再挑参数，也没有更换正式模型。上述工作点计数不是 mAP，也不是跨场站准确率。候选保留用于复现，不向业务页面包装成已上线的“高精度版本”。

## 验收记录

- artifacts/sliced-detection-20261011-r1/comparison.json：切片试验。
- artifacts/precision-training-20261011/comparison.json：实际训练与原始验收。
- artifacts/precision-release-20261011/release-audit.json：采用与正式检测一致的 RGB 解码像素再核验候选。
- artifacts/hotspot-ensemble-20261011-final/comparison.json：双模型补检的最终验证。
- artifacts/backend-hardening-20261011/http-pipeline-smoke-final.json：更新服务后，真实 JWT 登录、原图检测、人工复核派单与可追溯导出，明确标为非现场测试。
- artifacts/backend-hardening-20261011/originals/verification.json：重跑 140 张红外测试原图和 20 张 RGB 测试原图的入队、检测、坐标、原片指纹与版本化导出；现用模型计数保持一致。RGB 为既有测试集子样本，不作为完整 RGB 验收，更不是同航次双模态配对验证。

验证：146 项后端测试、16 项前端回归、前端生产构建、10 项基础接口冒烟及完整检测派单链路通过。已有 HLS 包体积警告仍在，不影响本轮构建通过。

## 部署边界

队列入队限额已改为数据库级，但推理锁和解码并发控制仍是进程内资源策略。当前运行方式继续采用单服务进程、单推理工作线程；不能据此宣称已实现跨机器 GPU 调度或多进程共享推理容量。

现场使用仍缺同航次配对原片、辐射测温元数据、独立标定、组件台账和定位、现场复测真值及新航次盲测。当前训练集没有完整无缺陷背景样本，且相邻帧组相关；需补充经核实的健康组件、反射/遮挡/连接器等困难样本，而不是把生成图或未确认裁剪区当作健康真值。现用模型在既有测试集阈值 0.4 的热斑召回仍约 47.1%，不能用空候选判定“无故障”。

## 复现

从平台根目录运行，输出目录必须是新目录。训练和重型验收不要与现场推理服务争用同一计算资源。

```bash
PYTHONPATH=backend .venv/bin/python -m unittest discover -s backend/tests -v
PYTHONPATH=backend .venv/bin/python training_pipeline_v2/train_precision_candidate.py \
  --data /absolute/path/to/prepared/v1/dataset.yaml \
  --epochs 8 --output artifacts/new-training-run
PYTHONPATH=backend .venv/bin/python training_pipeline_v2/verify_candidate_release.py \
  --training-output artifacts/new-training-run --output artifacts/new-release-audit
```

实现参考 SAHI 官方切片及后处理接口（https://obss.github.io/sahi/quick-start/）和 SQLAlchemy 官方 SQLite 事务说明（https://docs.sqlalchemy.org/en/20/dialects/sqlite.html）。使用已安装并锁定的 SAHI 0.11.36，兼容当前 Python 3.9，不复制未知来源的推理代码。
