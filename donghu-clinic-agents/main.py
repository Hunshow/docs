# -*- coding: utf-8 -*-
"""服务入口：创建 FastAPI 应用、挂载路由、注册审计中间件，本地启动。"""  # 模块职责说明
from fastapi import FastAPI, Request                      # 应用与请求对象
from fastapi.staticfiles import StaticFiles               # 静态资源挂载（前端页面本地加载）
from fastapi.responses import RedirectResponse            # /ui 兼容重定向
from pathlib import Path                                  # 定位 web 目录
from fastapi.exceptions import RequestValidationError     # 参数校验异常（422 的来源）
from starlette.exceptions import HTTPException as StarletteHTTPException  # HTTP 异常（404 等）
from app.config import get_settings                       # 统一配置
from app.response import ok_response, err_response        # 统一响应
from app.security.audit import audit                      # 审计留痕
from app.api.routes import (router_auth, router_patient, router_staff,  # 业务路由
                            router_agents, router_admin)  # 业务路由（续）
from app.rag.kb import get_kb                             # 知识库（启动时预热索引）
from app.hermes.engine import llm_status                  # 本地模型状态（健康检查暴露可用性）


def create_app() -> FastAPI:                              # 应用工厂
    """创建并配置 FastAPI 应用。

    入参：无。出参：配置完成的 FastAPI 实例。
    失败行为：配置非法时 get_settings 抛 RuntimeError，阻止启动。
    """
    settings = get_settings()                             # 读取配置
    docs_enabled = bool(settings.app.get("enable_docs", False))  # 文档默认关闭，避免公开内部接口面
    app = FastAPI(                                        # 创建应用
        title=settings.app.get("name", "门诊协作智能体系统"),
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )
    app.include_router(router_auth)                       # 挂载认证路由
    app.include_router(router_patient)                    # 挂载患者路由
    app.include_router(router_staff)                      # 挂载医护路由
    app.include_router(router_agents)                     # 挂载智能体路由
    app.include_router(router_admin)                      # 挂载管理员路由

    @app.exception_handler(RequestValidationError)        # 统一校验异常处理：422 必须收敛为统一结构——规范硬要求
    async def on_validation_error(request: Request, exc: RequestValidationError):  # 处理校验失败
        """把 FastAPI 参数校验异常转换为统一响应结构。

        入参：request 请求；exc 校验异常。出参：统一错误 JSONResponse（400）。
        失败行为：无。
        说明：复测指出"超长文本只回一句通用的参数错误"，用户不知道该怎么办；
              这里按错误类型给出可操作的中文提示，同时仍不回传内部字段明细。
        """
        msg = "请求参数不完整或格式错误"                    # 默认提示
        for err in exc.errors():                          # 逐条看校验错误类型
            etype = str(err.get("type", ""))              # 错误类型标识
            if "too_long" in etype:                       # 超长：说清上限与做法
                msg = "输入内容过长（任务描述上限 1000 字、理由上限 500 字），请精简后重试"
                break                                     # 命中即用这条提示
            if "missing" in etype:                        # 缺字段
                msg = "缺少必填字段，请检查后重试"           # 明确缺字段
        return err_response("VALIDATION_ERROR", msg, 400)  # 统一错误码

    @app.exception_handler(StarletteHTTPException)        # 统一 HTTP 异常处理（404 等）
    async def on_http_error(request: Request, exc: StarletteHTTPException):  # 处理 HTTP 异常
        """把框架 HTTP 异常转换为统一响应结构。

        入参：request 请求；exc HTTP 异常。出参：统一错误 JSONResponse。
        失败行为：无。
        """
        code = "NOT_FOUND" if exc.status_code == 404 else "HTTP_ERROR"  # 错误码映射
        return err_response(code, str(exc.detail), exc.status_code)  # 统一结构返回

    @app.exception_handler(Exception)                     # 兜底异常：任何未捕获异常都收敛为统一结构
    async def on_unhandled(request: Request, exc: Exception):  # 处理兜底异常
        """把未捕获异常收敛为统一 500 响应并留痕。

        入参：request 请求；exc 异常。出参：统一错误 JSONResponse（500）。
        失败行为：不回传堆栈——避免内部实现与路径泄露。
        """
        audit(actor="system", role="middleware", action="ERROR",  # 异常也要留痕
              resource=f"{request.method} {request.url.path}",   # 方法+路径
              detail={"error": type(exc).__name__},             # 只记异常类型，不记堆栈与入参
              decision="HTTP_500")                              # 结论
        return err_response("INTERNAL_ERROR", "服务内部异常，已记录；请稍后重试或转人工", 500)  # 友好提示

    @app.get("/api/health", tags=["system"])              # 健康检查接口
    def health():                                         # 处理健康检查
        """健康检查：返回服务、知识库与本地模型状态。

        入参：无。出参：统一结构，data 含状态、分块数、模型是否可用。
        失败行为：无（模型不可用只影响 llm.available，不影响接口本身）。
        """
        kb = get_kb()                                     # 取知识库（惰性构建）
        return ok_response({"status": "UP",               # 服务状态
                            "kb_chunks": len(kb.chunks),  # 知识分块数
                            "graph_triples": len(kb.graph.triples),  # 图谱三元组数
                            "llm": llm_status(force=True)})  # 模型可用性：测试"真实调用"时先看这里

    # ---------------- MVP 演示界面 ----------------
    web_dir = Path(__file__).resolve().parent / "web"      # 前端静态目录（与 main.py 同级）
    if web_dir.exists():                                  # 目录存在才挂载，避免环境缺失导致启动失败
        # 根路径直接返回演示首页（200），不再 307 跳转。
        # 原因：分享链接的自动化核验抓取不会保留跳转所需的 cookie，
        # 307 -> /ui/ 会让它卡在 403；直接出页面即可一次请求拿到内容。
        # 保留 /ui 挂载以兼容已发出去的旧链接，两者指向同一份静态文件。
        @app.get("/ui", include_in_schema=False)           # /ui 无尾斜杠：复测提到会 404，这里补一次显式重定向
        def ui_redirect():                                 # 处理兼容路径
            """把 /ui 重定向到 /ui/，避免旧链接少写一个斜杠就 404。

            入参：无。出参：307 重定向响应。失败行为：无。
            """
            return RedirectResponse(url="/ui/", status_code=307)  # 307 保留方法与语义

        app.mount("/ui", StaticFiles(directory=str(web_dir), html=True), name="ui")  # 兼容旧地址 /ui/
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="ui-root")  # 根路径直达首页

    @app.middleware("http")                               # 注册 HTTP 中间件
    async def audit_middleware(request: Request, call_next):  # 请求级审计中间件
        """中间件：记录每个请求的方法与路径（不含任何请求体内容，防敏感信息入审计）。

        入参：request 请求；call_next 下游处理。出参：响应。
        失败行为：审计失败不影响请求处理——留痕尽力而为，业务优先。
        """
        response = await call_next(request)               # 先放行业务处理
        audit(actor="system", role="middleware",          # 系统级留痕
              action="HTTP",                              # 动作类型
              resource=f"{request.method} {request.url.path}",  # 方法+路径（不含 query/body，避免敏感信息入档）
              decision=f"HTTP_{response.status_code}")    # 记录响应码
        return response                                   # 返回响应

    @app.middleware("http")                               # 安全响应头中间件（放在审计外层）
    async def security_headers_middleware(request: Request, call_next):
        """为所有响应添加基础安全头；HTTPS 请求追加 HSTS，API 响应禁止缓存。"""
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        if not docs_enabled:                              # 文档关闭时使用严格 CSP；开启文档时框架文档页需外部资源
            response.headers.setdefault(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; connect-src 'self'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'",
            )
        proto = (request.headers.get("x-forwarded-proto", "") or "").split(",")[0].strip().lower()
        if proto == "https" or request.url.scheme == "https":  # 仅 HTTPS 下发 HSTS
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.url.path.startswith("/api/"):          # 认证/业务 API 不缓存
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    return app                                            # 返回应用

app = create_app()                                        # 模块级应用实例（uvicorn 入口）

if __name__ == "__main__":                                # 直接运行入口
    import os                                             # 读取平台注入的环境变量 PORT
    import uvicorn                                        # 引入 ASGI 服务器
    s = get_settings()                                    # 读配置
    # 关键逻辑：托管平台只注入 PORT，且必须绑定 0.0.0.0 才能被反向代理访问；本地运行则坚持回环地址
    # 之所以按“有无 PORT 环境变量”分流，是为了不破坏“数据本地保存、不对外暴露”的红线：
    # 只有部署方（平台）显式注入 PORT 时才打开对外监听，本机双击运行时绝不会意外暴露到局域网
    env_port = os.environ.get("PORT")                     # 平台注入的端口（本地运行时为空）
    if env_port:                                          # 托管环境：必须对外监听
        host, port = "0.0.0.0", int(env_port)             # 绑定全部网卡 + 平台指定端口
    else:                                                 # 本地环境：保持仅本机可访问
        host = s.app.get("host", "127.0.0.1")             # 监听地址来自配置（本地回环）
        port = int(s.app.get("port", 8310))               # 端口来自配置
    uvicorn.run(app, host=host, port=port)                # 启动服务（配置驱动，代码零硬编码地址）
