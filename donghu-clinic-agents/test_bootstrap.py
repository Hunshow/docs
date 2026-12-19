# -*- coding: utf-8 -*-
"""测试引导：在任何 `from main import app` 之前设置测试专用环境变量。

测试脚本不应依赖提交在仓库里的口令。这里为每次测试运行生成随机密钥和随机
测试账号口令；账号仍使用固定用户名/角色，便于断言审计与人工确认人。
"""
import json
import os
import secrets

_USERS = [
    {"username": "patient01", "password": secrets.token_urlsafe(18), "role": "patient", "display_name": "张三"},
    {"username": "nurse01", "password": secrets.token_urlsafe(18), "role": "nurse", "display_name": "林亦舟"},
    {"username": "doctor01", "password": secrets.token_urlsafe(18), "role": "dept_staff", "display_name": "王济民"},
    {"username": "admin01", "password": secrets.token_urlsafe(18), "role": "admin", "display_name": "系统管理员"},
    {"username": "demo_admin", "password": secrets.token_urlsafe(18), "role": "demo_admin", "display_name": "测试管理员"},
]

# 外部若已配置真实测试环境，优先使用外部密钥/账号；但安全默认项固定关闭，保证回归可判定。
if not os.environ.get("APP_SECRET_KEY"):
    os.environ["APP_SECRET_KEY"] = secrets.token_urlsafe(48)
if not os.environ.get("APP_DEMO_USERS_JSON"):
    os.environ["APP_DEMO_USERS_JSON"] = json.dumps(_USERS, ensure_ascii=False)
os.environ["APP_DEBUG"] = "false"
os.environ["APP_ENABLE_DOCS"] = "false"
os.environ["APP_DEMO_LOGIN"] = "false"
os.environ["APP_DEMO_LOGIN_ROLES"] = ""

PASSWORDS = {u["username"]: u["password"] for u in json.loads(os.environ["APP_DEMO_USERS_JSON"])}
