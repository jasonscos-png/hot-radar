# 免费公网部署 & iPhone 桌面 App（PWA）上线指南

本项目完全参照之前「24小时热点驾驶舱（`a-share-hotspot-briefing`）」的公网链接方案，已完成 **PWA（渐进式 Web 应用）** 改造，内置 `manifest.webmanifest`、iOS `180×180` 桌面图标、`sw.js` 离线兜底缓存，以及 **3 套零成本公网部署方案**。

---

## 📱 iPhone 变身“类原生 App”（部署完公网 HTTPS 后只需 10 秒）
1. 用 **iPhone 自带 Safari 浏览器**打开你部署好的公网 HTTPS 地址；
2. 点击底部中间的 **分享按钮（方框向上箭头）** → 往下滑点 **「添加到主屏幕」**；
3. 桌面就会出现 **「热点雷达」** 图标，点击后**全屏无地址栏运行**，每 3 分钟自动静默同步最新快照，弱网时自动展示最近缓存。

---

## 🏆 方案 1（最推荐 · 与 24 小时热点完全一致）：GitHub Actions + GitHub Pages
> 永久免费、零信用卡、电脑关机也能看。工作日 08:45 盘前、09:30–16:30 每半小时及晚间 20:00 云端自动更新 `docs/api/radar.json` 与 `docs/data.js`，前端每 3 分钟自动拉取最新快照。

1. 在 GitHub（你的账号 `jasonscos-png`）新建一个仓库，例如 `hot-radar`，在本项目目录下推送代码：
   ```bash
   cd /Users/shen/.gemini/antigravity/scratch/hot-radar
   git init
   git add .
   git commit -m "feat: local A-share hot-radar cockpit, PWA & GitHub Pages workflow"
   git branch -M main
   git remote add origin https://github.com/jasonscos-png/hot-radar.git
   git push -u origin main
   ```
2. 进入 GitHub 仓库 → **Settings → Pages** → **Source** 选择 **`GitHub Actions`**。
3. 进入 **Actions → Publish Live Hot Radar (GitHub Pages)** → 点击 **Run workflow** 触发首次构建（约 1 分钟）。
4. 完成后即可通过 `https://jasonscos-png.github.io/hot-radar/#hot` 全球 7×24 免费访问！

---

## ☁️ 方案 2（免费云端动态 Python 后端 · 随时手机点“立即刷新”）：Hugging Face Spaces / Render（Docker）
> 免费 2 vCPU / 16GB RAM、免绑信用卡，直接运行完整 `live_server.py`（支持 5 分钟后台定时刷新 + 手机点击「↻ 立即刷新」实时重算）。

1. 登录 [huggingface.co/spaces](https://huggingface.co/spaces) → **Create new Space** → SDK 选 **Docker（Blank）** → Hardware 选免费 **CPU basic**。
2. 将本项目文件（含根目录 `Dockerfile`）推送到该 Space 仓库。
3. （可选私密保护）在 Space **Settings → Variables and secrets** 添加 `LIVE_ACCESS_TOKEN=你的口令`，即可启用访问密码。
4. 备选：也可以在 [render.com](https://render.com) 直接导入仓库，自动识别 `render.yaml` 一键部署。

---

## ⚡ 方案 3（国内网络直连无海外限流 · 1 条命令把本机 18766 穿透到公网）：Cloudflare Tunnel
> 与 24 小时热点的 `18765` 端口错开，本机服务默认监听 `18766`，国内直连同花顺/东财/腾讯速度最快。

1. 安装免费工具：`brew install cloudflared`
2. 保持本机 `live_server.py` 运行，再开一个终端执行：
   ```bash
   cloudflared tunnel --url http://127.0.0.1:18766
   ```
3. 终端会立刻输出一个免费 HTTPS 公网域名 `https://xxxx.trycloudflare.com`，手机用 4G/5G 即可直接访问（如需加密码，启动前执行 `LIVE_ACCESS_TOKEN=你的口令 .venv/bin/python live_server.py`）。
