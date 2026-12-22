# 内置的 wechat-cli（vendored）

这里的代码来自 **https://github.com/huohuoer/wechat-cli**，
按 **Apache License 2.0** 原样内置（`LICENSE` 一并保留）。

## 为什么内置而不是让用户自己装

原来的实现是"找本机克隆 + 子进程调用"，那意味着：

- 代码里得写死一个绝对路径（别人机器上必然不存在）；
- 用户还得自己装一份 wechat-cli 和它的一堆依赖；
- 打包成 exe 后 `sys.executable` 是应用自己，子进程这条路直接断掉。

内置之后：依赖进 `requirements.txt`、代码进 PyInstaller 的 module 图，
**别人下载就能用**，不需要额外装东西，也不需要联网。

## 改了什么

- 只保留 `.py`（去掉了 `bin/` 下的 macOS C 源码与 arm64 二进制、`npm/`、
  文档与截图）—— 本项目在 Windows 上通过 vendored 的
  `keys/scanner_windows.py` 体系并不走它，密钥由
  `backend/services/wechat/keyscan.py` 提取。
- **业务逻辑一行没改**。这样上游修 bug 时可以直接比对替换。

## 怎么调用

`backend/services/wechat/cli.py` 用 `click.testing.CliRunner` 在**进程内**
调用它的命令组（`wechat_cli.main.cli`），并显式传 `--config` 指向
`data/wechat/config.json`，所以不需要 `~/.wechat-cli` 这份用户目录状态。

## 升级上游时

1. 重新拷贝 `wechat_cli/**/*.py` 覆盖本目录（保留本文件与 `LICENSE`）；
2. 跑一遍 `python scripts/wechat_smoke.py`；
3. 如果上游改了 CLI 参数名，改 `service.py` 里那三处 `run_cli([...])`。
