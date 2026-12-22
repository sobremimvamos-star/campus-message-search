# 桌面版（exe）

## 构建

```bash
# 1) 先构建前端（exe 里打包的是构建产物，不是源码）
cd frontend && npm install && npm run build && cd ..

# 2) 打包
pip install pyinstaller
pyinstaller desktop/build.spec --noconfirm --clean
```

产物：`dist/校园消息检索.exe`（约 68 MB，单文件）

## 运行

双击 exe 即可。它会：

1. 在后台起一个本地服务（端口从 8000 开始，被占用就自动往后找）
2. 用 pywebview 打开一个原生窗口
3. **数据存在 `%LOCALAPPDATA%\campus-notice\`**，不是 exe 所在目录

> 数据目录与开发版（`data/campus.db`）**是分开的**。
> 这样装到 Program Files 这类不可写的位置也能正常运行。

## 第一次运行会看到什么

因为 exe 里**不含浏览器二进制**（见下），首次启动会显示一条提示：

```
还没安装 Chromium（真实抓取需要它）。
在命令行运行一次：python -m playwright install chromium
```

**不装也能用**：手动粘贴导入、搜索、浏览已缓存的通知、小通助手都正常。
只有"从学校官网自动抓取"需要 Chromium。

> ⚠️ **国内网络下官方 CDN 经常卡住**（实测：目录一直是 6 KB，下载不动）。
> 用镜像：
> ```bash
> PLAYWRIGHT_DOWNLOAD_HOST=https://npmmirror.com/mirrors/playwright python -m playwright install chromium
> ```
> 下载约 115 MB，装完约 700 MB（含 headless shell 和 ffmpeg）。
>
> **换盘存放**：本机 C 盘只剩 11 GB，浏览器已放到 `D:\playwright-browsers`。
> `backend/config.py` 顶层会设置 `PLAYWRIGHT_BROWSERS_PATH` 指向它
> （D 盘不存在时自动退回默认位置）。想换路径就改那里，或直接设环境变量。

## 为什么不把 Chromium 打进 exe

Playwright 的 Chromium 有 150 MB+，而且是按版本号分目录存放的。
塞进 onefile 会有三个问题：

1. **体积翻三倍**（68 MB → 220 MB+），每次启动都要解压
2. **启动变慢**：onefile 每次运行都要把整个包解压到临时目录
3. **升级困难**：Chromium 有安全更新时，要重新打包整个 exe

所以选择"首次运行时安装"。代价是需要用户机器上有 Python。

> **如果目标机器没有 Python**，有两个办法：
> 1. 用 `--onedir` 模式打包，然后把 `%LOCALAPPDATA%\ms-playwright`
>    整个目录一起拷过去（playwright 会按默认路径找到它）
> 2. 改用「手动粘贴导入」通道 —— 它不依赖浏览器，是项目的保底设计

## 打包踩过的两个坑

**1. `uvicorn.run("backend.main:app")` 这种字符串写法会失败**

PyInstaller 靠**静态分析**决定打包哪些模块。字符串形式的模块路径
它看不到，于是 `backend` 整个包没被打进去，运行时报
`ModuleNotFoundError: No module named 'backend'`。

修法：`from backend.main import app` 然后 `uvicorn.run(app, ...)`。

**2. `schema.sql` 不会自动打包**

它是数据文件，不是 Python 模块。`database.py` 用
`Path(__file__).parent / "schema.sql"` 找它，打包后 `__file__` 指向
`_MEIPASS/backend/db/database.py`，所以要在 spec 的 `datas` 里
把它放到 `backend/db` 下。

漏了的话，启动时抛 `FileNotFoundError: schema.sql`，窗口一片空白。

## 目录说明

```
desktop/
├── app.py        启动器：起服务 → 等健康检查 → 开窗口
├── build.spec    PyInstaller 配置
└── README.md     本文
```

`app.py` 里值得注意的两处：

- **轮询 `/api/health` 而不是固定 sleep**：
  不同机器首启动耗时差别很大（杀毒软件扫描、数据库初始化），
  固定等待要么太短（窗口开了但 404）要么白等。
- **端口自动避让**：用户可能同时开着开发服务器，
  不该为了打开应用去手动杀进程。

## 卸载

删掉 exe，再删掉 `%LOCALAPPDATA%\campus-notice\` 目录即可。
后者里有数据库和浏览器 profile（登录态）。
