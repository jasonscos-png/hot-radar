# -*- coding: utf-8 -*-
"""热点轮动雷达 · 全局配置与因子口径常量"""
from __future__ import annotations

from datetime import timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DOCS_DIR = BASE_DIR / "docs"
LOGS_DIR = BASE_DIR / "logs"

TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

HTTP_TIMEOUT = 10

# 综合评分权重（与原版因子透视口径完全一致，总计 100%）
SCORE_WEIGHTS = [
    {"key": "r5", "name": "5日动量", "weight": 33.25},
    {"key": "r10", "name": "10日动量", "weight": 28.50},
    {"key": "vol_ratio", "name": "量能扩张", "weight": 19.00},
    {"key": "amp_vol", "name": "振幅波动", "weight": 14.25},
    {"key": "kw_heat", "name": "题材关键字", "weight": 5.00},
]

# 排除非题材类宽基/指数/特殊标记概念，保持纯概念题材口径
EXCLUDED_BOARD_KEYWORDS = (
    "昨日涨停", "昨日连板", "昨日触板", "昨日首板", "今日涨停",
    "融资融券", "转融券", "融券标的", "沪股通", "深股通", "陆股通", "北向",
    "标普", "富时", "MSCI", "沪深300", "中证500", "中证1000", "上证50", "上证180",
    "上证380", "创业板综", "深证100", "深成500", "央视50", "证金持股", "汇金持股",
    "机构重仓", "基金重仓", "社保重仓", "QFII重仓", "百元股", "高价股", "低价股",
    "破净股", "微盘股", "ST股", "ST板块", "风险警示", "含可转债", "含H股", "含B股",
    "AB股", "AH股", "次新股", "注册制次新", "核准制次新", "新股与次新",
    "送转预期", "高送转", "股权转让", "举牌", "定增", "回购", "破发",
    "预盈预增", "预亏预减", "业绩预增", "业绩爆雷", "季报预增", "年报预增",
    "中报预增", "参股新三板", "独角兽", "专精特新", "标准普尔", "道琼斯",
    "高市盈率", "低市盈率", "高股息", "央企国资", "地方国资", "分拆上市",
    "退市整理", "拟减持", "大宗交易", "股权激励", "员工持股", "摘帽",
    "一季报", "半年报", "三季报", "年报", "高商誉", "超跌", "活跃股",
)

# 概念宇宙最大抓取规模（平衡全市场覆盖与刷新速度）
MAX_UNIVERSE_BOARDS = 260
KLINE_LOOKBACK_DAYS = 65

# 因子透视静态结构（参考开源因子库与 Qlib Alpha158 标准口径）
FACTOR_LIBRARY = [
    {"name": "波动率", "count": 139, "color": "#5B8FF9"},
    {"name": "量价关系", "count": 135, "color": "#E8684A"},
    {"name": "动量", "count": 107, "color": "#D93F3F"},
    {"name": "微观结构", "count": 77, "color": "#8B6FD9"},
    {"name": "流动性", "count": 70, "color": "#0E9384"},
    {"name": "形态", "count": 40, "color": "#D99A00"},
    {"name": "均值回复", "count": 32, "color": "#1A9C6B"},
    {"name": "需外部数据", "count": 19, "color": "#98A2B3"},
]

ALPHA158_COMPOSITION = [
    {"name": "滚动统计（25 指标 × 5 窗口）", "count": 124, "color": "#E8684A"},
    {"name": "价格因子", "count": 20, "color": "#5B8FF9"},
    {"name": "K 线形态", "count": 9, "color": "#D99A00"},
    {"name": "成交量因子", "count": 5, "color": "#0E9384"},
]

FACTOR_FAMILIES = [
    {"key": "momentum", "name": "动量因子", "indicator": "20 日 / 60 日收益率", "logic": "强者恒强", "usable": True},
    {"key": "reversal", "name": "反转因子", "indicator": "近 5 日跌幅、超跌修复", "logic": "超跌修复", "usable": True},
    {"key": "value", "name": "价值因子", "indicator": "PE(TTM)、PB 估值分位", "logic": "估值回归", "usable": True},
    {"key": "growth", "name": "成长因子", "indicator": "最新季报营收 / 净利同比", "logic": "成长溢价", "usable": True},
    {"key": "size", "name": "市值因子", "indicator": "总市值、流通市值", "logic": "大小盘风格", "usable": True},
    {"key": "liquidity", "name": "流动性因子", "indicator": "换手率、成交额", "logic": "资金活跃程度", "usable": True},
]

# 东方财富盘口异动类型映射
EM_CHANGE_TYPES = {
    8201: ("火箭发射", 1),
    8202: ("快速反弹", 1),
    8193: ("大笔买入", 1),
    4: ("封涨停板", 1),
    32: ("打开跌停板", 1),
    64: ("有大买盘", 1),
    8207: ("竞价上涨", 1),
    8209: ("高开5日线", 1),
    8211: ("向上缺口", 1),
    8213: ("60日新高", 1),
    8215: ("60日大幅上涨", 1),
    8204: ("加速下跌", 2),
    8203: ("高台跳水", 2),
    8194: ("大笔卖出", 2),
    8: ("封跌停板", 2),
    16: ("打开涨停板", 2),
    128: ("有大卖盘", 2),
    8208: ("竞价下跌", 2),
    8210: ("低开5日线", 2),
    8212: ("向下缺口", 2),
    8214: ("60日新低", 2),
    8216: ("60日大幅下跌", 2),
}
