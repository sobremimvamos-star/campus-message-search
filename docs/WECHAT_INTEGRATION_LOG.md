# 微信消息接入 · 工作日志

> **读者**：接手的人，或下一次要改这块的自己。
> **写法**：按时间顺序记录**当时为什么这么做**，以及验证到了什么程度。
> 只写结论不写理由的文档，过三个月就没人敢动了。

最后更新：2026-12-15

---

## 0. 一句话

让「校园消息检索」能读**本机自己的微信聊天记录**：助手可查会话/搜消息/读聊天，
设置页一键初始化与建快照，别人下载安装后也能用（密钥在各自机器上现场提取）。

---

## 1. 环境快照

| 项 | 值 |
|---|---|
| 日期 | 2026-12-12 ~ 2026-12-15 |
| 系统 | Windows 11 x64 |
| 微信 | `Weixin.exe` 4.2.0.53 → 4.2.1.52 → **4.2.1.57** |
| 微信数据 | `<微信数据目录>\xwechat_files\<account_id>\db_storage`（实测约 1.8GB，已脱敏） |
| 项目 | `D:\Gemini\忙里偷闲\campus-message-search` |
| Python | 3.13.7 |
| 上游 | [huohuoer/wechat-cli](https://github.com/huohuoer/wechat-cli)（Apache-2.0） |

---

## 2. 时间线

| 时间 | 做了什么 | 结果 |
|---|---|---|
| 12-12 | 逆向微信 4.x 的库加密（WCDB + SQLCipher 4） | 确认 AES-256-CBC / HMAC-SHA512 / page 4096 / **reserve 80**、每库独立 32B key |
| 12-12 | 写只读内存扫描，扫 `com.Tencent.WCDB.Config.Cipher` | **22/22** 库的 key，全部过首页 HMAC + 实际解密验证 |
| 12-14 | 接入上游 wechat-cli（子进程 + 隔离依赖） | `sessions/history/search/contacts/export` 全部跑通 |
| 12-15 | 改为**内置 + 进程内调用**，去机器路径 | 别人下载可用；670 tests 通过 |
| 12-15 | 设置页「微信消息」卡片 + 后台任务进度 + 快照 | 679 tests 通过；前端 build 通过 |

---

## 3. 关键决策（为什么，不只是做了什么）

### D1. 不自己实现解密，复用 wechat-cli

要自己做，得同时搞定：取密钥、逐页解密、WAL 帧合并、消息表 schema、
zstd 内容解压、群成员昵称解析。每一项都容易做错，而且微信一升级就要重做。

**代价**：多一个上游依赖。**收益**：只有一套解密口径，不会出现
"同一个群两边读出不一样的消息"这种没法解释的问题。

### D2. 密钥必须现场提取，绝不随包分发

密钥是"每库一把、按账号、只在运行期进程内存里"的东西。别人的库和你的库
salt 不同，key 必然不同 —— 随包带一份只会在别人机器上对不上 HMAC。

所以产品形态是：**软件带提取能力，用户首次运行时自己取一次。**

### D3. 内置（vendor）而不是"让用户自己 clone"

原方案要写死本机绝对路径、要求用户装 Python 依赖、打包成 exe 后子进程直接断
（`sys.executable` 是应用自己）。内置后：代码进 PyInstaller 的 module 图，
依赖进 `requirements.txt`，**下载即用**。

上游代码**一行没改**，只留 `.py`（去掉 macOS 二进制/npm/截图），
`LICENSE` 保留。以后上游修 bug 可以直接比对替换。

### D4. 进程内 `CliRunner` 而不是子进程

子进程有硬超时，但打包后不可用；进程内没有硬超时，但到处能跑。
选了后者 —— 微信查询是本地文件读取，真卡住表现为"慢"，不是挂死；
换来的是"别人装完就能用"。

### D5. 快照默认关闭，用户可选打开

微信在持续写库。直接解密真库时偶尔会撞上写了一半的页，表现为
`database disk image is malformed`（烟测里真实出现过一次）。

复制一份（含 `-wal`/`-shm`）再查就稳了，代价是多占一份磁盘（本机 1.8GB）。
所以做成开关：默认查真库（省空间），出问题或要可复现结果时打开快照。

### D6. 初始化做成后台任务 + 轮询

扫 1GB+ 内存、复制 1GB+ 文件，同步做会让 HTTP 超时。所以
`POST /init` 立即返回 job，前端 1.5s 轮询 `/api/wechat/status` 的 `job` 字段。

**进度条只在"总量已知"的阶段给百分比**（复制文件）；扫内存的进度不可知，
只更新阶段文案 + 日志行 —— 假进度条比没有进度条更让人不信任。

---

## 4. 变更清单

### 4.1 后端（新增）

| 文件 | 作用 |
|---|---|
| `backend/services/wechat/__init__.py` | 对外出口 |
| `backend/services/wechat/keyscan.py` | 只读扫内存取 key；HMAC 验收；版本探测 |
| `backend/services/wechat/state.py` | 开关、真库/快照目录解析、状态汇总 |
| `backend/services/wechat/snapshot.py` | 复制库文件成快照（含 -wal/-shm） |
| `backend/services/wechat/manager.py` | 后台任务：初始化 / 建快照 / 进度与日志 |
| `backend/services/wechat/cli.py` | 进程内调内置 wechat-cli（`CliRunner`） |
| `backend/services/wechat/service.py` | 会话/搜索/历史规范化 + 数据目录探测 |
| `backend/services/wechat/vendor/wechat_cli/` | 上游原样内置（含 LICENSE、VENDOR.md） |
| `backend/api/wechat.py` | 只读端点 + init/snapshot 控制 |

### 4.2 后端（修改）

| 文件 | 改动 |
|---|---|
| `backend/config.py` | 去掉本机绝对路径；新增 `wechat_state_dir` 等 |
| `backend/repository/settings_repo.py` | DEFAULTS 加 `wechat_enabled`、`wechat_snapshot` |
| `backend/api/settings.py` | SettingsUpdate 加两个微信字段；改快照开关时重写 cli config |
| `backend/services/assistant/tools.py` | 3 个只读微信工具 |
| `backend/services/assistant/intent.py` | 规则模式 `kind="wechat"` + `render_wechat_reply` |
| `backend/services/assistant/service.py` | `_chat_wechat_rules` |
| `backend/main.py` | 注册 `wechat_api.router` |
| `prompts/assistant_v1.md` | 「关于微信消息」段落（不许编、citations 空） |
| `requirements.txt` | `pycryptodome`、`zstandard` |
| `desktop/build.spec` | hiddenimports 收 vendored 包 + Crypto + zstandard |
| `HANDOFF.md` | 附录 A（接入说明 / 分发说明） |

### 4.3 前端（新增/修改）

| 文件 | 改动 |
|---|---|
| `frontend/src/api/wechat.js` | 新增：status/init/snapshot/只读查询 |
| `frontend/src/views/Settings.vue` | 新增「微信消息（可选）」卡片 + 进度 + 状态 |
| `frontend/dist/` | 重新 build |

### 4.4 脚本与测试

| 文件 | 作用 |
|---|---|
| `scripts/wechat_init.py` | 命令行初始化（复用 manager，支持 `--snapshot`） |
| `scripts/wechat_smoke.py` | 烟测：走工具层真实读一次 |
| `tests/test_wechat_service.py` | 解析/服务/工具/规则模式/可用性 |
| `tests/test_wechat_snapshot.py` | 快照复制/清理/目录解析/编排层 |
| `tests/test_wechat_export.py` | 导出：字段裁剪/去重/增量/排序 |

---

## 5. 验证记录

| 项目 | 命令 | 结果 |
|---|---|---|
| 全量测试 | `python -m pytest tests -q` | **693 passed**（2026-12-22 复跑，含打包 PYZ 兼容测试；早期节点为 683 passed） |
| 微信测试 | `pytest tests/test_wechat_service.py tests/test_wechat_snapshot.py tests/test_wechat_export.py -q` | 34 passed |
| 前端构建 | `npm run build`（在 frontend/） | ✓ built in 5.74s，Settings chunk 22.18kB |
| 取密钥 | `python scripts/wechat_init.py` | 22/22 库；HMAC 全过 |
| 健壮性 | 微信升级到 4.2.1.52 后重跑 | 仍然 22/22（同一套偏移可用） |
| 快照 | `wechat_manager.snapshot_now()` | 81 文件 / 1839MB / **7.1s**；从快照自检通过 |
| 工具层 | `python scripts/wechat_smoke.py` | 会话/搜索/历史均返回真实数据 |
| 接口注册 | `app.openapi()['paths']` | `/api/wechat/{status,chats,search,history,init,init~status,snapshot}` |

**实测数据样本**（脱敏到只保留结构）：
`list_wechat_chats` 返回 `{chat, is_group, unread, last_message, msg_type, sender, time}`；
`search` 命中多个群并带 `{time, chat, sender, content}`。

---

## 6. 已知限制

1. **微信版本耦合**：`keyscan.py` 顶部的对象偏移与 XOR mask 是按版本验证的
   （4.2.0.53 / 4.2.1.52 通过）。其它版本可能扫不到，失败信息会带检测到的版本号。
2. **首次查询慢**：整库解密到 `%TEMP%\wechat_cli_cache`，`message_0.db` 约 796MB。
3. **并发写入**：不开快照时偶发 `database disk image is malformed`；
   该条查询会在 `failures` 里报出来，不影响其它会话。
4. **进程内无硬超时**：极端情况表现为请求变慢。
5. **杀毒软件**：读其它进程内存是敏感行为，个别安全软件会拦。
6. **合规**：仅面向"导出本人账号数据"；公开分发需在 README 明确边界与风险。
7. **`all_keys.json` 是整账号可解密凭证**：`data/` 已 gitignore，勿外传。

---

## 7. 升级 / 维护

### 微信大版本升级后扫不到 key

1. 看错误里的"检测到微信版本"；
2. 用 `keyscan.py` 的锚点重新跟一遍 `com.Tencent.WCDB.Config.Cipher` 对象，
   更新 `NODE_BACK` / `CONFIG_PTR_OFFSET` / `BLOB_OBJECT_OFFSET` /
   `BLOB_PTR_OFFSET` / `BLOB_LEN_OFFSET` / `CONFIG_CIPHER_MASK`；
3. 把新版本加进 `VERIFIED_VERSIONS`；
4. 跑 `python scripts/wechat_init.py` 验证 22/22。

### 升级上游 wechat-cli

1. 覆盖 `vendor/wechat_cli/**/*.py`（保留 `LICENSE`、`VENDOR.md`）；
2. `python scripts/wechat_smoke.py`；
3. 若上游改了 CLI 参数，改 `service.py` 里那三处 `run_cli([...])`。

### 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| 设置页提示"还没启用" | 开关未开 | 打开开关 |
| "密钥还没准备好" | 没初始化 | 点「初始化」，微信需登录运行 |
| "没扫到任何可用密钥" | 版本变了 / 微信没打开这些库 | 见上一节 |
| 偶发 malformed | 微信正在写库 | 打开快照开关并刷新快照 |

---

## 8. 安全与合规边界（必须保留）

- **只读**：不写微信任何文件、不自动发消息、不修改通知库。
- **本地**：密钥与解密结果都不离开本机；没有"云端代取"。
- **不随包带密钥**：`all_keys.json` 只存在于使用者自己的 `data/wechat/`。
- **定位**：导出/查询**本人**账号数据；不得用于获取他人数据。

---

## 9. 实例：接入示例班级群

> 2026-12-15 追加（公开文档已脱敏）。记录把“一个真实群聊”完整接进来的过程。

### 9.1 定位

| 项 | 值 |
|---|---|
| 显示名 | `<示例班群>` |
| 群 id | `<example>@chatroom` |
| 最后活跃 | 2026-12-14 18:07 |
| 总消息（`stats`） | 2462 |
| 类型分布 | 文本 1387 / 链接·文件 370 / 表情 273 / 系统 240 / 图片 185 / 名片 4 / 视频 3 |
| 主要发言人 | 成员A 602、班主任 292、成员B 191、成员C 154（已脱敏） |

### 9.2 导出

```bash
python scripts/wechat_export_chat.py --chat "示例班群"
```

- 分页：`history --limit 500 --offset N`，共 5 页（500/500/500/500/462）
- 结果：**2434 条**，时间跨度 `2025-09-09 10:29` ~ `2026-12-14 18:07`
- 产物：`data/wechat_exports/示例班群/`
  - `messages.jsonl` 531KB（`{time, sender, content}`）
  - `chat.md` 447KB（人可读时间线）
  - `manifest.json`（条数/首末时间/数据来源，`added_this_run` 支持增量判断）

**为什么是 2434 而不是 2462**：上游 `history` 输出丢了消息主键，去重键只能取
`时间+发言人+内容`，同分钟同人同内容的条会被折叠（本群约 28 条，多是连续的
`[表情]`）。要精确计数得拿到 `server_id`/`local_id`，那需要绕过 CLI 直接读表 ——
目前不值得，先记在这里。

增量：再跑一次 `added_this_run` 为 0，文件不变 —— 可以直接做成定时任务。

### 9.3 三种用法

1. **问助手**（无需导出）：`get_wechat_history` 已能按群名查，实测返回
   "关于延长开放奖学金申报系统的提示 … 关闭时间 2026-12-15 12:00"。
2. **调接口**：`GET /api/wechat/history?chat=示例班群&limit=20`。
3. **用导出文件**：`messages.jsonl` 可直接做全文检索/语料/统计，不依赖微信运行。

### 9.4 为什么不直接写进 campus.db

通知库的 schema 是围绕"公告"设计的（标题/单位/截止日/正文/URL），群消息没有这些字段。
硬塞要么加一堆可空列，要么另建表 + 写迁移 —— 那是独立的一件事，且会影响现有
通知查询的索引与 FTS。

**如果确实要做"群消息可检索/可引用"**，建议单独建：
`chat_messages(chat_id, time, sender, content, source)` + FTS5，
与通知表完全解耦，助手加一个 `search_chat_messages` 工具即可。等确认了要检索的
字段与时间窗再做，避免返工。
