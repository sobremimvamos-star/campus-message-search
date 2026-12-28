"""配置路径的测试 —— 重点是**打包后的行为**。

为什么值得单独测：

    路径错了不会报错，只会让程序"悄悄变差"。
    比如提示词目录找不到 → `Analyzer.load_prompt` 抛 FileNotFoundError →
    AI 分析全部降级到规则引擎。软件照常运行，只是摘要质量下降，
    在开发机上完全测不出来（开发机上路径是对的）。

    所以这里模拟 `sys.frozen` 环境，把打包后的路径解析钉死。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from backend import config as config_module


@pytest.fixture
def frozen_env(tmp_path, monkeypatch):
    """模拟 PyInstaller onefile 环境。

    PyInstaller 会把所有东西解包到 `sys._MEIPASS`，
    `--add-data` 指定的资源就放在那里。
    """
    bundle = tmp_path / "bundle"
    bundle.mkdir()

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    # 别真往用户的 LOCALAPPDATA 里写东西
    monkeypatch.setattr(
        config_module, "_default_data_dir", lambda: tmp_path / "appdata"
    )

    return bundle


class TestDevPaths:
    """开发模式：一切都在项目目录里，方便查看和清理。"""

    def test_bundle_dir_is_project_root(self):
        s = config_module.Settings()
        assert s.frozen is False
        assert s.bundle_dir == s.project_root

    def test_readonly_resources_under_project(self):
        s = config_module.Settings()
        assert s.prompts_dir == s.project_root / "prompts"
        assert s.frontend_dist == s.project_root / "frontend" / "dist"

    def test_data_dir_under_project(self):
        s = config_module.Settings()
        assert s.data_dir == s.project_root / "data"


class TestFrozenPaths:
    """打包后：只读资源从 _MEIPASS 取，可写数据放用户目录。"""

    def test_bundle_dir_is_meipass(self, frozen_env):
        s = config_module.Settings()
        assert s.frozen is True
        assert s.bundle_dir == frozen_env

    def test_readonly_resources_come_from_bundle(self, frozen_env):
        """⚠️ 这是最关键的一条。

        如果提示词目录指向了别处，`load_prompt` 会抛 FileNotFoundError，
        AI 分析静默降级到规则引擎 —— 软件照常跑，只是变差了。
        """
        s = config_module.Settings()
        assert s.prompts_dir == frozen_env / "prompts"
        assert s.sources_dir == frozen_env / "sources"
        assert s.frontend_dist == frozen_env / "frontend_dist"

    def test_data_dir_is_writable_location(self, frozen_env, tmp_path):
        """打包后数据目录**不能**在 bundle 里。

        程序可能装在 Program Files 等不可写的位置，
        而且 onefile 的 _MEIPASS 每次启动都是新的临时目录 ——
        数据库放那里等于每次启动都清空。
        """
        s = config_module.Settings()
        assert s.data_dir == tmp_path / "appdata"
        assert frozen_env not in s.data_dir.parents

    def test_db_and_profile_follow_data_dir(self, frozen_env, tmp_path):
        s = config_module.Settings()
        assert s.db_path == tmp_path / "appdata" / "campus.db"
        assert s.browser_profile_dir == tmp_path / "appdata" / "browser_profile"

    def test_data_dir_is_created(self, frozen_env, tmp_path):
        """数据目录必须自动创建 —— 首次运行时它还不存在。"""
        config_module.Settings()
        assert (tmp_path / "appdata").is_dir()


class TestBundleDirConsistency:
    """三种只读资源必须用**同一个**根目录。

    第一版里 frontend_dist 显式用了 _MEIPASS，而 prompts_dir / sources_dir
    用的是 project_root —— 在打包环境里两者**恰好**相等，所以能跑，
    但那是个巧合：一旦改了打包布局就会静默失效。

    这条测试锁住"三者同源"这个不变量。
    """

    def test_dev(self):
        s = config_module.Settings()
        roots = {
            s.prompts_dir.parent,
            s.sources_dir.parent,
            s.frontend_dist.parent,
        }
        # frontend_dist 在开发模式下多一层（frontend/dist），所以父目录不同
        assert s.prompts_dir.parent == s.bundle_dir
        assert s.sources_dir.parent == s.bundle_dir

    def test_frozen(self, frozen_env):
        s = config_module.Settings()
        assert s.prompts_dir.parent == s.bundle_dir
        assert s.sources_dir.parent == s.bundle_dir
        assert s.frontend_dist.parent == s.bundle_dir


class TestDefaultDataDirPolicy:
    """打包版默认数据目录优先级：环境变量 > 固定可写 D 盘 > LOCALAPPDATA。"""

    def test_env_override_wins(self, tmp_path, monkeypatch):
        custom = tmp_path / "custom_data"
        monkeypatch.setenv("CAMPUS_DATA_DIR", str(custom))
        assert config_module._default_data_dir() == custom

    def test_prefers_fixed_d_drive_on_windows(self, monkeypatch):
        monkeypatch.delenv("CAMPUS_DATA_DIR", raising=False)
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(config_module, "_is_fixed_windows_drive", lambda _p: True)
        monkeypatch.setattr(config_module.os, "access", lambda _p, _m: True)
        monkeypatch.setattr(Path, "is_dir", lambda self: str(self) == "D:\\")
        assert config_module._default_data_dir() == Path("D:\\") / config_module.APP_SLUG

    def test_falls_back_to_localappdata_when_no_d_drive(self, tmp_path, monkeypatch):
        monkeypatch.delenv("CAMPUS_DATA_DIR", raising=False)
        monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr(config_module, "_is_fixed_windows_drive", lambda _p: False)
        assert config_module._default_data_dir() == tmp_path / config_module.APP_SLUG

