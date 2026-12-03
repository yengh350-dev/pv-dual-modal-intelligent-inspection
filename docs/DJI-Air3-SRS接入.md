# DJI Air 3S 实时视频接入

本次设备已由用户确认为 DJI Air 3S、DJI RC 2 带屏遥控器、DJI Fly 1.14.30，采用同一 Wi-Fi 下的本地电脑联调，没有公网服务器。下文通道名 `air3-01` 只是 ASCII 流标识，不是机型识别结果；登记机型默认为 Air 3S，也可用 `MEDIA_AIRCRAFT` 配置为 Air 3。

## 接入边界

链路为 Air 3S → RC 2 及 DJI Fly → RTMP → SRS → 同源 HLS → 平台视频巡检指挥台。Air 3S 只有可见光相机，使用 RGB 通道；本方案不提供热红外测温、飞控、GPS、电池或设备身份独立认证。现有 RGB 模型是研究模型，未通过 Air 3S 光伏航拍现场验收，模型候选不等于故障结论。

应在 DJI Fly 而不是 DJI Pilot 中设置。根据大疆当前官方指南，RC 2 支持 RTMP，但直播分辨率限 720p；DJI Fly 1.16.0 及之后，RC 2 通过 DJI Fly 直播需要插入麦克风。RC-N2 通过相连手机推流。菜单和兼容性以实际遥控器、固件及 DJI Fly 版本为准。

当前 1.14.30 先按实际 RTMP 入口联调，不为本次测试强制升级；1.16.0 起的麦克风要求不直接套用到当前版本。2026-10-25 收到的遥控器照片确认只有一个完整 RTMP 地址输入栏，可选 720P、5Mbps/3Mbps；首次地面测试使用 720P、3Mbps。照片显示 DJI 账号未登录，若直播因此受阻，需要设备持有人自行登录，不在平台保存 DJI 账号密码。

目前本机 Docker Desktop、SRS、Nginx 和独立 API 已运行。已用合成 H.264/AAC 测试信号完成真实 RTMP → SRS → 登录鉴权 HLS → 浏览器播放与画布动态像素验收；这不是无人机实拍验收，尚待 RC 2 开始直播。测试发布器已停止。隔离数据库与私有配置保存在 .air3-lan，不覆盖原业务数据库。

## 本机已部署实例

网页入口：`http://172.20.10.2:8080/command-center`。2026-10-25 切换网络后，电脑地址由 10.201.182.240 变为 172.20.10.2，已更新绑定地址并重启本套 API、SRS 和 Nginx；健康检查、媒体授权和 RTMP 端口连通检查通过，真实遥控器推流仍待验证。旧浏览器地址和旧遥控器推流地址不再适用。完整 RTMP 地址、独立管理员账号和随机密码保存在本机 `.air3-lan/连接资料.json`，权限 0600，禁止公开、提交 Git 或放进截图。推流地址中的查询参数必须一起填写；密钥与账号本次未轮换。

首次联调任务为“Air3S 地面图传联调（非巡检任务）”，不是实际场站任务，不包含虚构坐标或故障。平台登录后点击“接入视频”→“连接 Air 3S”，等待画面后播放。可用“分析当前帧”抽取冻结帧；普通室内画面不适合光伏模型，不应据此生成真实故障工单。

本机采用 `docker-compose.lan.yml`：SRS/Nginx 运行在容器中，API 使用现有 Python 环境，网页使用已构建 dist。该模式避免再次下载整套机器学习镜像；完整 Docker 构建曾因镜像仓库鉴权网络错误中止，不能将其写作完整镜像构建通过。

电脑重启后先打开 Docker Desktop，在平台根目录的一个终端运行：

```bash
.venv/bin/python scripts/run-air3-local-api.py
```

保持该终端运行，在另一个终端执行：

```bash
/Applications/Docker.app/Contents/Resources/bin/docker compose --env-file .env.media --project-name sentinel-air3-lan -f docker-compose.lan.yml up -d
```

API 使用 8031 端口；端口已被占用时脚本拒绝接管，不会杀死其他程序。Wi-Fi IP 变化后先停止本套容器/API，核对并更新 `.env.media` 的 MEDIA_BIND_IP、ALLOWED_ORIGINS，再重启；遥控器也必须换用新地址。不要直接重跑初始化脚本覆盖密钥。

RTMP 和网页均绑定当前 Wi-Fi 地址；本地 API 8031 需允许 Docker 访问，不是已完成公网加固的部署。仅在受信局域网联调，勿做路由器公网映射。

## 先选择部署位置

建议先在同一 Wi-Fi 下联调。电脑和 RC 2（或 RC-N2 所连接手机）必须可相互访问；访客 Wi-Fi、热点客户端隔离、防火墙可能阻断连接。推流地址使用电脑的局域网 IP，不是 127.0.0.1。云服务器则需要公网 IP 或域名，先配置防火墙和 HTTPS。不要为了测试而暴露 Docker 管理接口。

本配置只映射 RTMP TCP 1935。SRS 的 HTTP 文件端口 8080 和管理 API 均不直接发布；网页视频经已有平台端口 8080 的 `/stream/live/` 路径访问，公网部署应在受控反向代理后使用 HTTPS。1935 上的原生 RTMP 播放被回调拒绝，避免绕过平台登录观看。

SRS 6 默认 HLS 上下文会触发 `on_play`。本配置明确关闭 `hls_ctx`、`hls_ts_ctx`，由 Nginx 对每个 HLS 请求鉴权，否则原生 RTMP 拒绝回调也会误挡合法 HLS；内部 HLS 文件端口仍不对外开放。

RTMP 本身不加密。公网推流优先使用可信 VPN/专线或合适的受限网络；仅加一个推流密钥并不等于传输加密。限制来源、妥善保存密钥，不要在截图、工单、聊天或公开日志中展示完整推流 URL。

## 启动步骤

2026 年 10 月 25 日切换网络后，本机 en0 地址为 `172.20.10.2`。下面仅是全新部署的初始化示例，当前机器已有配置，不要重复初始化；Wi-Fi 或 DHCP 变化后须重新核对实际地址并更新现有配置。脚本不覆盖已有配置。

```bash
python3 scripts/init-media-config.py --lan-ip 172.20.10.2 --allow-lan-http
```

当前电脑已安装并启动 Docker Desktop 4.96.3 / Engine 29.9.2，SRS 与 Nginx 已启动；已核对新直播设置截图。该 IP 已通过本机网关验收，但尚未验证遥控器到电脑的 Wi-Fi 客户端连通性。

在目标部署机安装 Docker Engine/Desktop 和 Docker Compose 插件，打开平台根目录。不要覆盖已有 `.env`、数据库或正在运行的部署。

```bash
python3 scripts/init-media-config.py
```

脚本只在文件不存在时生成 `.env.media`，使用随机独立 JWT 密钥与推流密钥，文件权限为 0600，不向终端显示密钥。文件已被 Git 忽略。配置以下非密钥项：

- `MEDIA_BIND_IP`：默认 127.0.0.1，仅供本机测试。局域网联调改为电脑的局域网网卡 IP；云服务器通常需绑定 0.0.0.0，同时限制安全组来源。绑定公网 IP 不一定适用于 NAT 云主机。
- `ALLOWED_ORIGINS`：平台实际浏览器来源，例如 `http://192.168.1.20:8080`；不能是 RTMP 地址。
- `MEDIA_COOKIE_SECURE`：公网 HTTPS 保持 true。仅受信局域网的 HTTP 联调可临时设 false；恢复公网前改回 true。
- `MEDIA_STREAM_NAME`：默认 air3-01，限英文字母、数字、连字符和下划线；推流地址与播放地址自动按此名称对应。
- 已有生产部署应沿用其安全的 `JWT_SECRET`，不要在不知情时轮换导致所有用户会话失效。该文件中的新密钥仅适用于新部署或有计划的轮换。

```bash
docker compose --env-file .env.media -f docker-compose.yml -f docker-compose.media.yml config --quiet
docker compose --env-file .env.media -f docker-compose.yml -f docker-compose.media.yml up -d --build
```

新生产数据库不会自动生成演示账号。仅首次空库执行以下命令，交互输入管理员邮箱、名称与密码；已有账号时脚本拒绝改写：

```bash
docker compose --env-file .env.media -f docker-compose.yml -f docker-compose.media.yml exec api python /opt/bootstrap-media-admin.py
```

已有 Docker 部署会继续使用原来的命名数据卷。不要运行 `down -v`。生产镜像中 SRS 使用 6 系列；实际部署验收后应记录镜像摘要、Docker 版本及配置，固定经过测试的镜像。

## DJI Fly 填写

打开相机画面 → 右上角设置 → 图传 → 选择直播平台 → RTMP。遥控器或手机需要能访问服务器的网络。起飞不是启动直播的前置条件，先在地面安全测试，不要边驾驶边操作平台。

填写完整地址，下面只是占位示例，不是现成可用地址：

```text
rtmp://服务器IP:1935/live/air3-01?token=本机配置中的MEDIA_PUBLISH_TOKEN
```

如果 App 分开要求服务器地址与推流码：服务器地址为 `rtmp://服务器IP:1935/live`，推流码为 `air3-01?token=实际密钥`。不要漏掉中间的斜杠。若遥控器版本不能保留查询参数，不要删除鉴权或开放匿名推流，应先提供设置界面和报错再适配。

先选择保守码率和兼容分辨率，核对实际 App 可选项；RC 2 用 720p。确认开始直播且没有网络/麦克风报错。服务器等待关键帧并生成分片，平台第一次打开可能需要数秒，不能看到空画面就认定飞行器故障。

## 平台观看与分析

登录平台，进入指挥大屏中的视频巡检指挥台，选择正确任务。任务登记设备来自原任务，不能因为接通视频就把其他任务的 Matrice 等登记自动改成 Air 3；可另建正确的巡检任务。

点击“接入视频”→“连接 Air 3S”。平台申请 5 分钟的 HttpOnly 播放 cookie，每两分钟在登录有效时续期；播放清单和每个分片都须鉴权。同源播放可避免跨域画布取帧污染。推流密钥不会下发浏览器，普通平台访问 JWT 也不会放入视频 URL。

该入口依赖 Docker 部署的 Nginx `/stream/` 网关；普通 `npm run dev` 不会自行运行 SRS 或补齐媒体网关，默认未启用时会返回明确的 503。已有第三方 HLS 可继续通过“其他 HLS 播放地址”接入，但其跨域与访问权限需单独配置。

看到画面后可手动播放、分析当前帧或连续采样；当前帧候选来自 RGB 模型。正式留档使用“原始帧送高精度检测”，仅表示全分辨率送入正式队列，不代表能恢复直播压缩前的相机原片。确认位置与异常后由人工复核派单，不因单帧分数自动判断故障。

浏览器暂停或缓冲不能被显示成无人机已掉线。画面播放中也只证明播放进展，不证明设备身份、飞行安全或遥测在线。HLS 是分片播放而非硬实时控制通道；2 秒分片、10 秒窗口不是延迟保证，实际受 GOP、网络、编码和浏览器影响。

## 验收清单

1. 无密钥、错误密钥、错误 app/stream/vhost 推流被拒绝；正确密钥仅允许指定通道。
2. 未登录或无播放 cookie 请求 m3u8、ts 返回拒绝；原生 RTMP 播放也被拒绝。
3. 停止推流后不把旧分片当新画面；本配置停止后约 15 秒清理分片，还需真实浏览器和网络断流验收。
4. 登录后可播放，画布取帧成功；Air 3 通道固定 RGB，不能选择热红外。
5. 对真实视频手动抽样，核对采样帧与候选框；正式检测、人工复核、工单和导出对应同一证据。
6. 验证播放授权续期、退出/断开、弱网、重连、手机和 HTTPS。断开主动清 cookie；即使删除请求失败，原授权最长 5 分钟过期，已缓冲内容不能远程收回。

自动化验证不能替代真实设备、弱网和网络验收。配置回调失败时 SRS 应拒绝推流，不应通过临时关闭鉴权“解决”。检查日志时先遮盖完整 RTMP URL 与 token。

2026 年 10 月 25 日验证记录：154 项后端测试（含 8 项媒体用例）、18 项前端回归及生产构建通过。真实合成信号验收包括：匿名 m3u8/ts 返回 401；登录授权后清单、分片均成功且清单推进；Chrome 实际播放 640×360 H.264/AAC；画布像素非黑并随时间变化；RGB 锁定；断开成功。修复了 LAN HTTP 环境 randomUUID 不可用造成的白屏，并优先使用 hls.js/MSE 解决本机原生 HLS 画布采样黑帧问题，原生 HLS 保留为不支持 MSE 时的降级。早先桌面/手机、深/浅 UI 分支测试使用模拟授权，不与本次真实容器播放验收混淆。测试记录在工作区 outputs/air3-20261025/real-media.json；没有改写原有 .env 或业务数据库。真实 DJI 推流、机内时间戳、端到端延迟和现场模型精度仍未验收。

## 官方依据

- 大疆 DJI Fly 直播指南：https://repair.dji.com/help/content?customId=zh-cn03400006727&documentType=artical&lang=zh-CN&paperDocType=paper&re=CN&spaceId=34
- Air 3S 支持：https://www.dji.com/support/product/air-3s
- SRS Docker：https://ossrs.io/lts/en-us/docs/v6/doc/getting-started
- SRS HLS：https://ossrs.io/lts/en-us/docs/v6/doc/hls
- SRS HTTP 回调：https://ossrs.io/lts/en-us/docs/v6/doc/http-callback
