# -*- coding: utf-8 -*-
"""热点轮动雷达 · 本地实时服务（支持定时刷新 + 手动立即刷新 + PWA + 可选口令保护）

路由：
  GET  /                       热点轮动雷达主界面（每 3 分钟自动无刷新同步）
  GET  /data.js                实时 window.__RADAR__ 脚本
  GET  /api/radar.json         结构化实时 JSON 快照
  POST /api/refresh            手动触发立即重新抓取与量化计算
  GET  /manifest.webmanifest   iPhone Safari「添加到主屏幕」配置
  GET  /sw.js                  离线兜底缓存 Service Worker
  GET  /apple-touch-icon.png   180x180 iOS 桌面图标
  GET  /icon-512.png           512x512 PWA 图标
  GET  /health                 健康检查（Render / Hugging Face Spaces 用）

启动：
  .venv/bin/python live_server.py --port 18766 --interval 300
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from build_public_site import render_radar_html
from config import DATA_DIR, TZ
from pwa_assets import build_manifest_json, build_service_worker_js, generate_icon_png
from quant_engine import build_radar_payload


class LiveRadarEngine:
    """线程安全的实时轮动雷达引擎（默认每 180 秒 / 3 分钟自动全量同步）。"""

    def __init__(self, interval: int = 180) -> None:
        self.interval = max(60, int(interval))
        self._lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._stop = threading.Event()
        self.payload: dict[str, Any] = {}
        self.refreshing: bool = False
        self.last_duration: str = "—"
        self.last_refresh_ts: float = 0.0
        self.next_refresh_ts: float = time.time() + self.interval
        self.refresh_count: int = 0
        self._load_disk()

    def _load_disk(self) -> None:
        p = DATA_DIR / "radar_latest.json"
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                with self._lock:
                    self.payload = data
                    self.last_refresh_ts = float((data.get("meta") or {}).get("generated_ts") or p.stat().st_mtime)
                return
            except Exception:
                pass
        with self._lock:
            self.payload = {"meta": {"empty": True, "date": datetime.now(TZ).strftime("%Y-%m-%d")}}

    def get_payload(self) -> dict[str, Any]:
        with self._lock:
            data = dict(self.payload)
            meta = dict(data.get("meta") or {})
            meta["refresh_interval_sec"] = self.interval
            meta["next_refresh_ts"] = int(self.next_refresh_ts)
            meta["refreshing"] = self.refreshing
            meta["last_duration"] = self.last_duration
            meta["refresh_count"] = self.refresh_count
            data["meta"] = meta
            return data

    def refresh(self) -> dict[str, Any]:
        if not self._refresh_lock.acquire(blocking=False):
            return self.get_payload()
        self.refreshing = True
        t0 = time.time()
        try:
            data = build_radar_payload()
            now_ts = time.time()
            with self._lock:
                self.payload = data
                self.last_duration = f"{now_ts - t0:.1f}s"
                self.last_refresh_ts = now_ts
                self.next_refresh_ts = now_ts + self.interval
                self.refresh_count += 1
            return self.get_payload()
        finally:
            self.refreshing = False
            self._refresh_lock.release()

    def start_background(self) -> None:
        def _loop() -> None:
            # 启动时若无数据或缓存已超过 1 个刷新周期（180s），立即拉取最新数据
            stale = (time.time() - self.last_refresh_ts) >= self.interval
            if (self.get_payload().get("meta") or {}).get("empty") or stale:
                try:
                    self.refresh()
                    m = self.get_payload().get("meta") or {}
                    print(
                        f"[live_server] 启动即时刷新完成 ({self.last_duration}) · 数据日 {m.get('date')} · 构建 {m.get('generated_at')}",
                        flush=True,
                    )
                except Exception as exc:
                    print(f"[live_server] 启动刷新异常: {exc}", flush=True)
            else:
                self.next_refresh_ts = self.last_refresh_ts + self.interval

            while True:
                wait_sec = max(5.0, self.next_refresh_ts - time.time())
                if self._stop.wait(wait_sec):
                    break
                try:
                    self.refresh()
                    m = self.get_payload().get("meta") or {}
                    print(
                        f"[live_server] 自动3分钟刷新 #{self.refresh_count} ({self.last_duration}) · 数据日 {m.get('date')} · 构建 {m.get('generated_at')}",
                        flush=True,
                    )
                except Exception as exc:
                    self.next_refresh_ts = time.time() + self.interval
                    print(f"[live_server] 定时刷新异常: {exc}", flush=True)

        th = threading.Thread(target=_loop, daemon=True)
        th.start()

    def stop(self) -> None:
        self._stop.set()


def _make_handler(engine: LiveRadarEngine, access_token: str) -> type[BaseHTTPRequestHandler]:
    icon_180 = generate_icon_png(180)
    icon_512 = generate_icon_png(512)
    manifest_bytes = build_manifest_json("./").encode("utf-8")
    sw_bytes = build_service_worker_js().encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _check_auth(self) -> bool:
            if not access_token:
                return True
            parsed = urlparse(self.path)
            if parsed.path in ("/health", "/manifest.webmanifest", "/apple-touch-icon.png", "/icon-512.png"):
                return True
            qs = parse_qs(parsed.query)
            if qs.get("token", [""])[0] == access_token:
                return True
            auth = self.headers.get("Authorization", "")
            if auth.startswith("Basic "):
                try:
                    raw = base64.b64decode(auth[6:]).decode("utf-8", errors="ignore")
                    _, pw = raw.split(":", 1) if ":" in raw else ("", raw)
                    if pw == access_token:
                        return True
                except Exception:
                    pass
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="Hot Radar"')
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("需要访问口令（LIVE_ACCESS_TOKEN）".encode("utf-8"))
            return False

        def _send(self, status: int, content_type: str, body: bytes, no_cache: bool = True) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if no_cache:
                self.send_header("Cache-Control", "no-store, max-age=0")
            else:
                self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if not self._check_auth():
                return
            path = urlparse(self.path).path

            if path in ("/", "/index.html"):
                html = render_radar_html(poll_mode="live").encode("utf-8")
                self._send(200, "text/html; charset=utf-8", html)
            elif path == "/data.js":
                js = ("window.__RADAR__ = " + json.dumps(engine.get_payload(), ensure_ascii=False, separators=(",", ":")) + ";\n").encode("utf-8")
                self._send(200, "application/javascript; charset=utf-8", js)
            elif path in ("/api/radar.json", "/api/live"):
                body = json.dumps(engine.get_payload(), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                self._send(200, "application/json; charset=utf-8", body)
            elif path == "/manifest.webmanifest":
                self._send(200, "application/manifest+json; charset=utf-8", manifest_bytes, no_cache=False)
            elif path == "/sw.js":
                self._send(200, "application/javascript; charset=utf-8", sw_bytes)
            elif path == "/apple-touch-icon.png":
                self._send(200, "image/png", icon_180, no_cache=False)
            elif path == "/icon-512.png":
                self._send(200, "image/png", icon_512, no_cache=False)
            elif path == "/health":
                m = engine.get_payload().get("meta") or {}
                info = {
                    "ok": True,
                    "date": m.get("date"),
                    "generated_at": m.get("generated_at"),
                    "refresh_interval_sec": engine.interval,
                    "next_refresh_in_sec": max(0, int(engine.next_refresh_ts - time.time())),
                    "refreshing": engine.refreshing,
                    "last_duration": engine.last_duration,
                    "refresh_count": engine.refresh_count,
                }
                self._send(200, "application/json; charset=utf-8", json.dumps(info, ensure_ascii=False).encode("utf-8"))
            else:
                self._send(404, "text/plain; charset=utf-8", b"Not Found")

        def do_POST(self) -> None:
            if not self._check_auth():
                return
            path = urlparse(self.path).path
            if path == "/api/refresh":
                try:
                    data = engine.refresh()
                    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                    self._send(200, "application/json; charset=utf-8", body)
                except Exception as exc:
                    err = json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8")
                    self._send(500, "application/json; charset=utf-8", err)
            else:
                self._send(404, "text/plain; charset=utf-8", b"Not Found")

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser(description="启动热点轮动雷达本地实时服务")
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"), help="监听地址（默认 127.0.0.1）")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "18766")), help="监听端口（默认 18766）")
    ap.add_argument("--interval", type=int, default=int(os.environ.get("REFRESH_INTERVAL", "180")), help="后台自动刷新秒数（默认 180 秒 / 3 分钟）")
    ap.add_argument("--refresh-now", action="store_true", help="启动前先同步刷新一次最新数据")
    args = ap.parse_args()

    token = os.environ.get("LIVE_ACCESS_TOKEN", "").strip()
    engine = LiveRadarEngine(interval=args.interval)
    if args.refresh_now:
        print("[live_server] 正在刷新最新数据...", flush=True)
        engine.refresh()
    engine.start_background()

    server = ThreadingHTTPServer((args.host, args.port), _make_handler(engine, token))
    print(f"[live_server] 热点轮动雷达已启动：http://{args.host}:{args.port}/#hot", flush=True)
    print(f"[live_server] 自动刷新间隔：{args.interval}s ｜ 口令保护：{'已开启' if token else '关闭'}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        engine.stop()
        server.server_close()


if __name__ == "__main__":
    main()
