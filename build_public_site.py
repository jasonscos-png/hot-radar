# -*- coding: utf-8 -*-
"""静态公网站点构建器（GitHub Pages / Cloudflare Pages / iOS PWA 专用）

参照 24 小时热点简报项目的零成本公网架构：
  docs/index.html            热点轮动雷达主界面（每 3 分钟自动静默拉取 ./api/radar.json）
  docs/data.js               兼容 window.__RADAR__ 的静态数据脚本
  docs/api/radar.json        结构化实时数据快照
  docs/manifest.webmanifest  iPhone Safari「添加到主屏幕」配置
  docs/sw.js                 弱网/离线兜底缓存 Service Worker
  docs/apple-touch-icon.png  180x180 iOS 桌面图标
  docs/icon-512.png          512x512 PWA 图标
  docs/.nojekyll             关闭 GitHub Pages Jekyll 解析

用法：
  .venv/bin/python build_public_site.py              # 完整抓取并生成 docs/
  .venv/bin/python build_public_site.py --from-cache # 秒级复用 data/radar_latest.json 生成 docs/
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from config import BASE_DIR, DATA_DIR, DOCS_DIR
from pwa_assets import write_pwa_assets
from quant_engine import build_radar_payload


def render_radar_html(poll_mode: str = "static") -> str:
    tpl_path = BASE_DIR / "template.html"
    html = tpl_path.read_text(encoding="utf-8")
    return html.replace("__POLL_MODE__", poll_mode)


def write_static_site(payload: dict[str, Any], out_dir: Path, poll_mode: str = "static") -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    api_dir = out_dir / "api"
    api_dir.mkdir(parents=True, exist_ok=True)

    # 1. PWA icons + manifest + sw.js + .nojekyll
    write_pwa_assets(out_dir, start_url="./")
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")

    # 2. JSON snapshot & data.js
    json_str = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    (api_dir / "radar.json").write_text(json_str, encoding="utf-8")
    (out_dir / "data.js").write_text(f"window.__RADAR__ = {json_str};\n", encoding="utf-8")

    # 3. Main HTML
    (out_dir / "index.html").write_text(render_radar_html(poll_mode=poll_mode), encoding="utf-8")

    meta = payload.get("meta") or {}
    return {
        "out_dir": str(out_dir),
        "date": meta.get("date", ""),
        "generated_at": meta.get("generated_at", ""),
        "universe": meta.get("universe", 0),
        "themes": len(payload.get("themes") or []),
        "limit_up": (payload.get("overview") or {}).get("limit_up"),
    }


def build_site(out_dir: Path = DOCS_DIR, from_cache: bool = False) -> dict[str, Any]:
    cache_file = DATA_DIR / "radar_latest.json"
    if from_cache and cache_file.exists():
        payload = json.loads(cache_file.read_text(encoding="utf-8"))
    else:
        payload = build_radar_payload()
    return write_static_site(payload, out_dir, poll_mode="static")


def main() -> None:
    ap = argparse.ArgumentParser(description="构建热点轮动雷达免费静态公网 PWA 站点（docs/）")
    ap.add_argument("--out", default=str(DOCS_DIR), help="输出目录（默认 docs/）")
    ap.add_argument("--from-cache", action="store_true", help="直接用本地最新缓存生成站点")
    args = ap.parse_args()

    info = build_site(Path(args.out), from_cache=args.from_cache)
    print(f"[build_public_site] 已生成静态公网 PWA 站点：{info['out_dir']}")
    print(
        f"  数据日：{info['date']} ｜ 概念宇宙：{info['universe']} 个 ｜ "
        f"主线题材：{info['themes']} 个 ｜ 涨停：{info['limit_up']} 家 ｜ 构建于：{info['generated_at']}"
    )


if __name__ == "__main__":
    main()
