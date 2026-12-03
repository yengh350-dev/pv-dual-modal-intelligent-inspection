"""Offline inspection handoff using the same original pixels and review IDs as the platform."""
import hashlib
import io
import json
from html import escape
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from PIL import Image

from .evidence_fusion import time_conflict
from .vision_geometry import file_capture_time, oriented_rgb


def text(value):
    return escape(str(value)) if value is not None else "—"


DECISIONS = {"pending": "待复核", "dispatched": "已派单", "recapture": "待补拍", "dismissed": "已排除"}
CHANNELS = {"RGB": "可见光 RGB", "THERMAL": "热红外 Thermal"}
CSS = """
*{box-sizing:border-box}body{margin:0 auto;padding:32px 24px 60px;max-width:1040px;color:#192839;font:16px/1.6 system-ui,sans-serif}
h1{font-size:28px}h2{margin-top:2em;border-bottom:2px solid #29435e;padding-bottom:6px}h3{margin-bottom:4px}
p{margin:8px 0}small,figcaption{color:#4a5969}a{color:#185596}figure{margin:12px 0}.photo{position:relative;background:#15212b}
.photo img{display:block;width:100%}.photo svg{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}
table{border-collapse:collapse;width:100%;margin:12px 0}td,th{border-bottom:1px solid #ced5db;text-align:left;vertical-align:top;padding:6px}
th{background:#edf1f5}td,p,li{overflow-wrap:anywhere}td,blockquote{white-space:pre-line}blockquote{margin:8px 0;padding:8px 14px;border-left:3px solid #8da3b7}
@media print{body{padding:0;font-size:11pt}figure,tr{break-inside:avoid}h2,h3{break-after:avoid}.photo{max-width:165mm}}
"""


def channel_report(channel, lineage, prediction, review, preview, original):
    meta = lineage.get("metadata") or {}
    kind = meta.get("timestamp_kind")
    captured = meta.get("captured_at")
    timing = ("声明的设备采集时间" if kind == "device_capture" else "浏览器采样时间") + " " + text(captured) if (
        captured and kind in {"device_capture", "browser_sample"}) else "采集时间未知"
    parts = [f'<section><h2>{CHANNELS[channel]}</h2><p>{text(meta.get("source_name"))} · {timing}</p>']
    file_time = lineage.get("fileCaptureTime")
    if file_time:
        parts.append(f'<p>文件内相机时间：{text(file_time["localTime"])} {text(file_time.get("utcOffset") or "时区未知")} · 设备时钟同步情况须另行核对。</p>')
    w, h = lineage["width"], lineage["height"]
    boxes, rows = [], []
    decisions = {r["detectionIndex"]: r for r in review.get("candidateReviews", [])}
    orders = {r["detectionIndex"]: r["workOrderId"] for r in review.get("candidateOrders", [])}
    legacy = review.get("workOrderId") if not orders else None
    for i, detection in enumerate((prediction or {}).get("detections", [])):
        b = detection["box"]
        x, y, right, bottom = (float(b[k]) for k in ("x1", "y1", "x2", "y2"))
        size = max(4, min(w, h) / 38)
        lx, ly = max(0, min(x, w - size * 2)), max(size, min(h - 1, y - size * .18))
        boxes.append(f'<rect x="{x}" y="{y}" width="{right-x}" height="{bottom-y}" fill="none" stroke="#ffd44e" stroke-width="2" vector-effect="non-scaling-stroke"/>'
                     f'<text x="{lx}" y="{ly}" fill="white" stroke="#192839" stroke-width="{size*.18}" paint-order="stroke" font-size="{size}" font-weight="bold">{i+1}</text>')
        record = decisions.get(i, {})
        decision = "已派单" if i in orders else "历史整帧工单" if legacy else DECISIONS.get(record.get("decision", "pending"), "待核对")
        rows.append(f'<tr><td>#{i+1} {text(detection["className"])}</td><td>{float(detection["confidence"]):.3f}</td>'
                    f'<td>{decision}</td><td>{text(record.get("note"))}</td><td>{text(orders.get(i) or legacy)}</td></tr>')
    parts.append(f'<figure><div class="photo"><img src="{preview}" alt="{CHANNELS[channel]}原图预览">'
                 f'<svg viewBox="0 0 {w} {h}" preserveAspectRatio="none" aria-hidden="true">{"".join(boxes)}</svg></div>'
                 f'<figcaption>{w} × {h} 像素 · <a href="{original}">查看原始文件</a></figcaption></figure>')
    if prediction:
        parts.append(f'<p>模型 {text(prediction.get("modelId"))} · 原生通道分数</p>')
        if prediction.get("aerialDomainValidated") is False:
            parts.append(f'<p>{text(prediction.get("boundary") or "该模型的航拍适用性仍待验证。")}</p>')
    if rows:
        parts.append('<table><thead><tr><th>本通道候选</th><th>模型分数</th><th>复核状态</th><th>最近说明</th><th>工单</th></tr></thead>'
                     f'<tbody>{"".join(rows)}</tbody></table>')
    elif prediction is None:
        parts.append('<p>此通道检测未完成，请查看任务结果中的失败原因。</p>')
    else:
        parts.append('<p>当前阈值下检出 0 个候选。现场健康状况仍需核查。</p>')
    history = review.get("reviewHistory", [])
    if history:
        entries = ''.join(f'<li>#{r["detectionIndex"]+1} · {text(DECISIONS.get(r["decision"], r["decision"]))} · '
                          f'{text(r["actorName"])} · {text(r["at"])}<br>{text(r["note"])}</li>' for r in history)
        parts.append(f'<details><summary>逐框复核记录（{len(history)}）</summary><ol>{entries}</ol></details>')
    for link in review.get("followups", []):
        parts.append(f'<p>候选 #{link["detectionIndex"]+1} · 补拍任务 {text(link["taskId"])} · {text(link["state"])}</p>')
    return ''.join(parts) + '</section>'


def build_package(data, raw_images):
    files = {}
    channels = []
    result = data["result"]
    reviews = {r["modality"]: r for r in data["reviews"]}
    for frame in result["lineage"]:
        channel = frame["modality"]
        raw = raw_images[channel]
        suffix = "png" if raw.startswith(b"\x89PNG") else "jpg"
        original, preview = f"originals/{channel}.{suffix}", f"previews/{channel}.jpg"
        files[original] = raw
        if "fileCaptureTime" not in frame:
            frame["fileCaptureTime"] = file_capture_time(raw)
        with oriented_rgb(raw) as raster:
            if raster.size != (frame["width"], frame["height"]):
                raise ValueError("原图方向或尺寸与留档结果不一致")
            prediction = result["predictions"].get(channel)
            if prediction and prediction.get("image") != {"width":raster.width, "height":raster.height}:
                raise ValueError("模型坐标与留档原图尺寸不一致")
            raster.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
            output = io.BytesIO()
            raster.save(output, format="JPEG", quality=88)
            files[preview] = output.getvalue()
        channels.append(channel_report(channel, frame, prediction, reviews.get(channel, {}), preview, original))
    orders = []
    for o in data["workOrders"]:
        panel = o.get("surveyPanel") or {}
        where = (f'组件 {text(panel["panelId"])} · 底图 v{text(panel["surveyRevision"])} · '
                 f'测绘来源 {text(panel.get("source"))} · 声明水平误差 {text(panel.get("horizontalErrorM"))} m') if panel else text(o.get("fieldLocation"))
        orders.append(f'<article><h3>{text(o["id"])} · {text(o["title"])}</h3><p>{text(o["status"])} · 负责人 {text(o["owner"])} · 期限 {text(o["dueAt"])}</p>'
                      f'<p>人工核实位置：{where}</p><blockquote>{text(o["requirements"])}</blockquote></article>')
    fusion = result["fusion"]
    registration = result.get("registration") or {}
    conflict = time_conflict(fusion)
    if data["paired"] and fusion["state"] == "associated" and not conflict:
        alignment = f'已记录 {len(fusion["matches"])} 对空间关联。'
    elif data["paired"]:
        alignment = '按两个通道独立核查。'
    else:
        alignment = '单通道巡检。'
    reg_state = {"accepted":"通过", "rejected":"未通过", "needs_review":"待人工核对"}.get(registration.get("state"))
    if reg_state:
        alignment += ' 配准检验：' + reg_state + '。'
    if conflict:
        alignment += " 文件内时差与声明时差冲突。" if fusion.get("temporalStatus") == "source_conflict" else " 两路采集时间冲突。"
    elif data["paired"] and fusion.get("captureSkewMs") is None:
        alignment += ' 两路采集时差未知。'
    report = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>巡检证据交接 · {text(data['missionId'])}</title><style>{CSS}</style><main><h1>巡检证据交接</h1>
<p>巡检任务 {text(data['missionId'])} · 分析编号 {text(data['id'])}</p><p>导出时间 {text(data['exportedAt'])}</p>
<p>{alignment} 图中编号对应本通道模型候选。框的位置使用方向校正后的图像坐标，现场组件编号以人工核实记录为准。</p>
{''.join(channels)}<h2>关联工单</h2>{''.join(orders) or '<p>导出时暂无关联工单。</p>'}
<p><a href="analysis.json">完整分析与复核数据</a> · <a href="manifest.json">文件校验清单</a></p></main></html>"""
    def encode(value):
        return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
    files["report.html"] = report.encode("utf-8")
    files["analysis.json"] = encode(data)
    manifest = {"format":"sentinel-field-package-1", "analysisId":data["id"], "exportedAt":data["exportedAt"],
                "files":[{"path":k, "bytes":len(v), "sha256":hashlib.sha256(v).hexdigest()} for k, v in files.items()]}
    files["manifest.json"] = encode(manifest)
    stream = io.BytesIO()
    with ZipFile(stream, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content, compress_type=ZIP_STORED if path.startswith(("originals/", "previews/")) else ZIP_DEFLATED)
    return stream.getvalue()
