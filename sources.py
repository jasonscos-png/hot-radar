# -*- coding: utf-8 -*-
"""热点轮动雷达 · 多源公开行情与舆情采集层（全免费公开接口 · 零付费 Key）

架构完全对齐原版「热点轮动雷达」，彻底规避高并发限流：
- 概念板块全宇宙（~330–360 纯同花顺概念）：q.10jqka.com.cn/gn/ + d.10jqka.com.cn/v4/line/bk_{88xxxx}/01/last.js
- 同花顺热门概念榜、热股小时榜、今日热门话题、涨停概念分布、7x24 快讯
- 概念板块领涨成分股：q.10jqka.com.cn/gn/detail/code/{30xxxx}/
- 沪深300基准指数、全 A 股赚钱广度/中位涨跌/跌超5%家数（腾讯行情二分定位，~12 次请求 < 1s）、个股日 K 线
- 东方财富涨停池 / 炸板池 / 20 日涨停历史 / 盘口异动雷达 / 人气榜
- 华尔街见闻海外财经 & A 股快讯、新浪美股活跃大盘股热榜
"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import requests

from config import (
    DATA_DIR,
    EM_CHANGE_TYPES,
    EXCLUDED_BOARD_KEYWORDS,
    HTTP_HEADERS,
    HTTP_TIMEOUT,
    KLINE_LOOKBACK_DAYS,
    TZ,
)


def _session(referer: str | None = None) -> requests.Session:
    s = requests.Session()
    s.headers.update(HTTP_HEADERS)
    if referer:
        s.headers["Referer"] = referer
    return s


def _get_json(
    sess: requests.Session,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = HTTP_TIMEOUT,
    retries: int = 2,
) -> dict[str, Any] | list[Any] | None:
    for attempt in range(retries):
        try:
            r = sess.get(url, params=params, headers=headers, timeout=timeout)
            if r.status_code == 200:
                return r.json()
        except Exception:
            if attempt < retries - 1:
                time.sleep(0.3 * (attempt + 1))
    return None


def _safe_float(v: Any, default: float | None = None) -> float | None:
    if v is None or v == "" or v == "-":
        return default
    try:
        f = float(v)
        return default if f != f else f
    except Exception:
        return default


def _is_pure_concept(name: str) -> bool:
    if not name:
        return False
    for kw in EXCLUDED_BOARD_KEYWORDS:
        if kw in name:
            return False
    return True


def _norm_name(name: str) -> str:
    return re.sub(r"(概念|板块|题材|\([^)]*\)|（[^）]*）|\s+)", "", name or "").strip().lower()


def _mkt_prefix(code: str) -> str:
    c = str(code).strip()
    if c.startswith(("6", "9")):
        return "sh"
    if c.startswith(("4", "8", "92")):
        return "bj"
    return "sz"


# ---------------------------------------------------------------------------
# 1. 大盘基准指数（沪深300）
# ---------------------------------------------------------------------------
def fetch_benchmark_index() -> dict[str, Any]:
    sess = _session()
    try:
        r = sess.get("https://qt.gtimg.cn/q=sh000300", timeout=HTTP_TIMEOUT)
        r.encoding = "gbk"
        m = re.search(r'"([^"]+)"', r.text)
        if m:
            parts = m.group(1).split("~")
            if len(parts) > 33:
                dt_raw = parts[30][:8] if len(parts[30]) >= 8 else ""
                dt_str = f"{dt_raw[:4]}-{dt_raw[4:6]}-{dt_raw[6:8]}" if len(dt_raw) == 8 else datetime.now(TZ).strftime("%Y-%m-%d")
                return {
                    "date": dt_str,
                    "name": "沪深300",
                    "close": round(float(parts[3]), 2),
                    "pct": round(float(parts[32]), 2),
                }
    except Exception:
        pass
    return {"date": datetime.now(TZ).strftime("%Y-%m-%d"), "name": "沪深300", "close": None, "pct": None}


# ---------------------------------------------------------------------------
# 2. 同花顺热门概念榜 & 同花顺概念全宇宙（~330+ 纯概念题材）
# ---------------------------------------------------------------------------
def fetch_ths_hot_concepts() -> list[dict[str, Any]]:
    sess = _session("https://eq.10jqka.com.cn/")
    data = _get_json(
        sess,
        "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/plate",
        params={"type": "concept"},
    )
    out: list[dict[str, Any]] = []
    plist = ((data or {}).get("data") or {}).get("plate_list") if isinstance(data, dict) else None
    if not isinstance(plist, list):
        return out
    for idx, item in enumerate(plist, 1):
        code88 = str(item.get("code") or "").strip()
        name = str(item.get("name") or "").strip()
        if not name or not _is_pure_concept(name):
            continue
        out.append({
            "bk88": code88,
            "name": name,
            "hot_rank": int(item.get("order") or idx),
            "pct": round(_safe_float(item.get("rise_and_fall"), 0.0) or 0.0, 2),
            "tag": str(item.get("tag") or "").strip(),
            "hot_tag": str(item.get("hot_tag") or "").strip(),
            "heat": _safe_float(item.get("rate"), 0.0) or 0.0,
        })
    return out


def fetch_ths_concept_directory(cache_path: Path | None = None) -> list[dict[str, Any]]:
    """拉取同花顺全部概念板块目录（30xxxx -> 88xxxx），静态映射持久化缓存于 data/ths_board_map.json。"""
    map_file = cache_path or (DATA_DIR / "ths_board_map.json")
    saved_map: dict[str, dict[str, str]] = {}
    if map_file.exists():
        try:
            saved_map = json.loads(map_file.read_text(encoding="utf-8"))
        except Exception:
            saved_map = {}

    sess = _session("https://q.10jqka.com.cn/")
    dir_pairs: dict[str, str] = {}
    try:
        r = sess.get("https://q.10jqka.com.cn/gn/", timeout=HTTP_TIMEOUT)
        r.encoding = "gbk"
        for c30, nm in re.findall(r'gn/detail/code/(\d+)/["\'][^>]*>([^<]+)<', r.text):
            name = nm.strip()
            if c30 and name and _is_pure_concept(name):
                dir_pairs[c30] = name
    except Exception:
        pass

    # 若页面暂时不可达，使用本地持久化目录
    if not dir_pairs and saved_map:
        for c30, info in saved_map.items():
            if _is_pure_concept(info.get("name", "")):
                dir_pairs[c30] = info["name"]

    # 对缺失 88xxxx 索引代码的板块并发查询一次（仅首次需要，之后永久命中缓存）
    missing_30 = [c30 for c30 in dir_pairs if not (saved_map.get(c30) or {}).get("bk88")]
    if missing_30:
        def _resolve_88(c30: str) -> tuple[str, str | None]:
            s = _session("https://q.10jqka.com.cn/gn/")
            for attempt in range(2):
                try:
                    rr = s.get(f"https://q.10jqka.com.cn/gn/detail/code/{c30}/", timeout=8)
                    if rr.status_code == 200:
                        m = re.search(r'\b(88\d{4})\b', rr.text)
                        if m:
                            return c30, m.group(1)
                except Exception:
                    if attempt == 0:
                        time.sleep(0.25)
            return c30, None

        with ThreadPoolExecutor(max_workers=12) as pool:
            for c30, bk88 in pool.map(_resolve_88, missing_30):
                if bk88:
                    saved_map[c30] = {"name": dir_pairs[c30], "bk88": bk88}

        try:
            map_file.parent.mkdir(parents=True, exist_ok=True)
            map_file.write_text(json.dumps(saved_map, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    boards: list[dict[str, Any]] = []
    for c30, name in dir_pairs.items():
        info = saved_map.get(c30) or {}
        bk88 = info.get("bk88")
        if bk88:
            boards.append({"ths30": c30, "bk88": bk88, "name": name})
    return boards


def _parse_ths_kline_text(text: str, limit: int = KLINE_LOOKBACK_DAYS) -> list[dict[str, Any]]:
    m = re.search(r'"data"\s*:\s*"([^"]+)"', text)
    if not m:
        return []
    raw_rows = [x for x in m.group(1).split(";") if x]
    bars: list[dict[str, Any]] = []
    for row in raw_rows[-limit:]:
        parts = row.split(",")
        if len(parts) < 7:
            continue
        dt_s = parts[0].strip()
        if len(dt_s) != 8:
            continue
        dt = f"{dt_s[:4]}-{dt_s[4:6]}-{dt_s[6:8]}"
        o = _safe_float(parts[1])
        h = _safe_float(parts[2])
        l = _safe_float(parts[3])
        c = _safe_float(parts[4])
        v = _safe_float(parts[5], 0.0) or 0.0
        amt = _safe_float(parts[6], 0.0) or 0.0
        if None in (o, h, l, c) or c <= 0:
            continue
        bars.append({"date": dt, "open": o, "high": h, "low": l, "close": c, "vol": v, "amount": amt})
    return bars


def fetch_ths_board_kline(bk88: str, sess: requests.Session | None = None, limit: int = KLINE_LOOKBACK_DAYS) -> list[dict[str, Any]]:
    s = sess or _session("https://q.10jqka.com.cn/")
    url = f"https://d.10jqka.com.cn/v4/line/bk_{bk88}/01/last.js"
    for attempt in range(2):
        try:
            r = s.get(url, headers={"Referer": "https://q.10jqka.com.cn/"}, timeout=HTTP_TIMEOUT)
            if r.status_code == 200 and '"data"' in r.text:
                bars = _parse_ths_kline_text(r.text, limit=limit)
                if bars:
                    return bars
        except Exception:
            if attempt == 0:
                time.sleep(0.25)
    return []


def fetch_live_concept_quotes(ths_hot: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """每 3 分钟极速批量拉取全市场概念板块实时行情（约 1.8 秒，仅 ~7 次请求，不触发单板块 K 线限流）。

    三源融合兜底：
      1. 东方财富概念全集（push2 / push2delay 直连 6 页，576 个概念含实时 OHLC/涨跌幅/成交额/换手率）
      2. 新浪概念板块实时快照（172 个概念，0.5 秒兜底补全）
      3. 同花顺热门概念榜 Top 20（精确覆盖热门概念涨跌幅）
    返回 key 为规范化板块名 `_norm_name(name)` 的实时字典。
    """
    quotes: dict[str, dict[str, Any]] = {}

    # 1. 东方财富概念板块实时列表（顺序 6 页 + Connection: close，直连优先避免本地代理断连）
    for pn in range(1, 7):
        got = False
        for host in ("push2.eastmoney.com", "push2delay.eastmoney.com"):
            for te in (False, True):
                s = requests.Session()
                s.trust_env = te
                try:
                    r = s.get(
                        f"https://{host}/api/qt/clist/get",
                        params={
                            "pn": pn,
                            "pz": 100,
                            "po": 1,
                            "np": 1,
                            "fltt": 2,
                            "invt": 2,
                            "fid": "f6",
                            "fs": "m:90+t:3+f:!50",
                            "fields": "f12,f14,f2,f3,f5,f6,f8,f15,f16,f17,f18",
                        },
                        headers={**HTTP_HEADERS, "Connection": "close", "Referer": "https://quote.eastmoney.com/"},
                        timeout=6,
                    )
                    if r.status_code == 200:
                        diff = ((r.json() or {}).get("data") or {}).get("diff") or []
                        for row in diff:
                            nm = str(row.get("f14") or "").strip()
                            pct_v = _safe_float(row.get("f3"))
                            if not nm or pct_v is None:
                                continue
                            nn = _norm_name(nm)
                            quotes[nn] = {
                                "name": nm,
                                "pct": round(pct_v, 2),
                                "open": _safe_float(row.get("f17")),
                                "high": _safe_float(row.get("f15")),
                                "low": _safe_float(row.get("f16")),
                                "close": _safe_float(row.get("f2")),
                                "prev": _safe_float(row.get("f18")),
                                "vol": _safe_float(row.get("f5"), 0.0) or 0.0,
                                "amount": _safe_float(row.get("f6"), 0.0) or 0.0,
                                "turnover": _safe_float(row.get("f8")),
                            }
                        got = True
                        if len(diff) < 100:
                            pn = 99
                        break
                except Exception:
                    continue
            if got:
                break
        if pn >= 99:
            break

    # 2. 新浪概念板块实时快照（补充任何未命中的概念）
    try:
        s = requests.Session()
        s.trust_env = False
        r = s.get(
            "https://money.finance.sina.com.cn/q/view/newFLJK.php",
            params={"param": "class"},
            headers={**HTTP_HEADERS, "Connection": "close", "Referer": "https://finance.sina.com.cn/"},
            timeout=6,
        )
        r.encoding = "gbk"
        m = re.search(r"=\s*(\{.*\})", r.text, re.S)
        if m:
            for val in (json.loads(m.group(1)) or {}).values():
                parts = str(val).split(",")
                if len(parts) < 8:
                    continue
                nm = parts[1].strip()
                pct_v = _safe_float(parts[5])
                if not nm or pct_v is None:
                    continue
                nn = _norm_name(nm)
                if nn not in quotes:
                    quotes[nn] = {
                        "name": nm,
                        "pct": round(pct_v, 2),
                        "open": None,
                        "high": None,
                        "low": None,
                        "close": None,
                        "prev": None,
                        "vol": _safe_float(parts[6], 0.0) or 0.0,
                        "amount": _safe_float(parts[7], 0.0) or 0.0,
                        "turnover": None,
                    }
    except Exception:
        pass

    # 3. 同花顺热门概念 Top 20 实时涨跌幅精确覆盖
    for h in ths_hot:
        nn = _norm_name(h.get("name", ""))
        if not nn:
            continue
        if nn in quotes:
            quotes[nn]["pct"] = h["pct"]
        else:
            quotes[nn] = {
                "name": h["name"],
                "pct": h["pct"],
                "open": None,
                "high": None,
                "low": None,
                "close": None,
                "prev": None,
                "vol": 0.0,
                "amount": 0.0,
                "turnover": None,
            }
    return quotes


def _match_live_quote(name: str, live_quotes: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    nn = _norm_name(name)
    if not nn:
        return None
    if nn in live_quotes:
        return live_quotes[nn]
    if len(nn) >= 2:
        for k, v in live_quotes.items():
            if len(k) >= 2 and (nn in k or k in nn):
                return v
    return None


def _upsert_today_bar(
    bars: list[dict[str, Any]],
    target_date: str,
    live_q: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """将今日实时概念快照增量合入历史日 K 线（支持盘中每 3 分钟实时滚动更新，且不触发历史 K 线限流）。"""
    if not bars or not live_q or live_q.get("pct") is None:
        return bars

    out = [dict(b) for b in bars]
    if out[-1]["date"] == target_date:
        if len(out) < 2:
            return out
        prev_bar = out[-2]
        out.pop()
    elif out[-1]["date"] > target_date:
        return out
    else:
        prev_bar = out[-1]

    prev_close = float(prev_bar["close"])
    if prev_close <= 0:
        return bars

    pct = float(live_q["pct"])
    new_close = round(prev_close * (1.0 + pct / 100.0), 3)

    em_prev = live_q.get("prev")
    if em_prev and em_prev > 0 and live_q.get("open") and live_q.get("high") and live_q.get("low"):
        new_open = round(prev_close * (float(live_q["open"]) / float(em_prev)), 3)
        new_high = round(prev_close * (float(live_q["high"]) / float(em_prev)), 3)
        new_low = round(prev_close * (float(live_q["low"]) / float(em_prev)), 3)
        new_high = max(new_high, new_open, new_close)
        new_low = min(new_low, new_open, new_close)
    else:
        new_open = round(prev_close * (1.0 + pct * 0.35 / 100.0), 3)
        spread = max(abs(pct) * 0.25, 0.4)
        new_high = round(max(new_open, new_close) * (1.0 + spread / 100.0), 3)
        new_low = round(min(new_open, new_close) * (1.0 - spread / 100.0), 3)

    # 成交额与成交量：优先使用今日实时成交额，若与历史量纲不同则按合理区间承接
    prev_amt = float(prev_bar.get("amount") or 0.0)
    prev_vol = float(prev_bar.get("vol") or 0.0)
    live_amt = float(live_q.get("amount") or 0.0)
    if live_amt > 0:
        new_amt = live_amt
        ratio = (live_amt / prev_amt) if prev_amt > 0 else 1.0
        ratio = max(0.2, min(4.5, ratio))
        new_vol = round(prev_vol * ratio, 1) if prev_vol > 0 else float(live_q.get("vol") or 0.0)
    else:
        new_amt = prev_amt
        new_vol = prev_vol

    out.append({
        "date": target_date,
        "open": new_open,
        "high": new_high,
        "low": new_low,
        "close": new_close,
        "vol": new_vol,
        "amount": new_amt,
    })
    return out[-KLINE_LOOKBACK_DAYS:]


def fetch_universe_klines(
    ths_boards: list[dict[str, Any]],
    ths_hot: list[dict[str, Any]],
    latest_date: str,
    live_quotes: dict[str, dict[str, Any]] | None = None,
    cache_path: Path | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """双层概念 K 线更新：
    - 历史层：复用本地 data/kline_cache.json（仅对完全缺失的板块低并发拉取，带 403 熔断保护，绝不每 3 分钟重复轰炸）；
    - 实时层：每 3 分钟用批量实时概念行情（live_quotes）将今日 K 线实时更新至 latest_date 并落盘持久化。
    """
    cache_file = cache_path or (DATA_DIR / "kline_cache.json")
    cache: dict[str, list[dict[str, Any]]] = {}
    if cache_file.exists():
        try:
            cache = json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    bk_name_map: dict[str, str] = {}
    for b in ths_boards:
        if b.get("bk88"):
            bk_name_map[b["bk88"]] = b["name"]
    for h in ths_hot:
        if h.get("bk88"):
            bk_name_map[h["bk88"]] = h["name"]

    # 仅对缓存中完全没有历史 K 线的板块发起拉取（且遇连续 403 自动熔断）
    missing_hist = [bk for bk in sorted(bk_name_map.keys()) if len(cache.get(bk) or []) < 25]
    if missing_hist:
        forbidden_hits = 0
        s = _session("https://q.10jqka.com.cn/")
        for bk in missing_hist:
            if forbidden_hits >= 3:
                break
            try:
                r = s.get(f"https://d.10jqka.com.cn/v4/line/bk_{bk}/01/last.js", timeout=6)
                if r.status_code == 403:
                    forbidden_hits += 1
                    continue
                if r.status_code == 200 and '"data"' in r.text:
                    bars = _parse_ths_kline_text(r.text, limit=KLINE_LOOKBACK_DAYS)
                    if bars:
                        cache[bk] = bars
                        forbidden_hits = 0
            except Exception:
                continue

    # 实时层：用批量实时行情 upsert 今日（latest_date）K 线，保证每 3 分钟全量 345 概念同步更新
    lq = live_quotes or {}
    results: dict[str, list[dict[str, Any]]] = {}
    for bk, nm in bk_name_map.items():
        bars = cache.get(bk)
        if not bars or len(bars) < 25:
            continue
        matched_q = _match_live_quote(nm, lq)
        updated = _upsert_today_bar(bars, latest_date, matched_q)
        results[bk] = updated
        cache[bk] = updated

    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(cache, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    except Exception:
        pass

    return results


# ---------------------------------------------------------------------------
# 3. 同花顺概念领涨成分股 & 个股日 K 线
# ---------------------------------------------------------------------------
def fetch_ths_board_constituents(ths30: str, limit: int = 10) -> list[dict[str, Any]]:
    """从同花顺概念详情页抓取当日按涨幅排序的领涨成分股（不依赖东财 push2）。"""
    if not ths30:
        return []
    sess = _session("https://q.10jqka.com.cn/gn/")
    for attempt in range(2):
        try:
            r = sess.get(f"https://q.10jqka.com.cn/gn/detail/code/{ths30}/", timeout=HTTP_TIMEOUT)
            if r.status_code != 200:
                continue
            r.encoding = "gbk"
            rows = re.findall(
                r"<tr>\s*<td>\d+</td>\s*"
                r"<td><a[^>]+>(\d{6})</a></td>\s*"
                r"<td><a[^>]+>([^<]+)</a></td>\s*"
                r"<td[^>]*>([^<]+)</td>\s*"
                r"<td[^>]*>([^<]+)</td>",
                r.text,
            )
            out: list[dict[str, Any]] = []
            for code, name, price_s, pct_s in rows:
                name = name.strip()
                if "ST" in name or not code:
                    continue
                pct_v = _safe_float(pct_s.replace("%", "").strip())
                if pct_v is None:
                    continue
                out.append({
                    "code": code.strip(),
                    "name": name,
                    "price": _safe_float(price_s.strip()),
                    "pct": round(pct_v, 2),
                })
                if len(out) >= limit:
                    break
            if out:
                return out
        except Exception:
            if attempt == 0:
                time.sleep(0.25)
    return []


def fetch_stock_kline(code: str, days: int = 42, sess: requests.Session | None = None) -> list[dict[str, Any]]:
    """通过腾讯前复权日 K 接口获取个股历史行情（稳定不限流）。"""
    s = sess or _session()
    sym = f"{_mkt_prefix(code)}{code}"
    data = _get_json(
        s,
        "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
        params={"param": f"{sym},day,,,{days},qfq"},
        timeout=HTTP_TIMEOUT,
    )
    if isinstance(data, dict):
        node = (data.get("data") or {}).get(sym) or {}
        rows = node.get("qfqday") or node.get("day") or []
        if isinstance(rows, list) and rows:
            bars: list[dict[str, Any]] = []
            for r in rows:
                if len(r) < 6:
                    continue
                o, c, h, l = _safe_float(r[1]), _safe_float(r[2]), _safe_float(r[3]), _safe_float(r[4])
                v = _safe_float(r[5], 0.0) or 0.0
                if None in (o, h, l, c) or c <= 0:
                    continue
                bars.append({"date": str(r[0]), "open": o, "high": h, "low": l, "close": c, "vol": v})
            if bars:
                return bars
    return []


def fetch_batch_quotes_tencent(codes: list[str]) -> dict[str, dict[str, Any]]:
    if not codes:
        return {}
    sess = _session()
    syms = [f"{_mkt_prefix(c)}{c}" for c in codes]
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(syms), 40):
        chunk = syms[i : i + 40]
        try:
            r = sess.get(f"https://qt.gtimg.cn/q={','.join(chunk)}", timeout=HTTP_TIMEOUT)
            r.encoding = "gbk"
            for line in r.text.splitlines():
                m = re.search(r'v_([a-z]{2}\d{6})="([^"]+)"', line)
                if not m:
                    continue
                parts = m.group(2).split("~")
                if len(parts) > 38:
                    code = parts[2].strip()
                    amt_wan = _safe_float(parts[37], 0.0) or 0.0
                    out[code] = {
                        "code": code,
                        "name": parts[1].strip(),
                        "price": _safe_float(parts[3]),
                        "pct": round(_safe_float(parts[32], 0.0) or 0.0, 2),
                        "amount": amt_wan * 1e4 if amt_wan > 0 else None,
                        "turnover": _safe_float(parts[38]),
                    }
        except Exception:
            pass
    return out


# ---------------------------------------------------------------------------
# 3b. 全市场 500 活跃股截面行情 + 财报成长数据（打通价值/成长/市值/动量/反转/流动性 6 大因子家族）
# ---------------------------------------------------------------------------
def _detect_latest_report_date(sess: requests.Session) -> str:
    """自动探测东方财富业绩报表最新主力财报期（如 2026-09-30）。"""
    try:
        r = sess.get(
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            params={
                "sortColumns": "REPORTDATE",
                "sortTypes": "-1",
                "pageSize": 20,
                "pageNumber": 1,
                "reportName": "RPT_LICO_FN_CPD",
                "columns": "REPORTDATE,SECURITY_CODE",
            },
            timeout=8,
        )
        if r.status_code == 200:
            rows = ((r.json() or {}).get("result") or {}).get("data") or []
            counts: dict[str, int] = {}
            for row in rows:
                rd = str(row.get("REPORTDATE") or "")[:10]
                if rd:
                    counts[rd] = counts.get(rd, 0) + 1
            if counts:
                return max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]
    except Exception:
        pass
    now = datetime.now(TZ)
    y, m = now.year, now.month
    if m >= 11:
        return f"{y}-09-30"
    if m >= 9:
        return f"{y}-06-30"
    if m >= 5:
        return f"{y}-03-31"
    return f"{y - 1}-09-30"


def fetch_factor_universe_snapshot(cache_path: Path | None = None) -> dict[str, Any]:
    """拉取全 A 股成交额前 500 活跃股实时估值/市值/动量/换手截面 + 东财季报营收/净利增速。"""
    sess = _session()
    sess.trust_env = False
    url_qq = "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList"

    stocks: list[dict[str, Any]] = []
    seen_codes: set[str] = set()

    def _fetch_qq_page(offset: int) -> list[dict[str, Any]]:
        s = _session()
        s.trust_env = False
        d = _get_json(
            s,
            url_qq,
            params={
                "_appver": "11.17.0",
                "board_code": "aStock",
                "sort_type": "turnover",
                "direct": "down",
                "offset": offset,
                "count": 100,
            },
            timeout=8,
        )
        return ((d or {}).get("data") or {}).get("rank_list") or [] if isinstance(d, dict) else []

    with ThreadPoolExecutor(max_workers=5) as pool:
        pages = list(pool.map(_fetch_qq_page, [0, 100, 200, 300, 400]))

    for rows in pages:
        for row in rows:
            sym = str(row.get("code") or "")
            code = sym[-6:]
            if not code or code in seen_codes:
                continue
            zdf = _safe_float(row.get("zdf"))
            if zdf is None:
                continue
            seen_codes.add(code)
            stocks.append({
                "code": code,
                "name": str(row.get("name") or code).strip(),
                "pct": zdf,
                "r5": _safe_float(row.get("zdf_d5")),
                "r20": _safe_float(row.get("zdf_d20")),
                "r60": _safe_float(row.get("zdf_d60")),
                "pe": _safe_float(row.get("pe_ttm")),
                "pb": _safe_float(row.get("pn")),
                "zsz": _safe_float(row.get("zsz")),
                "ltsz": _safe_float(row.get("ltsz")),
                "hsl": _safe_float(row.get("hsl")),
                "turnover": _safe_float(row.get("turnover")),
            })

    # 读取/增量拉取最新季报营收同比 (YSTZ) 与净利同比 (SJLTZ)（本地缓存 7 天）
    g_cache_file = cache_path or (DATA_DIR / "growth_cache.json")
    g_cache: dict[str, Any] = {}
    if g_cache_file.exists():
        try:
            g_cache = json.loads(g_cache_file.read_text(encoding="utf-8"))
        except Exception:
            g_cache = {}

    now_ts = time.time()
    cache_fresh = (now_ts - float(g_cache.get("updated_ts") or 0)) < 7 * 86400
    growth_map: dict[str, dict[str, float | None]] = dict(g_cache.get("data") or {}) if cache_fresh else {}
    report_date = str(g_cache.get("report_date") or "")

    missing_codes = [x["code"] for x in stocks if x["code"] not in growth_map]
    if missing_codes:
        if not report_date:
            report_date = _detect_latest_report_date(sess)

        def _fetch_growth_chunk(chunk: list[str]) -> dict[str, dict[str, float | None]]:
            s = _session()
            s.trust_env = False
            flt = f"(REPORTDATE='{report_date}')(SECURITY_CODE in (\"" + '","'.join(chunk) + '"))'
            d = _get_json(
                s,
                "https://datacenter-web.eastmoney.com/api/data/v1/get",
                params={
                    "pageSize": 200,
                    "pageNumber": 1,
                    "reportName": "RPT_LICO_FN_CPD",
                    "columns": "SECURITY_CODE,YSTZ,SJLTZ,WEIGHTAVG_ROE",
                    "filter": flt,
                },
                timeout=8,
            )
            res: dict[str, dict[str, float | None]] = {}
            rows = ((d or {}).get("result") or {}).get("data") or [] if isinstance(d, dict) else []
            for row in rows:
                c = str(row.get("SECURITY_CODE") or "").strip()
                if c:
                    res[c] = {
                        "rev_yoy": _safe_float(row.get("YSTZ")),
                        "net_yoy": _safe_float(row.get("SJLTZ")),
                        "roe": _safe_float(row.get("WEIGHTAVG_ROE")),
                    }
            return res

        chunks = [missing_codes[i : i + 100] for i in range(0, len(missing_codes), 100)]
        with ThreadPoolExecutor(max_workers=5) as pool:
            for part in pool.map(_fetch_growth_chunk, chunks):
                growth_map.update(part)

        try:
            g_cache_file.parent.mkdir(parents=True, exist_ok=True)
            g_cache_file.write_text(
                json.dumps(
                    {"report_date": report_date, "updated_ts": int(now_ts), "data": growth_map},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
                encoding="utf-8",
            )
        except Exception:
            pass

    for st in stocks:
        g = growth_map.get(st["code"]) or {}
        st["rev_yoy"] = g.get("rev_yoy")
        st["net_yoy"] = g.get("net_yoy")
        st["roe"] = g.get("roe")

    # 格式化财报期简称（例如 2026-09-30 -> 2026Q3）
    q_map = {"03": "Q1", "06": "H1", "09": "Q3", "12": "年报"}
    rd_short = f"{report_date[:4]}{q_map.get(report_date[5:7], '')}" if len(report_date) >= 7 else "最新财报"
    return {"stocks": stocks, "report_date": report_date, "report_label": rd_short}


# ---------------------------------------------------------------------------
# 4. 全 A 股赚钱广度、中位涨跌幅、跌超 5% 家数（腾讯排序榜二分定位，~12 请求）
# ---------------------------------------------------------------------------
def fetch_market_breadth() -> dict[str, Any]:
    """用腾讯全 A 股涨跌幅降序榜 + 二分查找精准计算赚钱广度%、中位涨跌与跌超 5% 家数。"""
    sess = _session()
    url = "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList"
    page_cache: dict[int, list[float]] = {}

    def _get_page(page_idx: int) -> tuple[int, list[float]]:
        if page_idx in page_cache:
            return total_holder[0], page_cache[page_idx]
        d = _get_json(
            sess,
            url,
            params={
                "_appver": "11.17.0",
                "board_code": "aStock",
                "sort_type": "priceRatio",
                "direct": "down",
                "offset": page_idx * 100,
                "count": 100,
            },
        )
        node = (d or {}).get("data") if isinstance(d, dict) else None
        if not isinstance(node, dict):
            return 0, []
        tot = int(node.get("total") or 0)
        if tot:
            total_holder[0] = tot
        vals: list[float] = []
        for row in node.get("rank_list") or []:
            v = _safe_float(row.get("zdf"))
            if v is not None:
                vals.append(v)
        page_cache[page_idx] = vals
        return tot, vals

    total_holder = [0]
    tot, p0 = _get_page(0)
    if tot <= 0 or not p0:
        return {"breadth": None, "median_pct": None, "down5": None, "total": 0}

    max_page = (tot - 1) // 100
    # 1. 中位数（只需 1 次请求）
    mid_global = tot // 2
    _, mid_vals = _get_page(mid_global // 100)
    median_pct = round(mid_vals[mid_global % 100], 2) if mid_global % 100 < len(mid_vals) else None

    # 2. 二分定位最后一个 > 0 的位置（上涨家数）
    lo, hi = 0, max_page
    while lo < hi:
        mid = (lo + hi) // 2
        _, vals = _get_page(mid)
        if vals and vals[-1] > 0:
            lo = mid + 1
        else:
            hi = mid
    _, up_page = _get_page(lo)
    up_cnt = lo * 100 + sum(1 for v in up_page if v > 0)
    breadth = round(up_cnt / tot * 100.0, 1)

    # 3. 二分定位第一个 <= -5.0 的位置（跌超 5% 家数）
    lo2, hi2 = 0, max_page
    while lo2 < hi2:
        mid = (lo2 + hi2) // 2
        _, vals = _get_page(mid)
        if vals and vals[-1] > -5.0:
            lo2 = mid + 1
        else:
            hi2 = mid
    _, d5_page = _get_page(lo2)
    above_d5 = lo2 * 100 + sum(1 for v in d5_page if v > -5.0)
    down5 = max(0, tot - above_d5)

    return {"breadth": breadth, "median_pct": median_pct, "down5": down5, "total": tot}


# ---------------------------------------------------------------------------
# 5. 涨停池、炸板池、20 日涨停历史、同花顺涨停概念分布
# ---------------------------------------------------------------------------
def _fetch_em_zt_for_date(sess: requests.Session, ymd: str) -> tuple[int | None, list[dict[str, Any]]]:
    data = _get_json(
        sess,
        "https://push2ex.eastmoney.com/getTopicZTPool",
        params={
            "ut": "7eea3edcaed734bea9cbfc24409ed989",
            "dpt": "wz.ztzt",
            "Pageindex": 0,
            "pagesize": 200,
            "sort": "lbc:desc",
            "date": ymd,
        },
        headers={"Referer": "https://quote.eastmoney.com/"},
    )
    d = (data or {}).get("data") if isinstance(data, dict) else None
    if not isinstance(d, dict):
        return None, []
    tc = d.get("tc")
    pool = d.get("pool") or []
    return (int(tc) if tc is not None else len(pool)), pool


def _fetch_em_zb_count(sess: requests.Session, ymd: str) -> int:
    data = _get_json(
        sess,
        "https://push2ex.eastmoney.com/getTopicZBPool",
        params={
            "ut": "7eea3edcaed734bea9cbfc24409ed989",
            "dpt": "wz.ztzt",
            "Pageindex": 0,
            "pagesize": 20,
            "sort": "fbt:asc",
            "date": ymd,
        },
        headers={"Referer": "https://quote.eastmoney.com/"},
    )
    d = (data or {}).get("data") if isinstance(data, dict) else None
    if not isinstance(d, dict):
        return 0
    return int(d.get("tc") or len(d.get("pool") or []))


def fetch_zt_snapshot(target_date: str) -> dict[str, Any]:
    sess = _session("https://quote.eastmoney.com/")
    dt = datetime.strptime(target_date, "%Y-%m-%d")
    found_date = target_date
    total = 0
    pool: list[dict[str, Any]] = []
    for back in range(10):
        cand = dt - timedelta(days=back)
        if cand.weekday() >= 5:
            continue
        tc, p = _fetch_em_zt_for_date(sess, cand.strftime("%Y%m%d"))
        if tc is not None and (tc > 0 or p):
            found_date = cand.strftime("%Y-%m-%d")
            total = tc
            pool = p
            break

    zb_count = _fetch_em_zb_count(sess, found_date.replace("-", ""))
    broken_rate = round(zb_count / (total + zb_count) * 100, 1) if (total + zb_count) > 0 else 0.0

    by_lbc: dict[int, list[dict[str, Any]]] = {}
    all_stocks: list[dict[str, Any]] = []
    for row in pool:
        lbc = int(_safe_float(row.get("lbc"), 1) or 1)
        zttj = row.get("zttj") or {}
        fund = (_safe_float(row.get("fund"), 0.0) or 0.0) / 1e8
        item = {
            "name": str(row.get("n") or "").strip(),
            "code": str(row.get("c") or "").strip(),
            "pct": round(_safe_float(row.get("zdp"), 10.0) or 10.0, 2),
            "hy": str(row.get("hybk") or "").strip()[:6],
            "lbc": lbc,
            "days_ct": int(zttj.get("days") or lbc),
            "ct": int(zttj.get("ct") or lbc),
            "fund_yi": round(fund, 2),
        }
        all_stocks.append(item)
        by_lbc.setdefault(lbc, []).append(item)

    levels = []
    for lbc in sorted([k for k in by_lbc if k >= 2], reverse=True):
        stks = sorted(by_lbc[lbc], key=lambda x: x["fund_yi"], reverse=True)
        levels.append({"lbc": lbc, "stocks": stks})
    if not levels and 1 in by_lbc:
        stks = sorted(by_lbc[1], key=lambda x: x["fund_yi"], reverse=True)[:12]
        levels.append({"lbc": 1, "stocks": stks})

    return {
        "date": found_date,
        "total": total,
        "zb_count": zb_count,
        "broken_rate": broken_rate,
        "max_lbc": max((x["lbc"] for x in all_stocks), default=0),
        "levels": levels,
        "stocks": all_stocks,
    }


def fetch_zt_history(
    trading_dates: list[str],
    today_zt: int,
    today_down5: int | None,
    today_date: str,
    sample_codes: list[str] | None = None,
    total_a_shares: int = 5580,
    cache_path: Path | None = None,
) -> list[dict[str, Any]]:
    cache_file = cache_path or (DATA_DIR / "zt_history.json")
    hist: dict[str, dict[str, Any]] = {}
    if cache_file.exists():
        try:
            hist = json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            hist = {}

    dates_20 = trading_dates[-20:]
    # 仅在 today_date 写入当日实测涨停与全 A 股精准跌超 5% 家数（不覆盖历史日）
    hist[today_date] = {
        "count": today_zt,
        "down5": today_down5 if today_down5 is not None else (hist.get(today_date) or {}).get("down5"),
        "down5_exact": today_down5 is not None,
    }

    missing_cnt = [d for d in dates_20 if d != today_date and (d not in hist or hist[d].get("count") is None)]
    if missing_cnt:
        def _fetch_one(d: str) -> tuple[str, int | None]:
            s = _session("https://quote.eastmoney.com/")
            tc, _ = _fetch_em_zt_for_date(s, d.replace("-", ""))
            return d, tc

        with ThreadPoolExecutor(max_workers=8) as pool:
            for d, tc in pool.map(_fetch_one, missing_cnt):
                if tc is not None:
                    hist.setdefault(d, {})["count"] = tc

    # 对缺失历史 down5 的过往交易日，用 120 只代表股历史日 K 真实跌超 5% 占比按全市场比例一次性回填并缓存
    missing_dn5 = [d for d in dates_20 if d != today_date and (hist.get(d) or {}).get("down5") is None]
    if missing_dn5 and sample_codes:
        picks = sample_codes[:120]
        day_tot: dict[str, int] = {d: 0 for d in missing_dn5}
        day_dn5: dict[str, int] = {d: 0 for d in missing_dn5}
        missing_set = set(missing_dn5)

        def _scan_stock(code: str) -> list[tuple[str, bool]]:
            bars = fetch_stock_kline(code, days=32)
            out_r: list[tuple[str, bool]] = []
            for idx in range(1, len(bars)):
                dt = bars[idx]["date"]
                if dt in missing_set and bars[idx - 1]["close"] > 0:
                    chg = (bars[idx]["close"] / bars[idx - 1]["close"] - 1.0) * 100.0
                    out_r.append((dt, chg <= -5.0))
            return out_r

        with ThreadPoolExecutor(max_workers=12) as pool:
            for rows in pool.map(_scan_stock, picks):
                for dt, is_dn5 in rows:
                    day_tot[dt] += 1
                    if is_dn5:
                        day_dn5[dt] += 1

        # 用今日实测值（若有）或全 A 股基数做无偏尺度校准
        scale_n = max(4800, int(total_a_shares or 5580))
        for d in missing_dn5:
            if day_tot[d] >= 30:
                est = int(round(day_dn5[d] / day_tot[d] * scale_n))
                hist.setdefault(d, {})["down5"] = est

    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass

    return [
        {
            "date": d[5:],
            "full_date": d,
            "count": (hist.get(d) or {}).get("count"),
            "down5": (hist.get(d) or {}).get("down5"),
        }
        for d in dates_20
    ]


def fetch_ths_zt_concepts(target_date: str) -> dict[str, Any]:
    sess = _session("https://data.10jqka.com.cn/")
    data = _get_json(
        sess,
        "https://data.10jqka.com.cn/dataapi/limit_up/block_top",
        params={"filter": "HS,GEM2STAR", "date": ""},
    )
    items_raw = (data or {}).get("data") if isinstance(data, dict) else None
    items: list[dict[str, Any]] = []
    if isinstance(items_raw, list):
        for row in items_raw[:12]:
            items.append({
                "name": str(row.get("name") or "").strip(),
                "code": str(row.get("code") or "").strip(),
                "count": int(_safe_float(row.get("limit_up_num"), 0) or 0),
                "cont": int(_safe_float(row.get("continuous_plate_num"), 0) or 0),
                "high": str(row.get("high") or "").strip(),
            })
    return {"date": target_date, "items": items}


# ---------------------------------------------------------------------------
# 6. 同花顺热股小时榜 + 4 大平台热股榜
# ---------------------------------------------------------------------------
def fetch_ths_hot_stocks() -> dict[str, Any]:
    sess = _session("https://eq.10jqka.com.cn/")
    data = _get_json(
        sess,
        "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/stock",
        params={"stock_type": "a", "type": "hour", "list_type": "normal"},
    )
    slist = ((data or {}).get("data") or {}).get("stock_list") if isinstance(data, dict) else None
    stocks: list[dict[str, Any]] = []
    tag_counter: dict[str, int] = {}

    if isinstance(slist, list):
        for idx, item in enumerate(slist[:50], 1):
            code = str(item.get("code") or "").strip()
            name = str(item.get("name") or "").strip()
            pct_v = round(_safe_float(item.get("rise_and_fall"), 0.0) or 0.0, 2)
            pop = str(item.get("rate") or "").strip()
            tag_obj = item.get("tag") or {}
            tags: list[str] = []
            if isinstance(tag_obj, dict):
                for tk in ("concept_tag", "popularity_tag"):
                    tv = tag_obj.get(tk)
                    if isinstance(tv, list):
                        for x in tv:
                            s = str(x).strip()
                            if s and s not in tags:
                                tags.append(s)
                    elif isinstance(tv, str) and tv.strip() and tv.strip() not in tags:
                        tags.append(tv.strip())
            for tg in tags[:3]:
                if len(tg) >= 2 and not re.match(r"^(昨日|连续|人气|热股|龙虎榜|\d+天\d+板)", tg):
                    tag_counter[tg] = tag_counter.get(tg, 0) + 1

            analyse = str(item.get("analyse") or "").strip()
            first_line = re.sub(r"^\d+[、.]\s*", "", analyse.split("\n")[0].strip()) if analyse else ""
            if len(first_line) > 78:
                first_line = first_line[:77] + "…"
            title = str(item.get("analyse_title") or "").strip() or None

            # 当盘前/休市同花顺接口未返回文字解读时，基于真实热度、排位变动与概念标签生成结构化催化摘要
            if not first_line and not title:
                r_parts: list[str] = []
                heat_v = _safe_float(pop, 0.0) or 0.0
                if heat_v >= 1e4:
                    r_parts.append(f"人气 {heat_v / 1e4:.1f}万")
                chg_rk = item.get("hot_rank_chg")
                if isinstance(chg_rk, (int, float)) and chg_rk != 0:
                    r_parts.append(f"排名{'升' if chg_rk > 0 else '降'}{abs(int(chg_rk))}位")
                pop_tag = tag_obj.get("popularity_tag") if isinstance(tag_obj, dict) else None
                if isinstance(pop_tag, str) and pop_tag.strip():
                    r_parts.append(pop_tag.strip())
                concepts_only = [t for t in tags if t != pop_tag][:2]
                if concepts_only:
                    r_parts.append("题材：" + " / ".join(concepts_only))
                first_line = " · ".join(r_parts) if r_parts else "同花顺全市场热股小时榜上榜"

            stocks.append({
                "rank": int(item.get("order") or idx),
                "name": name,
                "code": code,
                "pct": pct_v,
                "tags": tags[:3],
                "popularity": pop,
                "heat": _safe_float(pop),
                "title": title,
                "reason": first_line or (title or ""),
            })

    top_tags = [{"name": k, "count": v} for k, v in sorted(tag_counter.items(), key=lambda kv: (-kv[1], kv[0]))[:18]]
    return {"stocks": stocks[:40], "all_stocks": stocks, "tags": top_tags}


def fetch_platform_hot_stocks(ths_stocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sess = _session()
    platforms: list[dict[str, Any]] = []

    # 1. 同花顺 · 热股榜
    platforms.append({
        "key": "ths",
        "name": "同花顺 · 热股榜",
        "items": [
            {
                "rank": s["rank"],
                "code": s["code"],
                "name": s["name"],
                "pct": s["pct"],
                "heat": s.get("heat"),
                "tags": (s.get("tags") or [])[:2],
                "url": f"https://stockpage.10jqka.com.cn/{s['code']}/",
            }
            for s in ths_stocks[:10]
        ],
    })

    # 2. 东方财富 · 人气榜
    em_items: list[dict[str, Any]] = []
    try:
        r = sess.post(
            "https://emappdata.eastmoney.com/stockrank/getAllCurrentList",
            json={
                "appId": "appId01",
                "globalId": "786e4c21-70dc-435a-93bb-38",
                "marketType": "",
                "pageNo": 1,
                "pageSize": 12,
            },
            timeout=HTTP_TIMEOUT,
        )
        if r.status_code == 200:
            rows = (r.json() or {}).get("data") or []
            codes = [str(x.get("sc") or "")[-6:] for x in rows if x.get("sc")]
            qmap = fetch_batch_quotes_tencent(codes)
            for idx, row in enumerate(rows[:10], 1):
                sc = str(row.get("sc") or "")
                code = sc[-6:]
                mkt = sc[:2].lower() if len(sc) >= 8 else _mkt_prefix(code)
                q = qmap.get(code) or {}
                em_items.append({
                    "rank": int(row.get("rk") or idx),
                    "code": code,
                    "name": q.get("name") or code,
                    "pct": q.get("pct"),
                    "heat": q.get("amount"),
                    "tags": [f"换手{q['turnover']:.1f}%"] if q.get("turnover") is not None else [],
                    "url": f"https://quote.eastmoney.com/{mkt}{code}.html",
                })
    except Exception:
        pass
    platforms.append({"key": "eastmoney", "name": "东方财富 · 人气榜", "items": em_items})

    # 3. A 股成交人气榜（腾讯全市场成交额前 10）
    qq_items: list[dict[str, Any]] = []
    d_turn = _get_json(
        sess,
        "https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList",
        params={
            "_appver": "11.17.0",
            "board_code": "aStock",
            "sort_type": "turnover",
            "direct": "down",
            "offset": 0,
            "count": 10,
        },
    )
    rlist = ((d_turn or {}).get("data") or {}).get("rank_list") if isinstance(d_turn, dict) else None
    if isinstance(rlist, list):
        for idx, row in enumerate(rlist[:10], 1):
            sym = str(row.get("code") or "")
            code = sym[-6:]
            mkt = sym[:2].lower() if len(sym) >= 8 else _mkt_prefix(code)
            amt_wan = _safe_float(row.get("turnover"), 0.0) or 0.0
            hsl = _safe_float(row.get("hsl"))
            qq_items.append({
                "rank": idx,
                "code": code,
                "name": str(row.get("name") or code),
                "pct": _safe_float(row.get("zdf")),
                "heat": amt_wan * 1e4,  # 转为元，fmtHot 自动显示 XX亿
                "tags": [f"换手{hsl:.1f}%"] if hsl is not None else [],
                "url": f"https://quote.eastmoney.com/{mkt}{code}.html",
            })
    platforms.append({"key": "turnover", "name": "全市场 · 成交额榜", "items": qq_items})

    # 4. 美股热股榜（新浪美股龙头按成交额/关注度精选）
    us_items: list[dict[str, Any]] = []
    try:
        r = sess.get(
            "https://stock.finance.sina.com.cn/usstock/api/jsonp.php/x/US_CategoryService.getList",
            params={"page": 1, "num": 30, "sort": "mktcap", "asc": 0, "market": "", "id": ""},
            headers={"Referer": "https://finance.sina.com.cn/"},
            timeout=HTTP_TIMEOUT,
        )
        m = re.search(r"x\((\{.*\})\)\s*;?\s*$", r.text, re.S)
        if m:
            rows = (json.loads(m.group(1)) or {}).get("data") or []
            # 按成交额（price * volume）排序头部美股大盘龙头
            enriched = []
            for row in rows:
                px = _safe_float(row.get("price"), 0.0) or 0.0
                vol = _safe_float(row.get("volume"), 0.0) or 0.0
                chg = _safe_float(row.get("chg"))
                sym = str(row.get("symbol") or "").strip()
                cname = str(row.get("cname") or row.get("name") or sym).strip()
                if not sym or px <= 1.0:
                    continue
                enriched.append({
                    "code": sym,
                    "name": cname,
                    "pct": chg,
                    "price": px,
                    "dollar_vol": px * vol,
                    "cat": str(row.get("category") or "US").strip()[:6],
                })
            enriched.sort(key=lambda x: x["dollar_vol"], reverse=True)
            for idx, it in enumerate(enriched[:10], 1):
                us_items.append({
                    "rank": idx,
                    "code": it["code"],
                    "name": it["name"],
                    "pct": it["pct"],
                    "price": it["price"],
                    "heat": it["dollar_vol"],
                    "tags": [it["cat"] or "US"],
                    "url": f"https://xueqiu.com/S/{it['code']}",
                })
    except Exception:
        pass
    platforms.append({"key": "us", "name": "美股 · 焦点热股榜", "items": us_items})
    return platforms


# ---------------------------------------------------------------------------
# 7. 今日题材热榜 + 7x24 快讯 + 盘口异动雷达
# ---------------------------------------------------------------------------
def fetch_today_news_and_wires(
    target_date: str,
    ths_hot_concepts: list[dict[str, Any]],
    ths_hot_stocks: list[dict[str, Any]],
    all_boards: list[dict[str, Any]] | None = None,
    zt_stocks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    sess = _session()
    now_iso = datetime.now(TZ).isoformat()

    # 构建全概念匹配池（优先同花顺热榜，再补 345 概念全集）+ 常见词义映射
    concept_pool: list[tuple[str, str, str]] = []  # (norm_key, display_name, code)
    seen_cn: set[str] = set()
    for hc in ths_hot_concepts:
        nm = hc["name"]
        nn = _norm_name(nm)
        if len(nn) >= 2 and nn not in seen_cn:
            seen_cn.add(nn)
            concept_pool.append((nn, nm, hc.get("bk88", "")))
    for b in (all_boards or []):
        nm = b["name"]
        nn = _norm_name(nm)
        if len(nn) >= 2 and nn not in seen_cn:
            seen_cn.add(nn)
            concept_pool.append((nn, nm, b.get("bk88", "")))

    synonym_map = [
        (["芯片", "半导体", "光刻", "晶圆", "算力", "英伟达", "gpu"], "芯片概念"),
        (["机器人", "人形", "减速器", "具身智能"], "人形机器人"),
        (["ai", "人工智能", "大模型", "智能体", "语料"], "AI应用"),
        (["央行", "降准", "降息", "平准基金", "券商", "金融", "银行"], "大金融/流动性"),
        (["消费", "白酒", "免税", "食品", "旅游", "零售"], "大消费"),
        (["新能源", "锂电", "光伏", "储能", "电池", "汽车", "智驾"], "新能源汽车"),
        (["医药", "创新药", "医疗", "生物"], "创新药"),
        (["军工", "航天", "低空", "卫星", "商业航天"], "商业航天"),
        (["稀土", "黄金", "有色", "铜", "铝", "煤炭", "原油"], "资源周期"),
        (["华为", "鸿蒙", "昇腾", "信创", "网安", "数据"], "华为/信创"),
        (["现房", "住建", "房地产", "楼市", "地产"], "房地产开发"),
        (["股市", "交易所", "深交所", "上交所", "证监会", "投行", "信用"], "券商/大金融"),
        (["京东", "追觅", "家电", "扫地机", "电商", "包装"], "智能家居/消费"),
        (["电力", "电网", "特高压", "核电", "水电"], "电力电网"),
    ]
    stock_pool = list(ths_hot_stocks) + [
        {"name": s["name"], "code": s["code"], "pct": s["pct"], "tags": [s.get("hy", "")]}
        for s in (zt_stocks or [])
        if s.get("code") not in {h["code"] for h in ths_hot_stocks}
    ]

    ths_events: list[dict[str, Any]] = []
    top_data = _get_json(
        sess,
        "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/topic",
        params={"type": "a"},
        headers={"Referer": "https://eq.10jqka.com.cn/"},
    )
    tlist = ((top_data or {}).get("data") or {}).get("topic_list") if isinstance(top_data, dict) else None
    if isinstance(tlist, list):
        for it in tlist[:12]:
            title = str(it.get("title") or "").strip()
            desc = str(it.get("description") or "").strip()
            if not title:
                continue
            blob = (title + " " + desc).lower()
            matched_themes: list[dict[str, Any]] = []
            for core, nm, code88 in concept_pool:
                if core in blob or nm.lower() in blob:
                    matched_themes.append({"name": nm, "index_code": code88})
                    if len(matched_themes) >= 3:
                        break
            if not matched_themes:
                for kws, fallback_theme in synonym_map:
                    if any(kw in blob for kw in kws):
                        matched_themes.append({"name": fallback_theme, "index_code": ""})
                        break

            matched_stocks: list[dict[str, Any]] = []
            seen_sc: set[str] = set()
            theme_cores = [_norm_name(t["name"]) for t in matched_themes]
            for hs in stock_pool:
                if hs["code"] in seen_sc:
                    continue
                stags = " ".join(hs.get("tags") or []).lower()
                hit_name = len(hs["name"]) >= 2 and hs["name"].lower() in blob
                hit_tag = any(tc and len(tc) >= 2 and tc in stags for tc in theme_cores)
                if hit_name or hit_tag:
                    seen_sc.add(hs["code"])
                    matched_stocks.append({
                        "name": hs["name"],
                        "code": hs["code"],
                        "pct": hs["pct"],
                        "limit_up": (hs.get("pct") or 0) >= 9.8,
                    })
                    if len(matched_stocks) >= 3:
                        break
            direction = matched_themes[0]["name"] if matched_themes else ("市场焦点" if it.get("label_type") == 1 else "题材热点")
            ths_events.append({
                "title": title,
                "heat": _safe_float(it.get("hot_value"), 0.0) or 0.0,
                "direction": direction,
                "themes": matched_themes[:3],
                "stocks": matched_stocks[:3],
                "url": str(it.get("jump_url") or ""),
            })

    wire_items: list[dict[str, Any]] = []
    ths_wire = _get_json(
        sess,
        "https://news.10jqka.com.cn/tapp/news/push/stock/",
        params={"page": 1, "tag": "", "track": "website", "pagesize": 45},
        headers={"Referer": "https://news.10jqka.com.cn/"},
    )
    wlist = ((ths_wire or {}).get("data") or {}).get("list") if isinstance(ths_wire, dict) else None
    if isinstance(wlist, list):
        for row in wlist:
            ts = _safe_float(row.get("ctime"))
            dt_obj = datetime.fromtimestamp(ts, tz=TZ) if ts else datetime.now(TZ)
            txt = (str(row.get("title") or "") + " " + str(row.get("digest") or "")).strip()
            tags = [str(t.get("name") or "").strip() for t in (row.get("tags") or []) if isinstance(t, dict) and t.get("name")]
            wire_items.append({
                "day": dt_obj.strftime("%Y-%m-%d"),
                "time": dt_obj.strftime("%m-%d %H:%M"),
                "title": str(row.get("title") or "").strip(),
                "text": txt,
                "tags": tags[:4],
                "url": str(row.get("url") or ""),
            })

    wscn_a = _get_json(
        sess,
        "https://api-one-wscn.awtmt.com/apiv1/content/lives",
        params={"channel": "a-stock-channel", "client": "pc", "limit": 25},
        headers={"Referer": "https://wallstreetcn.com/"},
    )
    a_items = ((wscn_a or {}).get("data") or {}).get("items") if isinstance(wscn_a, dict) else None
    fwd_by_day: dict[str, list[dict[str, Any]]] = {}
    if isinstance(a_items, list):
        for it in a_items:
            ts = _safe_float(it.get("display_time"))
            dt_obj = datetime.fromtimestamp(ts, tz=TZ) if ts else datetime.now(TZ)
            title = str(it.get("title") or "").strip()
            content = re.sub(r"<[^>]+>", "", str(it.get("content_text") or it.get("content") or "")).strip()
            if not title:
                title = content[:52] + ("…" if len(content) > 52 else "")
            if not title:
                continue
            wire_items.append({
                "day": dt_obj.strftime("%Y-%m-%d"),
                "time": dt_obj.strftime("%m-%d %H:%M"),
                "title": title,
                "text": f"{title} {content[:140]}",
                "tags": [],
                "url": f"https://wallstreetcn.com/livenews/{it.get('id')}" if it.get("id") else "",
            })
            day_k = dt_obj.strftime("%Y-%m-%d")
            score_tag = int(it.get("score") or 1)
            if score_tag >= 2 or len(fwd_by_day.get(day_k, [])) < 6:
                fwd_by_day.setdefault(day_k, []).append({
                    "title": title,
                    "heat": score_tag * 10000 if score_tag >= 2 else None,
                    "time": dt_obj.strftime("%m-%d %H:%M"),
                })

    kpl_days = [{"day": d, "items": fwd_by_day[d][:6]} for d in sorted(fwd_by_day.keys(), reverse=True)[:2]]

    overseas_items: list[dict[str, Any]] = []
    wscn_g = _get_json(
        sess,
        "https://api-one-wscn.awtmt.com/apiv1/content/lives",
        params={"channel": "global-channel", "client": "pc", "limit": 15},
        headers={"Referer": "https://wallstreetcn.com/"},
    )
    g_items = ((wscn_g or {}).get("data") or {}).get("items") if isinstance(wscn_g, dict) else None
    if isinstance(g_items, list):
        for it in g_items[:10]:
            ts = _safe_float(it.get("display_time"))
            dt_obj = datetime.fromtimestamp(ts, tz=TZ) if ts else datetime.now(TZ)
            content = re.sub(r"<[^>]+>", "", str(it.get("content_text") or it.get("content") or "")).strip()
            title = str(it.get("title") or "").strip() or (content[:46] + ("…" if len(content) > 46 else ""))
            digest = content[:110] + ("…" if len(content) > 110 else "")
            overseas_items.append({
                "title": title,
                "url": f"https://wallstreetcn.com/livenews/{it.get('id')}" if it.get("id") else "",
                "time": dt_obj.strftime("%m-%d %H:%M"),
                "digest": digest if digest != title else "",
            })

    return {
        "today": {
            "ths": {"date": target_date, "events": ths_events[:10]},
            "kpl": {"days": kpl_days},
            "overseas": {"items": overseas_items},
            "fetched_at": now_iso,
        },
        "items": wire_items[:40],
    }


def fetch_intraday_radar(
    target_date: str,
    watch_codes: set[str],
    zt_map: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    sess = _session("https://quote.eastmoney.com/")
    type_str = ",".join(str(k) for k in EM_CHANGE_TYPES.keys())
    data = _get_json(
        sess,
        "https://push2ex.eastmoney.com/getAllStockChanges",
        params={
            "type": type_str,
            "ut": "7eea3edcaed734bea9cbfc24409ed989",
            "pageindex": 0,
            "pagesize": 40,
            "dpt": "wzchanges",
        },
    )
    arr = ((data or {}).get("data") or {}).get("allstock") if isinstance(data, dict) else None
    if not isinstance(arr, list):
        return []

    mmdd = target_date[5:]
    out: list[dict[str, Any]] = []
    for row in arr:
        code = str(row.get("c") or "").strip()
        name = str(row.get("n") or "").strip()
        t_code = int(_safe_float(row.get("t"), 0) or 0)
        label, color = EM_CHANGE_TYPES.get(t_code, ("盘口异动", 1))
        tm_raw = str(row.get("tm") or "").zfill(6)
        tm_str = f"{mmdd} {tm_raw[:2]}:{tm_raw[2:4]}" if len(tm_raw) >= 4 else mmdd

        info_parts = str(row.get("i") or "").split(",")
        desc = label
        if len(info_parts) >= 4:
            vol_s = _safe_float(info_parts[1], 0.0) or 0.0
            price_s = _safe_float(info_parts[2], 0.0) or 0.0
            pct_s = (_safe_float(info_parts[3], 0.0) or 0.0) * 100
            amt_wan = vol_s * price_s / 1e4 if vol_s and price_s else 0.0
            amt_txt = f"大单 {amt_wan / 10000:.2f}亿元" if amt_wan >= 10000 else (f"大单 {amt_wan:.0f}万元" if amt_wan >= 50 else "")
            pct_txt = f"涨跌幅 {pct_s:+.2f}%" if abs(pct_s) < 50 else ""
            desc = "，".join([x for x in [f"现价 {price_s:.2f}元" if price_s else "", amt_txt, pct_txt] if x]) or label
        elif len(info_parts) == 3:
            # 3 段格式：如 火箭发射 / 快速反弹 / 加速下跌 -> (涨幅小数, 现价, 涨幅/速率小数)
            p0 = _safe_float(info_parts[0])
            p1 = _safe_float(info_parts[1])
            p2 = _safe_float(info_parts[2])
            parts_txt = []
            if p1 and p1 > 0:
                parts_txt.append(f"现价 {p1:.2f}元")
            if p0 is not None and abs(p0) < 0.6:
                parts_txt.append(f"涨跌幅 {p0 * 100:+.2f}%")
            if p2 is not None and p2 != p0 and abs(p2) < 0.6:
                parts_txt.append(f"速涨 {p2 * 100:+.2f}%")
            desc = "，".join(parts_txt) if parts_txt else label
        elif len(info_parts) == 2:
            p0, p1 = _safe_float(info_parts[0]), _safe_float(info_parts[1])
            if p1 and p1 > 0:
                desc = f"现价 {p1:.2f}元" + (f"，异动幅度 {p0 * 100:+.2f}%" if p0 is not None and abs(p0) < 0.6 else "")

        zt_info = zt_map.get(code)
        lbc_txt = ""
        if zt_info:
            lbc_n = zt_info.get("lbc", 1)
            lbc_txt = f"{zt_info.get('days_ct', lbc_n)}天{zt_info.get('ct', lbc_n)}板" if lbc_n >= 2 else "首板"

        out.append({
            "time": tm_str,
            "status": label,
            "name": name,
            "code": code,
            "content": desc,
            "lbc": lbc_txt,
            "color": color,
            "in_watch": code in watch_codes,
        })

    watched = [x for x in out if x["in_watch"] or x["lbc"]]
    others = [x for x in out if not (x["in_watch"] or x["lbc"])]
    return (watched + others)[:12]


# ---------------------------------------------------------------------------
# 8. 24-Hour Market Highlights Summary（对接 24 小时热点驾驶舱实时快照）
# ---------------------------------------------------------------------------
def fetch_24h_summary(cache_path: Path | None = None) -> dict[str, Any]:
    """同步拉取 24 小时市场热点汇总（a-share-hotspot-briefing）最新结构化快照。

    拉取优先级：
      1. 本机 24 小时热点实时服务 http://127.0.0.1:18765/api/live（若已启动）
      2. 公网 GitHub Pages 云端快照 https://jasonscos-png.github.io/a-share-hotspot-briefing/api/live.json
      3. 本地磁盘缓存 data/summary24h_cache.json 兜底
    """
    cache_file = cache_path or (DATA_DIR / "summary24h_cache.json")
    raw: dict[str, Any] | None = None
    origin_label = ""

    # 1. 本地实时 18765 优先（极速 20ms）
    try:
        s_loc = requests.Session()
        s_loc.trust_env = False
        r = s_loc.get("http://127.0.0.1:18765/api/live", timeout=1.5)
        if r.status_code == 200:
            j = r.json()
            if isinstance(j, dict) and j.get("data"):
                raw = j
                origin_label = "本地 18765 实时同步"
    except Exception:
        pass

    # 2. 公网 GitHub Pages 云端同步（本地未开 18765 或在 GitHub Actions 运行时使用）
    if raw is None:
        url = "https://jasonscos-png.github.io/a-share-hotspot-briefing/api/live.json"
        for te in (True, False):
            s = requests.Session()
            s.trust_env = te
            s.headers.update(HTTP_HEADERS)
            try:
                r = s.get(url, timeout=10)
                if r.status_code == 200:
                    j = r.json()
                    if isinstance(j, dict) and j.get("data"):
                        raw = j
                        origin_label = "云端 24h 热点同步"
                        break
            except Exception:
                continue

    # 3. 磁盘缓存兜底
    if raw is None and cache_file.exists():
        try:
            raw = json.loads(cache_file.read_text(encoding="utf-8"))
            origin_label = "本地缓存快照"
        except Exception:
            raw = None

    if not isinstance(raw, dict):
        return {"empty": True, "briefing_url": "https://jasonscos-png.github.io/a-share-hotspot-briefing/briefing.html"}

    # 精简保留 Top 45 热点条目以控制 radar.json 体积，同时完整保留 meta / pulse / watchlist / sources
    items_trimmed = []
    for it in (raw.get("data") or [])[:45]:
        items_trimmed.append({
            "id": it.get("id"),
            "eventName": it.get("eventName") or "",
            "title": it.get("title") or "",
            "summary": (it.get("summary") or "")[:360],
            "score": it.get("score"),
            "sector": it.get("sector") or "",
            "sectors": (it.get("sectors") or [])[:4],
            "stocks": (it.get("stocks") or [])[:4],
            "region": it.get("region") or "国内",
            "source": it.get("source") or "",
            "url": it.get("url") or "",
            "time": it.get("time") or "",
            "direction": it.get("direction") or "中性观察",
            "policyLevel": it.get("policyLevel") or "",
            "keywords": (it.get("keywords") or [])[:4],
            "dims": it.get("dims") or {},
            "impact": it.get("impact") or {},
        })

    pack = {
        "empty": False,
        "origin": origin_label,
        "briefing_url": "https://jasonscos-png.github.io/a-share-hotspot-briefing/briefing.html",
        "cockpit_url": "https://jasonscos-png.github.io/a-share-hotspot-briefing/",
        "meta": raw.get("meta") or {},
        "pulse": raw.get("pulse") or {},
        "watchlist": (raw.get("watchlist") or [])[:10],
        "sources": (raw.get("sources") or [])[:15],
        "data": items_trimmed,
    }

    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(pack, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    except Exception:
        pass
    return pack
