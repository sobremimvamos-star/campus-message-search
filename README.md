# 校园消息检索 · Campus Studio（v0.3.0）

把学校公文通、跨应用截图线索（QQ / 网页 / PDF）与可选的本机微信群聊通知，统一汇聚成可搜索、可拖拽排期、带到期提醒的本地信息与任务中枢。

> 开发者接手请先读 [`HANDOFF.md`](HANDOFF.md) 与 [`docs/WECHAT_INTEGRATION_LOG.md`](docs/WECHAT_INTEGRATION_LOG.md)。

---

## 直接下载使用（普通用户 · Windows x64）

1. 前往 [Releases](https://github.com/sobremimvamos-star/campus-message-search/releases) 页面下载单文件免安装版 `CampusStudio-v0.3.0-Portable-Windows-x64.exe`。
2. 双击即可启动（**无需安装 Python 或 Node.js**），首次启动会弹出 4 步「新手使用引导」，并在空白数据目录自动生成 4 条虚构【示例】通知。
3. **可选依赖**：如需自动同步学校公文通网页，请另行安装 Playwright Chromium（`python -m playwright install chromium`）；离线截图 OCR、手动导入、日历拖拽、规则助手与本机微信读取均不依赖浏览器。
4. **隐私与运行边界**：
   - 所有数据库、截图、会话与微信状态/快照默认优先保存在 `D:\campus-notice`（不占 C 盘空间；无可用 D 盘或通过 `CAMPUS_DATA_DIR` 自定义时回退 `%LOCALAPPDATA%\campus-notice`；开发版在 `data/`），绝不随包分发密钥，也不上传云端；
   - 未配置代码数字签名，Windows 或杀毒软件首次运行可能会提示未知发布者/内存读取提醒；
   - 已默认绑定 `sobremimvamos-star/campus-message-search` 用于检查 GitHub Releases 新版本（可在「设置」页关闭或更换仓库）。

---

## 核心功能一览

- **公文通采集与 FTS5 秒搜**：通过常驻 Playwright Chromium 兼容 WAF / aTrust 统一认证，支持正文抓取、分类、截止时间抽取与 7 天临期高亮。
- **跨应用截图捕获与离线 OCR**：全局热键 `Ctrl+Alt+C` 开启剪贴板监听（`Ctrl+Alt+X` 撤回），本地 RapidOCR 识别 QQ / 网页 / PDF 文字并支持任务合并与拆条。
- **拖拽月历与提醒**：任务按截止日期自动落格、跨日拖拽改期、`.ics` 日历导出与托盘 10 分钟提醒。
- **可选本机微信只读桥接**：内置上游 [`wechat-cli`](backend/services/wechat/vendor/wechat_cli/VENDOR.md)（Apache-2.0），用户登录后在设置页点击「初始化」，由本机只读扫描 `Weixin.exe` 内存提取各库密钥并通过 SQLCipher 4 首页 HMAC-SHA512 校验（已验证 `4.2.0.53` / `4.2.1.52` / `4.2.1.57`），支持可选快照防写库冲突。
- **AI 助手「小通」**：12 项读写工具（写操作必须人工确认弹窗），无 API Key 时自动退回规则模式（85% 规则分类基线）。

---

## 从源码运行（开发者）

### 1. 安装依赖

```bash
pip install -r requirements.txt
python -m playwright install chromium      # 自动抓取公文通必需
```

### 2. 初始化数据库并灌入示例数据

```bash
python run_backend.py --init-db
python scripts/seed_demo.py
```

### 3. 构建前端并启动

```bash
cd frontend && npm install && npm run build && cd ..
python run_backend.py
```

打开 **http://127.0.0.1:8000**（前后端同端口托管）。开发热更新可用 `python run_backend.py` + `cd frontend && npm run dev`（访问 `http://localhost:5173`）。

### 4. 测试与打包

```bash
# 运行离线测试（696 个测试用例）
python -m pytest -q

# 构建 Windows 单文件 exe（产物在 dist/校园消息检索.exe）
pyinstaller desktop/build.spec --noconfirm --clean
```

---

## 合规与安全红线

- **绝不绕过验证码或高频爬取**（默认同步间隔 ≥ 2 小时，分页间隔 ≥ 2.5 秒）。
- **微信功能仅限读取本人本机账号数据**，纯只读、不写微信文件、不自动发消息；`all_keys.json` 属于整账号解密凭证，`data/` 已加入 `.gitignore`，请勿提交或外传。
- 微信大版本升级后若取钥失效，请根据报错中的版本号核对 `backend/services/wechat/keyscan.py` 中的偏移常量。

---

## 许可说明

- 本项目源码采用 **MIT License**（见 [`LICENSE`](LICENSE)）。
- `backend/services/wechat/vendor/wechat_cli/` 内置上游项目保留其 **Apache-2.0** 许可与来源说明（见其目录下的 `LICENSE` 与 `VENDOR.md`）。

---

## 当前已知边界

- `eval/labels/gold_v2.jsonl`（100 条）尚未完成人工标注与双人复核；现有提示词对比报告仍基于 `gold_v1.jsonl`（`n=20`，仅标题）。
- 微信内存扫描与版本耦合（当前已验证 `4.2.0.53` / `4.2.1.52` / `4.2.1.57`），首次查询整库解密偏慢，不开快照时偶发写冲突错误。
