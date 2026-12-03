"""Paired 15-minute meter analysis. Each value is interval energy in kWh."""
import csv
import io
import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from statistics import median

from fastapi import HTTPException

VERSION = "paired-meter-1.0"
HEADER = ["start", "phase", "target_kwh", "reference_kwh", "state"]
STATES = {"normal", "curtailed", "offline", "invalid"}
LIMIT = 4000
LOCAL = timezone(timedelta(hours=8))


def parse_csv(text, phases):
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), strict=True)
    rows = {}
    source = {"unit": "kWh", "unpaired": 0, "reset": 0, "duplicates": 0}
    try:
        names = reader.fieldnames or []
        units = {("target_kwh","reference_kwh"): "kWh", ("target_kw","reference_kw"): "kW",
                 ("target_total_kwh","reference_total_kwh"): "register"}
        if len(names) != 5 or names[:2] != HEADER[:2] or names[-1] != "state" or tuple(names[2:4]) not in units:
            raise ValueError("请使用模板中的 5 列及配对单位")
        source["unit"] = units[tuple(names[2:4])]
        for line in reader:
            if reader.line_num > LIMIT + 1:
                raise ValueError(f"单次最多 {LIMIT} 条")
            if None in line or any(value is None for value in line.values()):
                raise ValueError("列数与表头不一致")
            stamp = datetime.fromisoformat(line["start"].strip().replace("Z", "+00:00"))
            if stamp.utcoffset() is None:
                raise ValueError("时间必须含时区，例如 +08:00")
            stamp = stamp.astimezone(timezone.utc)
            end = stamp if source["unit"] == "register" else stamp + timedelta(minutes=15)
            if stamp.second or stamp.microsecond or stamp.minute % 15 or end > datetime.now(timezone.utc):
                raise ValueError("请填写已结束的整刻钟区间起点")
            phase, state = line["phase"].strip(), line["state"].strip()
            if phase not in phases or state not in STATES:
                raise ValueError("阶段或运行状态不在模板范围内")
            values = [float(line[k]) for k in names[2:4]]
            limit = 1e12 if source["unit"] == "register" else 1e7
            if any(not math.isfinite(x) or not 0 <= x <= limit or 0 < x < 1e-7 for x in values):
                raise ValueError("读数超出范围或精度，请核对单位")
            if source["unit"] == "kW":
                values = [v * .25 for v in values]
            key = stamp.isoformat()
            row = dict(start=key, phase=phase, state=state, target=values[0], reference=values[1])
            if key in rows and row != rows[key]:
                raise ValueError("同一刻钟存在冲突记录")
            source["duplicates"] += int(key in rows)
            rows[key] = row
    except (csv.Error, ValueError, OverflowError) as exc:
        raise HTTPException(422, f"CSV 第 {reader.line_num} 行：{exc}") from exc
    if not rows or {r["phase"] for r in rows.values()} != phases:
        raise HTTPException(422, "文件缺少需要的阶段：" + "、".join(sorted(phases)))
    data = sorted(rows.values(), key=lambda r: r["start"])
    if source["unit"] == "register":
        intervals = []
        for i, row in enumerate(data):
            following = data[i+1] if i+1 < len(data) else None
            end = (datetime.fromisoformat(row["start"]) + timedelta(minutes=15)).isoformat()
            if not following or following["start"] != end or following["phase"] != row["phase"]:
                source["unpaired"] += 1
                continue
            target = round(following["target"] - row["target"], 7)
            ref = round(following["reference"] - row["reference"], 7)
            if min(target, ref) < 0 or max(target, ref) > 1e7:
                source["reset"] += 1
                continue
            intervals.append({**row, "target":target, "reference":ref})
        data = intervals
        if {r["phase"] for r in data} != phases:
            raise HTTPException(422, "累计表读数未形成各阶段连续刻钟；请补充相邻读数并核查换表")
    if "baseline" in phases and max(r["start"] for r in data if r["phase"] == "baseline") >= min(r["start"] for r in data if r["phase"] == "inspect"):
        raise HTTPException(422, "健康基线必须早于全部观察时段")
    return data, source


def quantile(values, p):
    ordered = sorted(values)
    position = (len(ordered) - 1) * p
    i = int(position)
    return ordered[i] + (ordered[min(i + 1, len(ordered) - 1)] - ordered[i]) * (position - i)


def profile(rows):
    usable = [r for r in rows if r["state"] == "normal" and r["reference"] > 0 and r["target"] > 0]
    groups = defaultdict(list)
    for r in usable:
        groups[datetime.fromisoformat(r["start"]).astimezone(LOCAL).date()].append(r)
    groups = {d: samples for d, samples in groups.items() if len(samples) >= 4}
    usable = [r for samples in groups.values() for r in samples]
    if len(usable) < 24 or len(groups) < 3:
        return None
    ratios = [r["target"] / r["reference"] for r in usable]
    daily = {day: median([r["target"] / r["reference"] for r in samples]) for day, samples in groups.items()}
    middle = median(daily.values())
    holdout_errors = []
    for day, samples in groups.items():
        other = median([ratio for d, ratio in daily.items() if d != day])
        expected = other * sum(r["reference"] for r in samples)
        holdout_errors.append(abs(sum(r["target"] for r in samples) - expected) / expected)
    validation_error = quantile(holdout_errors, .9)
    if validation_error > .15:
        return None
    if not math.isfinite(middle) or middle <= 0 or quantile(ratios, .90) - quantile(ratios, .10) > .35 * middle:
        return None
    return dict(ratio=middle, low=min(quantile(ratios, .10), middle*(1-validation_error)),
                high=max(quantile(ratios, .90),middle*(1+validation_error)), validationError=validation_error,
                refMin=quantile([r["reference"] for r in usable], .05),
                refMax=quantile([r["reference"] for r in usable], .95), points=len(usable), days=len(groups))


def matched(window, base):
    reasons = Counter()
    kept = []
    for row in window:
        if row["state"] != "normal":
            reasons[row["state"]] += 1
        elif row["reference"] <= 0 or not base["refMin"] * .8 <= row["reference"] <= base["refMax"] * 1.2:
            reasons["reference_range"] += 1
        else:
            kept.append(row)
    return kept, dict(reasons)


def compute(rows, price, cost, share):
    base = profile([r for r in rows if r["phase"] == "baseline"])
    observed = [r for r in rows if r["phase"] == "inspect"]
    result = dict(version=VERSION, state="insufficient", baseline=base, total=len(observed),
                  used=0, excluded={}, trend=[], first=observed[0]["start"], last=observed[-1]["start"])
    if not base:
        return dict(result, reason="健康基线需至少 3 天各含 4 个有效刻钟，合计 24 个，且跨日对照稳定")
    kept, reasons = matched(observed, base)
    result.update(used=len(kept), excluded=reasons)
    if len(kept) < 8 or len(kept) < .6 * len(observed):
        return dict(result, reason="可比观察不足 8 个刻钟，或有效占比低于 60%")
    ref = sum(r["reference"] for r in kept)
    actual = sum(r["target"] for r in kept)
    expected = base["ratio"] * ref
    deficit = max(0, expected - actual)
    low = max(0, base["low"] * ref - actual)
    high = max(0, base["high"] * ref - actual)
    streak = longest = 0
    prev = None
    for r in kept:
        now = datetime.fromisoformat(r["start"])
        if prev is None or now - prev != timedelta(minutes=15):
            streak = 0
        streak = streak + 1 if r["target"] < r["reference"] * base["low"] * .95 else 0
        longest = max(longest, streak)
        prev = now
    sustained = longest >= 3 and low > .05 * expected
    net = None if None in (price, cost, share) else low * share * price - cost
    state = "review" if sustained else "observe"
    return dict(result, state=state, reason="连续偏低，建议现场核查原因" if sustained else "尚未达到持续少发条件",
                actual=round(actual, 3), expected=round(expected, 3), loss=round(deficit, 3),
                low=round(low, 3), high=round(high, 3), observedRatio=actual / ref,
                streak=longest, net=None if net is None else round(net, 2),
                trend=[dict(start=r["start"], actual=r["target"], expected=round(base["ratio"] * r["reference"], 3)) for r in kept])


def verify_window(rows, result, price, cost):
    kept, excluded = matched(rows, result["baseline"])
    if len(kept) < 8 or len(kept) < .6 * len(rows):
        raise HTTPException(422, "复测有效区间不足。请补充至少 8 个有效刻钟，并使有效占比达到 60%")
    reference = sum(r["reference"] for r in kept)
    actual = sum(r["target"] for r in kept)
    prior = result["observedRatio"] * reference
    delta = actual - prior
    return dict(actual=round(actual, 3), projectedBefore=round(prior, 3), delta=round(delta, 3),
                value=None if price is None else round(delta * price, 2),
                net=None if None in (price, cost) else round(delta * price - cost, 2),
                used=len(kept), excluded=excluded, first=kept[0]["start"], last=kept[-1]["start"])



def trial_recovery(rows):
    """Compare independently metered pilot and untreated reference at similar solar times/output."""
    healthy = profile([r for r in rows if r["phase"] == "baseline"])
    if not healthy:
        raise HTTPException(422, "试洗表对的健康基线不足或不稳定")
    before = [r for r in rows if r["phase"] == "inspect"]
    after = [r for r in rows if r["phase"] == "after"]
    if before[-1]["start"] >= after[0]["start"]:
        raise HTTPException(422, "试洗后的所有区间必须晚于试洗前观察期")
    before_ok, _ = matched(before, healthy)
    after_ok, _ = matched(after, healthy)
    # One-to-one pairing prevents a single good quarter being counted multiple times.
    by_clock = defaultdict(list)
    def clock(row):
        return datetime.fromisoformat(row["start"]).astimezone(LOCAL).strftime("%H:%M")
    for row in before_ok:
        by_clock[clock(row)].append(row)
    pairs = []
    for row in after_ok:
        candidates = by_clock[clock(row)]
        valid = [p for p in candidates if abs(row["reference"]/p["reference"]-1) <= .2 + 1e-10]
        if valid:
            nearest = min(valid, key=lambda p: abs(p["reference"]-row["reference"]))
            candidates.remove(nearest)
            pairs.append((nearest, row))
    count = len(pairs)
    if count < 8 or count < .6 * max(len(before), len(after)):
        raise HTTPException(422, "前后需至少 8 对同一钟点、参照出力相差不超过 20% 的有效刻钟，且各覆盖至少 60%")
    ref_sum = sum(after_row["reference"] for _, after_row in pairs)
    prior_ratio = sum(pre["target"]/pre["reference"]*post["reference"] for pre, post in pairs)/ref_sum
    post_ratio = sum(post["target"] for _, post in pairs)/ref_sum
    gap = healthy["ratio"] - prior_ratio
    if prior_ratio >= healthy["low"] or gap < .05 * healthy["ratio"]:
        raise HTTPException(422, "试洗前与健康基线的差异不足以稳定估算可恢复比例")
    share = max(0, min(1, (post_ratio-prior_ratio)/gap))
    return dict(method="paired-pilot-1", pairs=count, beforeCount=len(before), afterCount=len(after),
                healthyRatio=healthy["ratio"], beforeRatio=prior_ratio, afterRatio=post_ratio,
                share=share, first=before[0]["start"], last=after[-1]["start"])
