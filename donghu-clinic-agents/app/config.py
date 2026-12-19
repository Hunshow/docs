# -*- coding: utf-8 -*-
"""统一配置加载模块：config.yaml 为基础配置，本地/环境覆盖敏感值。

安全约束：
- 签名密钥和演示账号口令不得提交到 Git；通过未入库的 config.local.yaml
  或环境变量（APP_SECRET_KEY / APP_DEMO_USERS_JSON）注入。
- config.yaml 只保留可公开的运行参数；config.local.yaml 已在 .gitignore 中。
"""
import copy
import json
import os
from functools import lru_cache
from pathlib import Path

import yaml


def _deep_merge(base: dict, override: dict) -> dict:       # 递归合并：基础配置 + 本地覆盖
    """返回合并后的新 dict；列表按整体覆盖，避免意外拼接。"""
    merged = copy.deepcopy(base)                            # 不修改调用方传入的基础配置
    for key, value in (override or {}).items():             # 逐项覆盖
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)   # 嵌套 dict 递归合并
        else:
            merged[key] = copy.deepcopy(value)              # 列表/标量整体替换
    return merged


def _env_bool(name: str, default: bool) -> bool:            # 环境变量布尔值解析
    """读取 1/true/yes/on 或 0/false/no/off；未设置返回 default。"""
    raw = os.environ.get(name)                              # 读取环境变量
    if raw is None or raw.strip() == "":                    # 未设置或空
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:                 # 真值
        return True
    if value in {"0", "false", "no", "off"}:                # 假值
        return False
    raise RuntimeError(f"环境变量 {name} 必须是布尔值（true/false）")


def _load_yaml(path: Path) -> dict:                         # 读取 YAML 文件
    """使用 safe_load 读取；文件不存在由调用方决定是否允许。"""
    with open(path, "r", encoding="utf-8") as f:           # 固定 UTF-8
        value = yaml.safe_load(f) or {}                     # 安全解析，禁用任意对象构造
    if not isinstance(value, dict):
        raise RuntimeError(f"配置文件格式错误（根节点必须是对象）: {path}")
    return value


class Settings:                                             # 配置对象：集中持有全部配置段
    """全局配置对象。

    入参：无（自动从项目根目录读取 config.yaml，并叠加 config.local.yaml、环境变量）。
    出参：实例属性 app/security/ollama/rag/hermes/demo_users/mock_data 均为 dict/list。
    失败行为：主配置缺失、格式非法、密钥缺失或长度不足时抛出 RuntimeError，阻止服务带病启动。
    """

    def __init__(self) -> None:                             # 构造函数：加载配置
        root = Path(__file__).resolve().parent.parent       # 项目根目录
        cfg_path = root / "config.yaml"                     # 基础配置：可公开、随仓库提交
        if not cfg_path.exists():                           # 基础配置必须存在
            raise RuntimeError(f"配置文件不存在: {cfg_path}")
        raw = _load_yaml(cfg_path)                          # 安全读取可公开基础配置

        local_path = root / "config.local.yaml"             # 可选本地/部署覆盖：不得入库
        if local_path.exists():                             # 本地覆盖存在则合并
            raw = _deep_merge(raw, _load_yaml(local_path))

        # 环境变量优先于文件，便于托管平台用 Secret/Environment 注入。
        env_secret = os.environ.get("APP_SECRET_KEY")       # 生产密钥注入入口
        if env_secret:
            raw.setdefault("security", {})["secret_key"] = env_secret
        raw.setdefault("app", {})["debug"] = _env_bool("APP_DEBUG", bool(raw.get("app", {}).get("debug", False)))
        raw["app"]["enable_docs"] = _env_bool("APP_ENABLE_DOCS", bool(raw["app"].get("enable_docs", False)))
        raw["app"]["demo_login_enabled"] = _env_bool(
            "APP_DEMO_LOGIN", bool(raw["app"].get("demo_login_enabled", False))
        )
        env_demo_roles = os.environ.get("APP_DEMO_LOGIN_ROLES")  # 逗号分隔角色白名单
        if env_demo_roles is not None:
            raw["app"]["demo_login_roles"] = [
                item.strip() for item in env_demo_roles.split(",") if item.strip()
            ]

        env_users = os.environ.get("APP_DEMO_USERS_JSON")    # 部署/测试可直接注入账号列表
        if env_users:
            try:
                users = json.loads(env_users)                # JSON 数组
            except json.JSONDecodeError as exc:
                raise RuntimeError("APP_DEMO_USERS_JSON 不是合法 JSON") from exc
            if not isinstance(users, list):
                raise RuntimeError("APP_DEMO_USERS_JSON 必须是账号对象数组")
            raw["demo_users"] = users

        self.app: dict = raw.get("app", {})                  # 应用基础段
        self.security: dict = raw.get("security", {})        # 安全段：密钥/审计/脱敏
        self.ollama: dict = raw.get("ollama", {})            # Ollama 本地模型段
        self.rag: dict = raw.get("rag", {})                  # RAG 知识库段
        self.hermes: dict = raw.get("hermes", {})            # Hermes 智能体段
        self.demo_users: list = raw.get("demo_users", [])   # 演示账号（只应来自本地/环境）
        self.mock_data: dict = raw.get("mock_data", {})     # 模拟数据段
        secret = str(self.security.get("secret_key") or "")  # 签名密钥必须存在
        if not secret:
            raise RuntimeError(
                "security.secret_key 未配置：请在未入库的 config.local.yaml 中设置，"
                "或通过环境变量 APP_SECRET_KEY 注入；不得把真实密钥提交到仓库"
            )
        if len(secret) < 32:                                 # 拒绝明显过短的签名密钥
            raise RuntimeError("APP_SECRET_KEY/security.secret_key 至少需要 32 个字符（建议 64 位随机值）")


@lru_cache(maxsize=1)                                    # 进程内缓存：配置只加载一次
def get_settings() -> Settings:                          # 全局获取配置的统一入口
    """获取全局配置单例。

    入参：无。出参：Settings 实例。
    失败行为：底层配置解析失败时向上抛出 RuntimeError。
    """
    return Settings()
