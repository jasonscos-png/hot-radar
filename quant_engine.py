# -*- coding: utf-8 -*-
"""热点轮动雷达 · 量化因子、形态识别、轮动追踪、预判选股与异动监控引擎

核心口径完全对齐原版「热点轮动雷达」：
1. 五因子综合评分（横截面去极值 Z-Score 加权）：
   - 5日动量 33.25% + 10日动量 28.50% + 量能扩张 19.00% + 振幅波动 14.25% + 题材关键字 5.00%
2. 近 30 日 K 线 7 类形态自动归类：
   放量新高 / 加速上行 / 上升趋势 / 高位滞涨 / 横盘震荡 / 缩量整理 / 下跌趋势
3. 因子状态（动量 vs 反转）：
   板块 5 日收益排名与次日收益排名的日度 Spearman 秩相关，近 20 日均值 > +0.03 为动量占优，< -0.03 为反转占优
4. 严重异动代理监控：
   10 日累计涨幅 >= +100% 或 30 日累计涨幅 >= +200% 视为触及严重异动，追踪 10 交易日监管窗口及距异动距离
"""
from __future__ import annotations

import json
import math
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any

import numpy as np

from config import (
    ALPHA158_COMPOSITION,
    DATA_DIR,
    FACTOR_FAMILIES,
    FACTOR_LIBRARY,
    SCORE_WEIGHTS,
    TZ,
)
from sources import (
    _match_live_quote,
    _norm_name,
    fetch_24h_summary,
    fetch_benchmark_index,
    fetch_factor_universe_snapshot,
    fetch_intraday_radar,
    fetch_live_concept_quotes,
    fetch_market_breadth,
    fetch_platform_hot_stocks,
    fetch_stock_kline,
    fetch_ths_board_constituents,
    fetch_ths_concept_directory,
    fetch_ths_hot_concepts,
    fetch_ths_hot_stocks,
    fetch_ths_zt_concepts,
    fetch_today_news_and_wires,
    fetch_universe_klines,
    fetch_zt_history,
    fetch_zt_snapshot,
)


def _rankdata(arr: np.ndarray) -> np.ndarray:
    """平均秩（用于 Spearman 相关计算，零 scipy 依赖）。"""
    n = len(arr)
    order = np.argsort(arr, kind="mergesort")
    ranks = np.empty(n, dtype=float)
    sorted_vals = arr[order]
    i = 0
    while i < n:
        j = i
        while j + 1 < n and sorted_vals[j + 1] == sorted_vals[i]:
            j += 1
        avg_r = 0.5 * (i + j) + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg_r
        i = j + 1
    return ranks


def _spearman_corr(x: np.ndarray, y: np.ndarray) -> float | None:
    mask = np.isfinite(x) & np.isfinite(y)
    if int(mask.sum()) < 15:
        return None
    rx = _rankdata(x[mask])
    ry = _rankdata(y[mask])
    sx = rx.std()
    sy = ry.std()
    if sx == 0 or sy == 0:
        return None
    val = float(np.corrcoef(rx, ry)[0, 1])
    return val if math.isfinite(val) else None


def _zscore_clip(vals: np.ndarray, clip: float = 3.0) -> np.ndarray:
    out = np.full_like(vals, np.nan, dtype=float)
    mask = np.isfinite(vals)
    if int(mask.sum()) < 3:
        out[mask] = 0.0
        return out
    sub = vals[mask]
    med = np.median(sub)
    mad = np.median(np.abs(sub - med))
    # MAD 去极值后做标准 Z-score
    if mad > 1e-9:
        lo, hi = med - 5.0 * 1.4826 * mad, med + 5.0 * 1.4826 * mad
        sub_c = np.clip(sub, lo, hi)
    else:
        sub_c = sub
    mu = float(sub_c.mean())
    sd = float(sub_c.std())
    if sd < 1e-9:
        out[mask] = 0.0
    else:
        out[mask] = np.clip((sub_c - mu) / sd, -clip, clip)
    return out


def _classify_form(r5: float, pos20: float, vol_ratio: float, slope10: float) -> str:
    if pos20 >= 0.88 and vol_ratio >= 1.25 and r5 > 0.5:
        return "放量新高"
    if r5 >= 4.0 and slope10 >= 0.30 and pos20 >= 0.68:
        return "加速上行"
    if slope10 >= 0.16 and pos20 >= 0.55 and r5 > 0:
        return "上升趋势"
    if pos20 >= 0.80 and r5 <= 1.2:
        return "高位滞涨"
    if slope10 <= -0.18 and pos20 <= 0.42:
        return "下跌趋势"
    if vol_ratio <= 0.82 and abs(r5) < 3.5:
        return "缩量整理"
    return "横盘震荡"


def _classify_status(rank_now: int, rank_prev: int | None, streak: int, min_rank_5d: int) -> str:
    jump = (rank_prev - rank_now) if rank_prev is not None else 0
    if rank_now <= 15 and jump >= 15:
        return "发酵"
    if streak >= 3 and rank_now <= 25:
        return "持续"
    if rank_now <= 25 or streak >= 1:
        return "活跃"
    if min_rank_5d <= 15 and (rank_now >= 40 or jump <= -20):
        return "退潮"
    return "平淡"


def _compute_kw_heat(
    board_names: list[str],
    wire_items: list[dict[str, Any]],
    hot_stocks: list[dict[str, Any]],
    ths_today_events: list[dict[str, Any]],
) -> dict[str, float]:
    """根据 7x24 快讯、同花顺今日事件、全市场热股概念标签统计每个题材的新闻热度。"""
    news_corpus = "\n".join(it.get("text", "") for it in wire_items).lower()
    event_corpus = "\n".join(
        (ev.get("title", "") + " " + " ".join(t.get("name", "") for t in (ev.get("themes") or [])))
        for ev in ths_today_events
    ).lower()

    tag_counts: dict[str, int] = {}
    for hs in hot_stocks:
        for tg in (hs.get("tags") or []):
            nt = _norm_name(tg)
            if nt:
                tag_counts[nt] = tag_counts.get(nt, 0) + 1

    heats: dict[str, float] = {}
    for name in board_names:
        core = _norm_name(name)
        if len(core) < 2:
            heats[name] = 0.0
            continue
        news_hits = news_corpus.count(core)
        ev_hits = event_corpus.count(core)
        stk_hits = tag_counts.get(core, 0)
        # 综合加权热度分
        score = news_hits * 2.5 + ev_hits * 8.0 + stk_hits * 4.5
        heats[name] = round(score, 2)
    return heats


def _build_anomaly_items(
    hot_stocks: list[dict[str, Any]],
    zt_stocks: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """对热门股与高连板股计算近 3/10/30 日涨幅、严重异动状态与监管期窗口。"""
    zt_by_code = {s["code"]: s for s in zt_stocks}
    candidates: list[dict[str, Any]] = []
    seen: set[str] = set()

    # 优先高连板股，再补同花顺热股前 20
    for s in sorted(zt_stocks, key=lambda x: (-x.get("lbc", 0), -x.get("fund_yi", 0)))[:12]:
        if s["code"] not in seen:
            seen.add(s["code"])
            candidates.append({"code": s["code"], "name": s["name"], "pct": s["pct"], "lbc": s.get("lbc", 1)})
    for s in hot_stocks[:20]:
        if s["code"] not in seen:
            seen.add(s["code"])
            zt = zt_by_code.get(s["code"])
            candidates.append({
                "code": s["code"],
                "name": s["name"],
                "pct": s["pct"],
                "lbc": zt.get("lbc", 0) if zt else 0,
            })

    def _eval_one(cand: dict[str, Any]) -> dict[str, Any] | None:
        bars = fetch_stock_kline(cand["code"], days=42)
        if len(bars) < 12:
            return None
        closes = [b["close"] for b in bars]
        dates = [b["date"] for b in bars]
        n = len(closes)

        def _ret(lookback: int) -> float | None:
            if n <= lookback:
                return None
            base = closes[-1 - lookback]
            return round((closes[-1] / base - 1.0) * 100.0, 1) if base > 0 else None

        r3 = _ret(3)
        r10 = _ret(10)
        r30 = _ret(30) if n > 30 else _ret(n - 1)

        dist10 = (100.0 - r10) if r10 is not None else 999.0
        dist30 = (200.0 - r30) if r30 is not None else 999.0
        dist = round(min(dist10, dist30), 1)
        severe_now = bool((r10 is not None and r10 >= 100.0) or (r30 is not None and r30 >= 200.0))

        # 检查过去 10 个交易日内是否曾经触发严重异动（处于监管期）
        monitor = None
        for idx in range(max(10, n - 11), n):
            rr10 = (closes[idx] / closes[idx - 10] - 1.0) * 100.0 if idx >= 10 and closes[idx - 10] > 0 else -999
            rr30 = (closes[idx] / closes[idx - 30] - 1.0) * 100.0 if idx >= 30 and closes[idx - 30] > 0 else -999
            if rr10 >= 100.0 or rr30 >= 200.0:
                day_num = n - idx
                if 1 <= day_num <= 11:
                    monitor = {
                        "start": dates[idx],
                        "end": dates[-1],
                        "day": day_num,
                        "total": 10,
                    }
                    break

        if monitor and not severe_now:
            status = "监管中"
        elif severe_now:
            status = "严重异动"
        elif dist <= 15.0:
            status = "临近"
        elif dist <= 30.0:
            status = "关注"
        else:
            status = "正常"

        return {
            "code": cand["code"],
            "name": cand["name"],
            "lbc": cand["lbc"],
            "pct": cand["pct"],
            "r3": r3,
            "r10": r10,
            "r30": r30,
            "dist": dist if dist < 900 else None,
            "severe": severe_now,
            "status": status,
            "monitor": monitor,
        }

    items: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(_eval_one, c) for c in candidates[:22]]
        for fut in as_completed(futs):
            try:
                res = fut.result()
                if res:
                    items.append(res)
            except Exception:
                pass

    prio = {"监管中": 0, "严重异动": 1, "临近": 2, "关注": 3, "正常": 4}
    items.sort(key=lambda x: (prio.get(x["status"], 9), x["dist"] if x["dist"] is not None else 999, -x["lbc"]))
    return items


def _compute_factor_families(
    factor_snap: dict[str, Any],
    mom_ic: float,
    liq_spread_board: float | None,
) -> tuple[list[dict[str, Any]], float | None]:
    """基于全市场 500 活跃股实时估值/财报成长/市值/动量/换手截面，实测全部 6 大主流因子家族。"""
    stocks = factor_snap.get("stocks") or []
    report_label = factor_snap.get("report_label") or "最新财报"

    def _quintile_spread(pairs: list[tuple[float, float]], high_minus_low: bool = True) -> tuple[float | None, int]:
        clean = [(x, y) for x, y in pairs if x is not None and y is not None and math.isfinite(x) and math.isfinite(y)]
        n = len(clean)
        if n < 25:
            return None, n
        clean.sort(key=lambda t: t[0])
        k = max(5, n // 5)
        lo_m = float(np.mean([t[1] for t in clean[:k]]))
        hi_m = float(np.mean([t[1] for t in clean[-k:]]))
        sp = (hi_m - lo_m) if high_minus_low else (lo_m - hi_m)
        return round(sp, 2), n

    # 1. 动量因子（20日 + 60日复合动量 Top20% - Bottom20%）
    mom_pairs = []
    for s in stocks:
        r20, r60 = s.get("r20"), s.get("r60")
        if r20 is not None and r60 is not None:
            mom_pairs.append((0.5 * r20 + 0.5 * r60, s["pct"]))
        elif r20 is not None:
            mom_pairs.append((r20, s["pct"]))
    sp_mom, n_mom = _quintile_spread(mom_pairs, high_minus_low=True)

    # 2. 反转因子（近 5 日跌幅最大 20% 减 涨幅最大 20% -> 超跌修复收益）
    rev_pairs = [(s.get("r5"), s["pct"]) for s in stocks if s.get("r5") is not None]
    sp_rev, n_rev = _quintile_spread(rev_pairs, high_minus_low=False)

    # 3. 价值因子（PE(TTM) > 0 且 PB > 0 的横截面 EP+BP 复合排名：低估值 20% 减 高估值 20%）
    val_rows = [
        s for s in stocks
        if s.get("pe") is not None and 0 < s["pe"] < 300 and s.get("pb") is not None and 0 < s["pb"] < 50
    ]
    sp_val, n_val = None, len(val_rows)
    med_pe = round(float(np.median([s["pe"] for s in val_rows])), 1) if val_rows else None
    med_pb = round(float(np.median([s["pb"] for s in val_rows])), 2) if val_rows else None
    if len(val_rows) >= 25:
        ep = np.array([1.0 / s["pe"] for s in val_rows], dtype=float)
        bp = np.array([1.0 / s["pb"] for s in val_rows], dtype=float)
        comp_val = 0.5 * _rankdata(ep) + 0.5 * _rankdata(bp)
        sp_val, n_val = _quintile_spread([(float(comp_val[i]), val_rows[i]["pct"]) for i in range(len(val_rows))], high_minus_low=True)

    # 4. 成长因子（最新季报 营收同比 YSTZ + 归母净利同比 SJLTZ 复合分位：高成长 20% 减 低成长 20%）
    grow_rows = [
        s for s in stocks
        if s.get("rev_yoy") is not None and s.get("net_yoy") is not None
        and -100 <= s["rev_yoy"] <= 1000 and -500 <= s["net_yoy"] <= 2000
    ]
    sp_grow, n_grow = None, len(grow_rows)
    med_rev = round(float(np.median([s["rev_yoy"] for s in grow_rows])), 1) if grow_rows else None
    med_net = round(float(np.median([s["net_yoy"] for s in grow_rows])), 1) if grow_rows else None
    if len(grow_rows) >= 25:
        ry = np.array([s["rev_yoy"] for s in grow_rows], dtype=float)
        ny = np.array([s["net_yoy"] for s in grow_rows], dtype=float)
        comp_g = 0.5 * _rankdata(ry) + 0.5 * _rankdata(ny)
        sp_grow, n_grow = _quintile_spread([(float(comp_g[i]), grow_rows[i]["pct"]) for i in range(len(grow_rows))], high_minus_low=True)

    # 5. 市值因子（总市值 大盘 20% 减 小盘 20%：正=大盘占优，负=小盘占优）
    size_rows = [s for s in stocks if s.get("zsz") is not None and s["zsz"] > 0]
    sp_size, n_size = _quintile_spread([(s["zsz"], s["pct"]) for s in size_rows], high_minus_low=True)
    med_zsz = round(float(np.median([s["zsz"] for s in size_rows])), 0) if size_rows else None

    # 6. 流动性因子（换手率 高换手 20% 减 低换手 20%）
    liq_rows = [s for s in stocks if s.get("hsl") is not None and s["hsl"] > 0]
    sp_liq, n_liq = _quintile_spread([(s["hsl"], s["pct"]) for s in liq_rows], high_minus_low=True)
    if sp_liq is None:
        sp_liq = liq_spread_board

    def _sig(sp: float | None, pos_lbl: str, neg_lbl: str, flat_lbl: str = "风格均衡") -> str:
        if sp is None:
            return "采样中"
        if sp >= 0.25:
            return pos_lbl
        if sp <= -0.25:
            return neg_lbl
        return flat_lbl

    families: list[dict[str, Any]] = []
    for base in FACTOR_FAMILIES:
        k = base.get("key")
        row = dict(base)
        if k == "momentum":
            row["spread"] = sp_mom
            row["sample_n"] = n_mom
            row["signal"] = _sig(sp_mom, "动量走强", "动量回撤")
            row["detail"] = f"近20日动量IC {mom_ic:+.4f} · 样本 {n_mom} 只"
            row["usable"] = sp_mom is not None
        elif k == "reversal":
            row["spread"] = sp_rev
            row["sample_n"] = n_rev
            row["signal"] = _sig(sp_rev, "超跌修复", "强者续强")
            row["detail"] = f"5日弱势20% 减 强势20% · 样本 {n_rev} 只"
            row["usable"] = sp_rev is not None
        elif k == "value":
            row["spread"] = sp_val
            row["sample_n"] = n_val
            row["signal"] = _sig(sp_val, "低估值占优", "高估值占优")
            row["detail"] = (
                f"中位 PE {med_pe} / PB {med_pb} · 样本 {n_val} 只"
                if med_pe is not None and med_pb is not None
                else f"样本 {n_val} 只"
            )
            row["usable"] = sp_val is not None
        elif k == "growth":
            row["spread"] = sp_grow
            row["sample_n"] = n_grow
            row["signal"] = _sig(sp_grow, "高成长占优", "成长承压")
            row["detail"] = (
                f"{report_label} 中位营收 {med_rev:+.1f}% / 净利 {med_net:+.1f}% · 样本 {n_grow} 只"
                if med_rev is not None and med_net is not None
                else f"{report_label} · 样本 {n_grow} 只"
            )
            row["usable"] = sp_grow is not None
        elif k == "size":
            row["spread"] = sp_size
            row["sample_n"] = n_size
            row["signal"] = _sig(sp_size, "大盘占优", "小盘占优")
            row["detail"] = f"中位总市值 {med_zsz:.0f} 亿 · 样本 {n_size} 只" if med_zsz else f"样本 {n_size} 只"
            row["usable"] = sp_size is not None
        elif k == "liquidity":
            row["spread"] = sp_liq
            row["sample_n"] = n_liq
            row["signal"] = _sig(sp_liq, "高换手占优", "低换手防御")
            row["detail"] = f"高换手20% 减 低换手20% · 样本 {n_liq} 只"
            row["usable"] = sp_liq is not None
        families.append(row)

    return families, (liq_spread_board if liq_spread_board is not None else sp_liq)


def _score_constituent_stocks(
    members: list[dict[str, Any]],
    hot_code_set: set[str],
) -> list[dict[str, Any]]:
    """对主线代表板块前若干强势成分股进行动量打分，确保稳定输出最强的 3 只个股。"""
    cands = members[:12]
    if not cands:
        return []

    def _eval_stk(m: dict[str, Any]) -> dict[str, Any]:
        bars = fetch_stock_kline(m["code"], days=30)
        is_hot = m["code"] in hot_code_set
        if len(bars) >= 10:
            closes = np.array([b["close"] for b in bars], dtype=float)
            highs = np.array([b["high"] for b in bars], dtype=float)
            lows = np.array([b["low"] for b in bars], dtype=float)
            vols = np.array([b["vol"] for b in bars], dtype=float)

            r5 = round(float((closes[-1] / closes[-6] - 1.0) * 100.0), 1) if len(closes) >= 6 and closes[-6] > 0 else m["pct"]
            r10 = round(float((closes[-1] / closes[-11] - 1.0) * 100.0), 1) if len(closes) >= 11 and closes[-11] > 0 else r5
            v5 = float(vols[-5:].mean()) if len(vols) >= 5 else float(vols.mean())
            v20 = float(vols[-20:].mean()) if len(vols) >= 20 else float(vols.mean())
            vol_ratio = round(v5 / v20, 2) if v20 > 0 else 1.0

            hi20 = float(highs[-20:].max())
            lo20 = float(lows[-20:].min())
            pos20 = round((float(closes[-1]) - lo20) / (hi20 - lo20), 2) if hi20 > lo20 else 0.5

            ma5 = float(closes[-5:].mean())
            ma10 = float(closes[-10:].mean())
            ma20 = float(closes[-20:].mean()) if len(closes) >= 20 else ma10
            bull = ma5 > ma10 > ma20

            score = round(
                0.045 * r5 + 0.030 * r10 + 0.25 * min(vol_ratio, 5.0) + 0.6 * pos20 + (0.35 if bull else 0.0) + (0.40 if is_hot else 0.0),
                2,
            )
            parts = [
                f"5日{r5:+.1f}%",
                f"10日{r10:+.1f}%",
                f"量比{vol_ratio:.1f}x",
                f"20日位置{int(round(pos20 * 100))}%",
            ]
            if bull:
                parts.append("多头排列")
            if is_hot:
                parts.append("热股榜")
            return {
                "code": m["code"],
                "name": m["name"],
                "pct": m["pct"],
                "r5": r5,
                "r10": r10,
                "vol_ratio": vol_ratio,
                "pos20": pos20,
                "score": score,
                "reason": " · ".join(parts),
            }
        # 若个别次新股或接口短时未返回足够 K 线，仍按当日强势领涨排序兜底
        score = round(0.08 * float(m.get("pct") or 0.0) + (0.40 if is_hot else 0.0), 2)
        parts = [f"今日{float(m.get('pct') or 0.0):+.2f}%", "板块领涨"]
        if is_hot:
            parts.append("热股榜")
        return {
            "code": m["code"],
            "name": m["name"],
            "pct": m["pct"],
            "r5": None,
            "r10": None,
            "vol_ratio": None,
            "pos20": None,
            "score": score,
            "reason": " · ".join(parts),
        }

    scored: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for fut in as_completed([pool.submit(_eval_stk, c) for c in cands]):
            try:
                res = fut.result()
                if res:
                    scored.append(res)
            except Exception:
                pass
    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:3]


def build_radar_payload() -> dict[str, Any]:
    """执行完整热点轮动雷达采集与量化计算，返回与前端完全兼容的 __RADAR__ 字典。"""
    now = datetime.now(TZ)

    # 第一阶段：并发拉取基础快照数据
    with ThreadPoolExecutor(max_workers=6) as pool:
        f_idx = pool.submit(fetch_benchmark_index)
        f_ths_hot = pool.submit(fetch_ths_hot_concepts)
        f_ths_dir = pool.submit(fetch_ths_concept_directory)
        f_ths_stocks = pool.submit(fetch_ths_hot_stocks)
        f_breadth = pool.submit(fetch_market_breadth)
        idx_info = f_idx.result()
        target_date = idx_info.get("date") or now.strftime("%Y-%m-%d")
        f_zt = pool.submit(fetch_zt_snapshot, target_date)
        f_zt_concepts = pool.submit(fetch_ths_zt_concepts, target_date)

        ths_hot = f_ths_hot.result()
        ths_boards = f_ths_dir.result()
        ths_hot_stocks_pack = f_ths_stocks.result()
        breadth_info = f_breadth.result()
        zt_snap = f_zt.result()
        zt_concepts = f_zt_concepts.result()

    zt_date = zt_snap.get("date") or target_date
    hot_stocks = ths_hot_stocks_pack.get("stocks") or []
    all_hot_stocks = ths_hot_stocks_pack.get("all_stocks") or hot_stocks
    hot_code_set = {s["code"] for s in all_hot_stocks}
    zt_by_code = {s["code"]: s for s in (zt_snap.get("stocks") or [])}

    # 第二阶段：并发拉取新闻/热股平台/盘口雷达/批量概念实时行情/500股因子截面/24小时市场热点汇总
    with ThreadPoolExecutor(max_workers=6) as pool:
        f_news = pool.submit(
            fetch_today_news_and_wires,
            zt_date,
            ths_hot,
            all_hot_stocks,
            ths_boards,
            zt_snap.get("stocks") or [],
        )
        f_plats = pool.submit(fetch_platform_hot_stocks, all_hot_stocks)
        f_radar = pool.submit(fetch_intraday_radar, zt_date, hot_code_set | set(zt_by_code.keys()), zt_by_code)
        f_live_q = pool.submit(fetch_live_concept_quotes, ths_hot)
        f_factor_snap = pool.submit(fetch_factor_universe_snapshot)
        f_sum24 = pool.submit(fetch_24h_summary)

        news_pack = f_news.result()
        platforms = f_plats.result()
        intraday_radar = f_radar.result()
        live_quotes = f_live_q.result()
        factor_snap = f_factor_snap.result()
        summary24h = f_sum24.result()

    # 若题材前瞻仅命中 1 天，将 24h 汇总中的未来重磅前瞻事件补充为第二栏前瞻日历
    kpl_days = ((news_pack.get("today") or {}).get("kpl") or {}).get("days") or []
    wl_items = (summary24h.get("watchlist") or []) if isinstance(summary24h, dict) else []
    if len(kpl_days) < 2 and wl_items:
        cal_items = [
            {
                "title": f"{w.get('title', '')}" + (f"（{w.get('meta')}）" if w.get("meta") else ""),
                "heat": None,
                "time": str(w.get("tag") or ""),
            }
            for w in wl_items[:4]
            if w.get("title")
        ]
        if cal_items:
            kpl_days.append({"day": "前瞻 · 未来催化", "items": cal_items})
            news_pack.setdefault("today", {}).setdefault("kpl", {})["days"] = kpl_days

    klines_map = fetch_universe_klines(ths_boards, ths_hot, target_date, live_quotes=live_quotes)

    # -----------------------------------------------------------------------
    # 第三阶段：构建概念宇宙矩阵并计算全量横截面五因子与 40 日动量 IC
    # -----------------------------------------------------------------------
    ths_hot_by_88 = {h["bk88"]: h for h in ths_hot if h.get("bk88")}
    ths_hot_by_norm = {_norm_name(h["name"]): h for h in ths_hot}
    dir_by_88 = {b["bk88"]: b for b in ths_boards if b.get("bk88")}
    dir_by_norm = {_norm_name(b["name"]): b for b in ths_boards}

    universe_items: list[dict[str, Any]] = []
    seen_88: set[str] = set()
    for b in ths_boards:
        bk88 = b["bk88"]
        bars = klines_map.get(bk88)
        if not bars or len(bars) < 25 or bk88 in seen_88:
            continue
        seen_88.add(bk88)
        hot_hit = ths_hot_by_88.get(bk88) or ths_hot_by_norm.get(_norm_name(b["name"]))
        lq_hit = _match_live_quote(hot_hit["name"] if hot_hit else b["name"], live_quotes)
        amt_last = bars[-1].get("amount", 0.0) / 1e8 if bars[-1].get("amount") else None
        pct_k = round((bars[-1]["close"] / bars[-2]["close"] - 1.0) * 100.0, 2) if len(bars) >= 2 and bars[-2]["close"] > 0 else 0.0
        universe_items.append({
            "key": f"ths_{b['ths30']}",
            "ths30": b["ths30"],
            "bk88": bk88,
            "name": hot_hit["name"] if hot_hit else b["name"],
            "pct_live": hot_hit["pct"] if hot_hit else (lq_hit["pct"] if lq_hit and lq_hit.get("pct") is not None else pct_k),
            "amount_yi": round(amt_last, 1) if amt_last else None,
            "turnover": lq_hit.get("turnover") if lq_hit else None,
            "hot_rank": hot_hit.get("hot_rank") if hot_hit else None,
            "tag": hot_hit.get("tag", "") if hot_hit else "",
            "hot_tag": hot_hit.get("hot_tag", "") if hot_hit else "",
            "heat": hot_hit.get("heat", 0.0) if hot_hit else 0.0,
            "bars": bars,
        })

    for h in ths_hot:
        bk88 = h.get("bk88")
        if not bk88 or bk88 in seen_88:
            continue
        bars = klines_map.get(bk88)
        if not bars or len(bars) < 25:
            continue
        seen_88.add(bk88)
        dir_hit = dir_by_88.get(bk88) or dir_by_norm.get(_norm_name(h["name"]))
        amt_last = bars[-1].get("amount", 0.0) / 1e8 if bars[-1].get("amount") else None
        universe_items.append({
            "key": f"ths_{dir_hit['ths30']}" if dir_hit else f"ths_{bk88}",
            "ths30": dir_hit["ths30"] if dir_hit else None,
            "bk88": bk88,
            "name": h["name"],
            "pct_live": h["pct"],
            "amount_yi": round(amt_last, 1) if amt_last else None,
            "turnover": None,
            "hot_rank": h.get("hot_rank"),
            "tag": h.get("tag", ""),
            "hot_tag": h.get("hot_tag", ""),
            "heat": h.get("heat", 0.0),
            "bars": bars,
        })

    if not universe_items:
        return {"meta": {"empty": True, "date": target_date, "generated_at": now.strftime("%Y-%m-%d %H:%M")}}

    # 对齐公共交易日轴
    date_counts: dict[str, int] = {}
    for item in universe_items:
        for b in item["bars"]:
            date_counts[b["date"]] = date_counts.get(b["date"], 0) + 1
    min_req = max(10, int(len(universe_items) * 0.5))
    all_dates = sorted([d for d, c in date_counts.items() if c >= min_req])
    if len(all_dates) < 25:
        all_dates = sorted(date_counts.keys())[-60:]
    date_idx = {d: i for i, d in enumerate(all_dates)}
    T = len(all_dates)
    N = len(universe_items)
    latest_date = all_dates[-1]

    # 填充 (N, T) 矩阵
    O = np.full((N, T), np.nan)
    H = np.full((N, T), np.nan)
    L = np.full((N, T), np.nan)
    C = np.full((N, T), np.nan)
    V = np.full((N, T), np.nan)
    A = np.full((N, T), np.nan)
    for i, item in enumerate(universe_items):
        for b in item["bars"]:
            j = date_idx.get(b["date"])
            if j is not None:
                O[i, j] = b["open"]
                H[i, j] = b["high"]
                L[i, j] = b["low"]
                C[i, j] = b["close"]
                V[i, j] = b["vol"]
                A[i, j] = b.get("amount", 0.0)

    # 计算关键词热度（题材关键字占 5%）
    kw_map = _compute_kw_heat(
        [u["name"] for u in universe_items],
        news_pack.get("items") or [],
        all_hot_stocks,
        ((news_pack.get("today") or {}).get("ths") or {}).get("events") or [],
    )
    kw_vec = np.array([kw_map.get(u["name"], 0.0) for u in universe_items], dtype=float)
    z_kw_today = _zscore_clip(kw_vec)

    # 逐日计算 5 因子与综合评分矩阵 (N, T) 和横截面排名矩阵 (N, T)
    w_r5 = SCORE_WEIGHTS[0]["weight"] / 100.0
    w_r10 = SCORE_WEIGHTS[1]["weight"] / 100.0
    w_vol = SCORE_WEIGHTS[2]["weight"] / 100.0
    w_amp = SCORE_WEIGHTS[3]["weight"] / 100.0
    w_kw = SCORE_WEIGHTS[4]["weight"] / 100.0

    R1 = np.full((N, T), np.nan)
    R5 = np.full((N, T), np.nan)
    R10 = np.full((N, T), np.nan)
    VOLR = np.full((N, T), np.nan)
    AMPV = np.full((N, T), np.nan)
    SCORE = np.full((N, T), np.nan)
    RANK = np.full((N, T), np.nan)

    for t in range(1, T):
        with np.errstate(divide="ignore", invalid="ignore"):
            R1[:, t] = (C[:, t] / C[:, t - 1] - 1.0) * 100.0
    for t in range(5, T):
        with np.errstate(divide="ignore", invalid="ignore"):
            R5[:, t] = (C[:, t] / C[:, t - 5] - 1.0) * 100.0
    for t in range(10, T):
        with np.errstate(divide="ignore", invalid="ignore"):
            R10[:, t] = (C[:, t] / C[:, t - 10] - 1.0) * 100.0

    for t in range(20, T):
        v5 = np.nanmean(V[:, t - 4 : t + 1], axis=1)
        v20 = np.nanmean(V[:, t - 19 : t + 1], axis=1)
        with np.errstate(divide="ignore", invalid="ignore"):
            VOLR[:, t] = np.where(v20 > 0, v5 / v20, np.nan)
            amp_5 = np.nanmean((H[:, t - 4 : t + 1] - L[:, t - 4 : t + 1]) / np.where(C[:, t - 5 : t] > 0, C[:, t - 5 : t], np.nan) * 100.0, axis=1)
            AMPV[:, t] = amp_5

        zr5 = _zscore_clip(R5[:, t])
        zr10 = _zscore_clip(R10[:, t])
        zvol = _zscore_clip(VOLR[:, t])
        zamp = _zscore_clip(AMPV[:, t])
        zkw = z_kw_today if t == T - 1 else np.zeros(N, dtype=float)

        # 只要核心 5 日动量有效，缺失的次级因子按横截面均值 0 处理，避免因单日量能缺口丢失板块
        has_core = np.isfinite(zr5)
        comp = np.where(
            has_core,
            w_r5 * np.nan_to_num(zr5, nan=0.0)
            + w_r10 * np.nan_to_num(zr10, nan=0.0)
            + w_vol * np.nan_to_num(zvol, nan=0.0)
            + w_amp * np.nan_to_num(zamp, nan=0.0)
            + w_kw * np.nan_to_num(zkw, nan=0.0),
            np.nan,
        )
        SCORE[:, t] = comp
        valid = np.where(np.isfinite(comp))[0]
        if len(valid) > 0:
            order = valid[np.argsort(-comp[valid])]
            for rk, idx_i in enumerate(order, 1):
                RANK[idx_i, t] = rk

    # 动量 IC 序列（过去 40 个交易日：t日 R5 与 t+1日 R1 的横截面 Spearman 相关）
    ic_series: list[dict[str, Any]] = []
    start_ic = max(6, T - 41)
    for t in range(start_ic, T - 1):
        ic_v = _spearman_corr(R5[:, t], R1[:, t + 1])
        if ic_v is not None:
            ic_series.append({"date": all_dates[t][5:], "ic": round(ic_v, 4)})
    ic_vals_20 = [x["ic"] for x in ic_series[-20:]]
    mom_ic = round(float(np.mean(ic_vals_20)), 4) if ic_vals_20 else 0.0
    if mom_ic > 0.03:
        regime_label = "动量占优"
    elif mom_ic < -0.03:
        regime_label = "反转占优"
    else:
        regime_label = "多空均衡"

    # 流动性分层（优先按今日换手率最高 20% 减 最低 20%，缺失时按成交额分层）
    liq_pairs = [
        (u["turnover"], u["pct_live"])
        for u in universe_items
        if u.get("turnover") is not None and u.get("turnover", 0) > 0 and u.get("pct_live") is not None
    ]
    if len(liq_pairs) < 25:
        liq_pairs = [
            (u["amount_yi"], u["pct_live"])
            for u in universe_items
            if u.get("amount_yi") is not None and u.get("amount_yi", 0) > 0 and u.get("pct_live") is not None
        ]
    liq_spread = None
    if len(liq_pairs) >= 25:
        liq_pairs.sort(key=lambda x: x[0])
        k20 = max(5, len(liq_pairs) // 5)
        lo_avg = float(np.mean([p[1] for p in liq_pairs[:k20]]))
        hi_avg = float(np.mean([p[1] for p in liq_pairs[-k20:]]))
        liq_spread = round(hi_avg - lo_avg, 2)

    # 统计每个板块今日指标与形态
    zt_concept_count: dict[str, int] = {}
    for c in (zt_concepts.get("items") or []):
        zt_concept_count[_norm_name(c["name"])] = c["count"]

    board_rows: list[dict[str, Any]] = []
    form_dist: dict[str, int] = {}
    active_cnt = 0
    fading_cnt = 0

    t_now = T - 1
    t_prev = T - 2 if T >= 2 else T - 1
    win20_start = max(0, T - 20)

    for i, u in enumerate(universe_items):
        sc_now = SCORE[i, t_now]
        rk_now = RANK[i, t_now]
        if not np.isfinite(sc_now) or not np.isfinite(rk_now):
            continue
        rk_i = int(rk_now)
        rk_prev = int(RANK[i, t_prev]) if np.isfinite(RANK[i, t_prev]) else None

        # 连续进前 25 天数
        streak = 0
        for tt in range(t_now, max(-1, t_now - 15), -1):
            if np.isfinite(RANK[i, tt]) and RANK[i, tt] <= 25:
                streak += 1
            else:
                break

        recent5_ranks = [int(RANK[i, tt]) for tt in range(max(0, t_now - 5), t_now) if np.isfinite(RANK[i, tt])]
        min_rk_5 = min(recent5_ranks) if recent5_ranks else 999

        # 近 20 日位置 & 近 10 日线性斜率（归一化日均%）
        c_slice = C[i, max(0, T - 20) : T]
        h_slice = H[i, max(0, T - 20) : T]
        l_slice = L[i, max(0, T - 20) : T]
        hi20 = float(np.nanmax(h_slice)) if np.any(np.isfinite(h_slice)) else float(C[i, t_now])
        lo20 = float(np.nanmin(l_slice)) if np.any(np.isfinite(l_slice)) else float(C[i, t_now])
        pos20 = round((float(C[i, t_now]) - lo20) / (hi20 - lo20), 2) if hi20 > lo20 else 0.5

        c10 = C[i, max(0, T - 10) : T]
        c10_ok = c10[np.isfinite(c10)]
        if len(c10_ok) >= 5 and c10_ok[0] > 0:
            norm_y = (c10_ok / c10_ok[0] - 1.0) * 100.0
            xs = np.arange(len(norm_y), dtype=float)
            slope10 = round(float(np.polyfit(xs, norm_y, 1)[0]), 2)
        else:
            slope10 = 0.0

        r5_v = round(float(R5[i, t_now]), 2) if np.isfinite(R5[i, t_now]) else 0.0
        r10_v = round(float(R10[i, t_now]), 2) if np.isfinite(R10[i, t_now]) else 0.0
        vr_v = round(float(VOLR[i, t_now]), 2) if np.isfinite(VOLR[i, t_now]) else 1.0
        pct_v = round(float(R1[i, t_now]), 2) if np.isfinite(R1[i, t_now]) else u["pct_live"]

        form = _classify_form(r5_v, pos20, vr_v, slope10)
        form_dist[form] = form_dist.get(form, 0) + 1
        status = _classify_status(rk_i, rk_prev, streak, min_rk_5)
        if status in ("发酵", "持续"):
            active_cnt += 1
        elif status == "退潮":
            fading_cnt += 1

        # 20日排名与综合分序列
        rks_20 = [int(RANK[i, tt]) if np.isfinite(RANK[i, tt]) else None for tt in range(win20_start, T)]
        scs_20 = [round(float(SCORE[i, tt]), 2) if np.isfinite(SCORE[i, tt]) else None for tt in range(win20_start, T)]
        valid_rks = [x for x in rks_20 if x is not None]
        valid_scs = [x for x in scs_20 if x is not None]

        # 30日 K 线 [o, h, l, c]
        kline_30 = [
            [round(b["open"], 2), round(b["high"], 2), round(b["low"], 2), round(b["close"], 2)]
            for b in u["bars"][-30:]
        ]

        # 匹配涨停数
        zt_cnt = zt_concept_count.get(_norm_name(u["name"]), 0)
        if zt_cnt == 0 and u.get("tag"):
            m_zt = re.search(r"(\d+)\s*家涨停", u["tag"])
            if m_zt:
                zt_cnt = int(m_zt.group(1))

        board_rows.append({
            "code": u["key"],
            "ths30": u.get("ths30"),
            "name": u["name"],
            "kind": "concept",
            "pct": pct_v,
            "rank": rk_i,
            "rank_prev": rk_prev,
            "score": round(float(sc_now), 2),
            "streak": streak,
            "status": status,
            "r5": r5_v,
            "r10": r10_v,
            "kw_heat": round(float(kw_map.get(u["name"], 0.0)), 2),
            "amount_yi": u.get("amount_yi"),
            "form": form,
            "pos20": pos20,
            "vol_ratio": vr_v,
            "slope10": slope10,
            "n_boards": N,
            "hot_rank": u.get("hot_rank"),
            "tag": u.get("tag", ""),
            "hot_tag": u.get("hot_tag", ""),
            "heat": u.get("heat", 0.0),
            "zt_count": zt_cnt,
            "ranks_20": rks_20,
            "scores_20": scs_20,
            "avg_rank": round(float(np.mean(valid_rks)), 1) if valid_rks else None,
            "avg_score": round(float(np.mean(valid_scs)), 2) if valid_scs else None,
            "days_top": sum(1 for x in valid_rks if x <= 10),
            "kline_30": kline_30,
        })

    board_rows.sort(key=lambda x: x["rank"])
    top10_avg_score = round(float(np.mean([b["score"] for b in board_rows[:10]])), 2) if board_rows else None

    # 筛选同花顺热门概念集合（若不足 8 个则由量化前排补齐）
    hot_boards = [b for b in board_rows if b.get("hot_rank") is not None]
    hot_boards.sort(key=lambda x: -x["score"])
    if len(hot_boards) < 8:
        used = {b["code"] for b in hot_boards}
        for b in board_rows:
            if b["code"] not in used:
                hot_boards.append(b)
                used.add(b["code"])
            if len(hot_boards) >= 8:
                break
    theme_boards = hot_boards[:8]

    # Top 5 轮动走势（按 20 日平均综合分排序） & Top 8 热度日历（按 20 日均排名排序）
    hot_pool_rot = [b for b in board_rows if b.get("hot_rank") is not None] or board_rows[:12]
    trend_top5 = sorted(hot_pool_rot, key=lambda x: -(x["avg_score"] if x["avg_score"] is not None else -99))[:5]
    heatmap_top8 = sorted(hot_pool_rot, key=lambda x: (x["avg_rank"] if x["avg_rank"] is not None else 999))[:8]

    # -----------------------------------------------------------------------
    # 第四阶段：并发拉取主线板块成分股、20日涨停及跌超5%历史、异动监控个股 K 线
    # -----------------------------------------------------------------------
    need_members_codes = {
        b["ths30"] for b in (theme_boards + trend_top5) if b.get("ths30")
    }
    sample_codes_for_dn5 = [s["code"] for s in (factor_snap.get("stocks") or [])[:120]]

    members_map: dict[str, list[dict[str, Any]]] = {}
    with ThreadPoolExecutor(max_workers=10) as pool:
        f_zt_hist = pool.submit(
            fetch_zt_history,
            all_dates,
            zt_snap["total"],
            breadth_info.get("down5"),
            zt_date,
            sample_codes_for_dn5,
            int(breadth_info.get("total") or 5580),
        )
        f_anom = pool.submit(_build_anomaly_items, all_hot_stocks, zt_snap.get("stocks") or [])
        mem_futs = {pool.submit(fetch_ths_board_constituents, c, 12): c for c in need_members_codes}
        for fut, code in mem_futs.items():
            try:
                members_map[code] = fut.result()
            except Exception:
                members_map[code] = []

        zt_trend = f_zt_hist.result()
        anomaly_items = f_anom.result()

    # 为预判 Top 3 主线并发打分选股
    pred_boards = theme_boards[:3]
    pred_stocks_map: dict[str, list[dict[str, Any]]] = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        pfuts = {}
        for pb in pred_boards:
            mems = members_map.get(pb.get("ths30") or "", [])
            pfuts[pool.submit(_score_constituent_stocks, mems, hot_code_set)] = pb["code"]
        for fut, bcode in pfuts.items():
            try:
                pred_stocks_map[bcode] = fut.result()
            except Exception:
                pred_stocks_map[bcode] = []

    # 计算昨日涨停数与 5 日均值
    zt_counts_valid = [x["count"] for x in zt_trend if x.get("count") is not None]
    limit_up_prev = zt_counts_valid[-2] if len(zt_counts_valid) >= 2 else None
    limit_up_ma5 = round(float(np.mean(zt_counts_valid[-5:])), 1) if zt_counts_valid else None

    # 组装 themes
    themes_out = []
    for b in theme_boards:
        mems = members_map.get(b.get("ths30") or "", [])
        top3 = [{"code": s["code"], "name": s["name"], "pct": s["pct"]} for s in mems[:3]]
        themes_out.append({
            "code": b["code"],
            "name": b["name"],
            "hot_rank": b["hot_rank"],
            "pct": b["pct"],
            "score": b["score"],
            "amount_yi": b["amount_yi"],
            "form": b["form"],
            "status": b["status"],
            "kw_heat": b["kw_heat"],
            "streak": b["streak"],
            "tag": b["tag"],
            "hot_tag": b["hot_tag"],
            "heat": b["heat"],
            "zt_count": b["zt_count"],
            "top3": top3,
        })

    # 组装 table (Top 15) & forms (Top 15)
    table_out = []
    forms_out = []
    for idx_b, b in enumerate(board_rows[:15], 1):
        table_out.append({
            "code": b["code"],
            "name": b["name"],
            "kind": "concept",
            "pct": b["pct"],
            "rank": b["rank"],
            "rank_prev": b["rank_prev"],
            "score": b["score"],
            "streak": b["streak"],
            "status": b["status"],
            "r5": b["r5"],
            "r10": b["r10"],
            "kw_heat": b["kw_heat"],
            "amount_yi": b["amount_yi"],
            "form": b["form"],
            "pos20": b["pos20"],
            "vol_ratio": b["vol_ratio"],
            "slope10": b["slope10"],
            "n_boards": N,
        })
        forms_out.append({
            "code": b["code"],
            "name": b["name"],
            "form": b["form"],
            "pct": b["pct"],
            "score": b["score"],
            "rank": b["rank"],
            "seq": idx_b,
            "r5": b["r5"],
            "pos20": b["pos20"],
            "vol_ratio": b["vol_ratio"],
            "slope10": b["slope10"],
            "status": b["status"],
            "kline": b["kline_30"],
        })

    # 组装 movers（今日排名上升前 5 · 下滑前 3）
    diffs = []
    for b in board_rows:
        if b["rank_prev"] is not None:
            d = b["rank_prev"] - b["rank"]
            diffs.append({
                "name": b["name"],
                "rank": b["rank"],
                "diff": d,
                "pct": b["pct"],
                "form": b["form"],
            })
    movers_up = sorted([x for x in diffs if x["diff"] > 0], key=lambda x: -x["diff"])[:5]
    movers_dn = sorted([x for x in diffs if x["diff"] < 0], key=lambda x: x["diff"])[:3]

    # 组装 hot_trend & heatmap
    dates_20_lbl = [d[5:] for d in all_dates[win20_start:T]]
    hot_trend_boards = []
    for b in trend_top5:
        mems = members_map.get(b.get("ths30") or "", [])
        hot_trend_boards.append({
            "code": b["code"],
            "name": b["name"],
            "hot_rank": b["hot_rank"],
            "tag": b["tag"],
            "hot_tag": b["hot_tag"],
            "heat": b["heat"],
            "ranks": b["ranks_20"],
            "scores": b["scores_20"],
            "rank_now": b["rank"],
            "score_now": b["score"],
            "pct": b["pct"],
            "r5": b["r5"],
            "r10": b["r10"],
            "form": b["form"],
            "status": b["status"],
            "avg_rank": b["avg_rank"],
            "avg_score": b["avg_score"],
            "days_top": b["days_top"],
            "top3": [{"code": s["code"], "name": s["name"], "pct": s["pct"]} for s in mems[:3]],
        })

    heatmap_boards = [
        {
            "code": b["code"],
            "name": b["name"],
            "hot_rank": b["hot_rank"],
            "ranks": b["ranks_20"],
            "avg_rank": b["avg_rank"],
        }
        for b in heatmap_top8
    ]

    # 组装 prediction (Top 3)
    predictions_out = []
    for b in pred_boards:
        mems = members_map.get(b.get("ths30") or "", [])
        hot_in_board = sum(1 for m in mems if m["code"] in hot_code_set)
        predictions_out.append({
            "family": b["name"],
            "board": b["name"],
            "board_code": b["code"],
            "pct": b["pct"],
            "score": b["score"],
            "form": b["form"],
            "kw_heat": b["kw_heat"],
            "hot_count": hot_in_board,
            "zt_count": b["zt_count"],
            "stocks": pred_stocks_map.get(b["code"]) or [],
        })

    # 计算全市场 6 大主流因子家族（含价值 PE/PB、成长营收/净利同比、市值总市值/流通市值实测收益差）
    live_families, final_liq_spread = _compute_factor_families(factor_snap, mom_ic, liq_spread)

    payload: dict[str, Any] = {
        "meta": {
            "date": latest_date,
            "zt_date": zt_date,
            "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "generated_ts": int(now.timestamp()),
            "refresh_interval_sec": 180,
            "universe": N,
            "index": idx_info,
        },
        "overview": {
            "limit_up": zt_snap["total"],
            "limit_up_prev": limit_up_prev,
            "limit_up_ma5": limit_up_ma5,
            "max_lbc": zt_snap["max_lbc"],
            "broken_rate": zt_snap["broken_rate"],
            "breadth": breadth_info.get("breadth"),
            "median_pct": breadth_info.get("median_pct"),
            "top_score": top10_avg_score,
            "regime": regime_label,
            "mom_ic": mom_ic,
            "active": active_cnt,
            "fading": fading_cnt,
        },
        "themes": themes_out,
        "table": table_out,
        "rotation": {
            "hot_trend": {"dates": dates_20_lbl, "boards": hot_trend_boards},
            "heatmap": {"dates": dates_20_lbl, "boards": heatmap_boards},
            "forms": forms_out,
            "form_dist": form_dist,
            "movers": {"up": movers_up, "down": movers_dn},
        },
        "prediction": predictions_out,
        "zt": {
            "date": zt_date,
            "levels": zt_snap["levels"],
            "total": zt_snap["total"],
            "trend": [{"date": x["date"], "count": x["count"], "down5": x["down5"]} for x in zt_trend],
            "concepts": zt_concepts,
        },
        "anomaly": {
            "date": zt_date,
            "radar_date": zt_date,
            "items": anomaly_items,
            "radar": intraday_radar,
            "fetched_at": now.isoformat(),
        },
        "hot": {
            "stocks": hot_stocks,
            "tags": ths_hot_stocks_pack.get("tags") or [],
        },
        "news": {
            "platforms": platforms,
            "today": news_pack.get("today") or {},
            "items": news_pack.get("items") or [],
        },
        "factors": {
            "library": FACTOR_LIBRARY,
            "alpha158": ALPHA158_COMPOSITION,
            "families": live_families,
            "weights": [{"name": w["name"], "weight": w["weight"]} for w in SCORE_WEIGHTS],
            "regime": {
                "label": regime_label,
                "mom_ic": mom_ic,
                "ic_series": ic_series,
                "liq_spread": final_liq_spread,
            },
        },
        "summary24h": summary24h,
    }

    # 持久化最新快照到本地 data/radar_latest.json
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "radar_latest.json").write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    return payload
