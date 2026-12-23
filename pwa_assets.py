# -*- coding: utf-8 -*-
"""纯标准库生成热点轮动雷达 PWA / iOS 主屏幕图标、manifest 与离线 Service Worker。"""
from __future__ import annotations

import json
import math
import struct
import zlib
from pathlib import Path


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def generate_icon_png(size: int) -> bytes:
    """生成青绿 + 绯红极简雷达同心圆图标（180x180 / 512x512 RGBA PNG）。"""
    bg = (16, 24, 40, 255)
    teal = (14, 147, 132, 255)
    teal_soft = (45, 190, 174, 255)
    ring_c = (44, 60, 84, 255)
    red = (217, 63, 63, 255)
    white = (255, 255, 255, 255)

    cx = size / 2.0
    cy = size / 2.0
    r_outer = size * 0.38
    r_mid = size * 0.25
    r_inner = size * 0.12
    ring_w = max(2.0, size * 0.022)
    dot_x = cx + size * 0.17
    dot_y = cy - size * 0.17
    dot_r = size * 0.075

    rows = []
    for y in range(size):
        row = bytearray([0])
        dy = y - cy
        for x in range(size):
            dx = x - cx
            dist = math.hypot(dx, dy)
            px = bg
            if abs(dist - r_outer) <= ring_w or abs(dist - r_mid) <= ring_w:
                px = ring_c
            elif abs(dist - r_inner) <= ring_w:
                px = teal
            # Radar sweep beam in top-right quadrant
            if dist <= r_outer and dx >= 0 and dy <= 0:
                ang = math.degrees(math.atan2(-dy, dx))
                if 20 <= ang <= 68:
                    px = teal_soft if dist > r_mid else teal
            # Center node
            if dist <= size * 0.045:
                px = white
            # Red hotspot blip
            if math.hypot(x - dot_x, y - dot_y) <= dot_r:
                px = red
            row.extend(px)
        rows.append(bytes(row))

    raw = b"".join(rows)
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, level=9))
        + _png_chunk(b"IEND", b"")
    )


def build_manifest_json(start_url: str = "./") -> str:
    return json.dumps(
        {
            "name": "热点轮动雷达 · A股题材热度与轮动量化终端",
            "short_name": "热点雷达",
            "description": "A股题材热度、20日轮动追踪、连板梯队、异动监控、题材热榜与因子透视（仅量化信息汇总，不构成投资建议）",
            "start_url": start_url,
            "display": "standalone",
            "background_color": "#F2F5FA",
            "theme_color": "#FFFFFF",
            "lang": "zh-CN",
            "icons": [
                {"src": "./apple-touch-icon.png", "sizes": "180x180", "type": "image/png"},
                {"src": "./icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
            ],
        },
        ensure_ascii=False,
        indent=2,
    )


def build_service_worker_js() -> str:
    return """const CACHE_NAME = "hot-radar-v1";
const PRECACHE = ["./", "./manifest.webmanifest", "./apple-touch-icon.png"];

self.addEventListener("install", function(ev) {
  ev.waitUntil(
    caches.open(CACHE_NAME).then(function(cache) {
      return cache.addAll(PRECACHE).catch(function() {});
    })
  );
  self.skipWaiting();
});

self.addEventListener("activate", function(ev) {
  ev.waitUntil(
    caches.keys().then(function(keys) {
      return Promise.all(keys.filter(function(k) { return k !== CACHE_NAME; }).map(function(k) { return caches.delete(k); }));
    })
  );
  self.clients.claim();
});

self.addEventListener("fetch", function(ev) {
  if (ev.request.method !== "GET") return;
  if (ev.request.url.indexOf("/api/") !== -1 || ev.request.url.indexOf("data.js") !== -1) return;
  ev.respondWith(
    fetch(ev.request).then(function(resp) {
      if (resp && resp.status === 200 && resp.type === "basic") {
        const clone = resp.clone();
        caches.open(CACHE_NAME).then(function(cache) { cache.put(ev.request, clone); });
      }
      return resp;
    }).catch(function() {
      return caches.match(ev.request).then(function(hit) { return hit || caches.match("./"); });
    })
  );
});
"""


def write_pwa_assets(target_dir: Path, start_url: str = "./") -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "manifest.webmanifest").write_text(build_manifest_json(start_url), encoding="utf-8")
    (target_dir / "sw.js").write_text(build_service_worker_js(), encoding="utf-8")
    (target_dir / "apple-touch-icon.png").write_bytes(generate_icon_png(180))
    (target_dir / "icon-512.png").write_bytes(generate_icon_png(512))
