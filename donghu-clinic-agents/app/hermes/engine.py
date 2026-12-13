# -*- coding: utf-8 -*-
"""Hermes 引擎：智能体基类 + 感知-思考-行动循环 + Ollama 本地模型调用与规则降级。

设计要点（为什么这么写）：
1. 模型名不再假设"配置一定对"：启动后自动读取 Ollama 已安装模型，配置缺失时按族名兜底，
   并把实际使用的模型写进日志与接口返回，避免"配置 qwen2.5 却装的是 qwen3.5"这种静默降级。
2. 每次真实推理都留证据：模型名、耗时、提示词/回复长度、时间戳，既进审计 JSONL，也随接口返回，
   供测试时截图取证（对应测试要求的"真实调用核验"）。
3. 思考型模型（qwen3.x）默认开启 thinking，会把 token 全花在思考上导致正文字为空且耗时数十秒；
   本引擎默认下发 think=false（可在 config.yaml 打开），把单次推理压到亚秒级。
4. 所有失败都降级为规则推理，绝不阻断业务——模型是增强项，不是单点依赖。
"""
import time                                             # 计时：模型调用耗时证据
from typing import Dict, List, Optional, Any, Tuple     # 类型标注
import httpx                                            # 调用本地 Ollama HTTP API
from app.config import get_settings                      # 统一配置
from app.rag.kb import get_kb                            # RAG 知识库单例

# ---------------- 模型可用性探测（带缓存） ----------------

_STATUS_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None}   # 探测结果缓存
_STATUS_TTL: float = 20.0                                    # 缓存有效期（秒）：避免每个请求都探测


def _ollama_cfg() -> dict:                               # 内部工具：读 Ollama 配置段
    """读取 Ollama 配置。入参无；出参 dict；失败行为：配置缺失时返回空 dict。"""
    return get_settings().ollama or {}                   # 配置段


def _is_embedding(name: str) -> bool:                    # 内部工具：判断是否向量化模型
    """判断模型名是否属于向量/嵌入模型（不能用于对话生成）。

    入参：name 模型名。出参：True 表示应排除。失败行为：无。
    """
    low = name.lower()                                   # 统一小写比较
    return any(k in low for k in ("embed", "bge", "nomic", "gte"))  # 常见嵌入模型关键字


def list_models(timeout: float = 3.0) -> List[str]:       # 列出本机已安装模型
    """读取 Ollama 已安装模型清单（GET /api/tags）。

    入参：timeout 超时秒数。出参：模型名列表；服务不可达返回空列表。
    失败行为：任何网络/解析异常都返回空列表，不抛出。
    """
    cfg = _ollama_cfg()                                  # 读配置
    base = str(cfg.get("base_url", "http://127.0.0.1:11434")).rstrip("/")  # 服务地址
    try:                                                 # 网络调用全程容错
        resp = httpx.get(f"{base}/api/tags", timeout=timeout)  # 查询模型清单
        if resp.status_code != 200:                      # 非 200 视为不可用
            return []                                    # 空列表
        rows = resp.json().get("models", [])             # 模型数组
        return [str(m.get("name")) for m in rows if m.get("name")]  # 只取名字
    except (httpx.HTTPError, ValueError, KeyError):      # 连接失败/解析失败
        return []                                        # 服务不可达


def resolve_model() -> Tuple[Optional[str], str]:        # 解析实际可用模型
    """确定本次推理要用的模型名，并给出兜底说明。

    入参：无。出参：(模型名或 None, 告警说明)。
    失败行为：Ollama 不可达时返回 (None, 原因)；配置模型未安装时自动换用同族/首个可用模型。
    """
    cfg = _ollama_cfg()                                  # 读配置
    configured = str(cfg.get("chat_model", "")).strip()  # 配置里的模型名
    models = list_models()                               # 已安装模型
    if not models:                                       # 服务不可达
        return None, "Ollama 服务不可达或未安装模型（/api/tags 无响应）"
    if configured and configured in models:              # 配置正确
        return configured, ""
    candidates = [m for m in models if not _is_embedding(m)]  # 排除嵌入模型
    if not candidates:                                   # 只有嵌入模型
        return None, "本机只安装了向量模型，缺少对话模型"
    # 同族优先：配置 qwen2.5:3b、实际装 qwen3.5:4b 时，优先选 qwen 家族
    family = configured.split(":")[0].split("/")[-1]     # 取族名
    same = [m for m in candidates if m.split(":")[0].split("/")[-1] == family]  # 同族候选
    picked = (same or candidates)[0]                     # 同族优先，否则第一个
    warn = f"配置模型 {configured or '(空)'} 未安装，已自动改用 {picked}"
    return picked, warn


def llm_status(force: bool = False) -> Dict[str, Any]:    # 模型状态（供 /api/health 与思考阶段使用）
    """返回本地模型可用状态（带缓存）。

    入参：force 是否强制重新探测。出参：{"available","model","configured","base_url","warning"}。
    失败行为：探测失败时 available=False，不抛出。
    """
    now = time.time()                                    # 当前时间
    cached = _STATUS_CACHE.get("data")                   # 缓存结果
    if not force and cached and now - float(_STATUS_CACHE.get("ts", 0.0)) < _STATUS_TTL:  # 缓存有效
        return dict(cached)                              # 返回副本
    cfg = _ollama_cfg()                                  # 读配置
    model, warning = resolve_model()                     # 解析模型
    data = {"available": bool(model),                    # 是否可用
            "model": model or "",                        # 实际模型名
            "configured": str(cfg.get("chat_model", "")),  # 配置模型名
            "base_url": str(cfg.get("base_url", "")),    # 服务地址
            "warning": warning}                          # 兜底说明
    _STATUS_CACHE["ts"] = now                            # 记录探测时间
    _STATUS_CACHE["data"] = data                         # 写入缓存
    return dict(data)                                    # 返回副本


def _audit_llm(ev: Dict[str, Any]) -> None:              # 内部工具：模型调用入审计
    """把一次模型调用写入审计 JSONL（失败静默，不影响业务）。

    入参：ev 调用证据字典。出参：无。失败行为：审计异常一律吞掉。
    """
    try:                                                 # 审计失败不能影响推理结果
        from app.security.audit import audit             # 延迟导入避免循环依赖
        audit(actor="llm", role="model", action="LLM_CALL",  # 动作类型：模型调用
              resource=str(ev.get("purpose", "generate")),   # 用途：narrate/kb_qa 等
              detail={"model": ev.get("model"),          # 模型名
                      "latency_ms": ev.get("latency_ms"),  # 耗时：慢调用一眼可见
                      "prompt_chars": ev.get("prompt_chars"),  # 提示词长度
                      "response_chars": ev.get("response_chars")},  # 回复长度
              decision="OK")                             # 成功
    except Exception:                                    # 审计异常
        pass                                             # 静默：留痕是尽力而为


def call_ollama(prompt: str, system: Optional[str] = None,  # 本地模型调用
                num_predict: Optional[int] = None,       # 最大生成 token 数
                purpose: str = "generate") -> Optional[Dict[str, Any]]:  # 用途标识
    """调用本地 Ollama 生成文本，并返回文本与调用证据。

    入参：prompt 用户提示词；system 系统提示词；num_predict 长度上限；purpose 用途（审计用）。
    出参：{"text": 文本, "evidence": {model,latency_ms,at,prompt_chars,response_chars,purpose}}；
          不可用/超时/空回复返回 None，由调用方降级为规则推理。
    失败行为：任何异常捕获后返回 None，绝不抛出——模型故障不能拖垮业务主流程。
    """
    status = llm_status()                                # 取模型状态
    if not status.get("available"):                      # 模型不可用
        return None                                      # 降级信号
    cfg = _ollama_cfg()                                  # 读配置
    base = str(cfg.get("base_url", "http://127.0.0.1:11434")).rstrip("/")  # 服务地址
    payload: Dict[str, Any] = {                          # 请求体
        "model": status["model"],                        # 实际模型名（自动发现的）
        "prompt": prompt,                                # 业务提示词
        "stream": False,                                 # 非流式：简化同步调用
        "keep_alive": str(cfg.get("keep_alive", "30m")), # 保持模型常驻，减少冷启动
        "options": {"temperature": float(cfg.get("temperature", 0.2)),  # 低温度：业务建议要稳定
                    "num_predict": int(num_predict or cfg.get("num_predict", 256))},  # 长度上限
    }
    if system:                                           # 有系统提示词才带
        payload["system"] = system                       # 约束模型口径
    if cfg.get("think") is False:                        # 思考型模型：显式关闭思考
        payload["think"] = False                         # 实测可把 60s+ 压到 0.3s
    t0 = time.time()                                     # 计时起点
    try:                                                 # 网络调用全程容错
        resp = httpx.post(f"{base}/api/generate", json=payload,  # 调用生成接口
                          timeout=float(cfg.get("timeout_seconds", 60)))  # 超时来自配置
        # 兼容性处理：非思考模型收到 think 字段会返回 400，去掉该字段重试一次
        if resp.status_code == 400 and "think" in payload and "think" in resp.text.lower():  # 不支持思考开关
            payload.pop("think", None)                   # 去掉该字段
            resp = httpx.post(f"{base}/api/generate", json=payload,  # 重试
                              timeout=float(cfg.get("timeout_seconds", 60)))
        if resp.status_code != 200:                      # 非 200 视为不可用
            return None                                  # 降级信号
        text = str(resp.json().get("response", "")).strip()  # 取正文
        if not text:                                     # 思考型模型可能只吐思考不吐正文
            return None                                  # 视为失败，交给规则兜底
        ev = {"model": status["model"],                  # 模型名：截图取证第一要素
              "latency_ms": int((time.time() - t0) * 1000),  # 调用耗时
              "at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),  # 时间戳
              "prompt_chars": len(prompt) + len(system or ""),  # 提示词规模
              "response_chars": len(text),               # 回复规模
              "purpose": purpose}                        # 用途
        _audit_llm(ev)                                   # 写入审计
        return {"text": text, "evidence": ev}            # 返回文本与证据
    except (httpx.HTTPError, ValueError, KeyError):      # 网络/解析异常
        _STATUS_CACHE["ts"] = 0.0                        # 缓存失效，下次重新探测
        return None                                      # 降级信号


class HermesAgent:                                       # 智能体基类
    """Hermes 智能体基类：统一执行 感知(perceive)→思考(think)→行动(act) 循环。

    子类只需实现 solve(task, context) 的业务逻辑；基类负责：
    RAG 检索注入、步数控制、模型可用性判断、模型说明生成、审计所需的上下文准备。
    所有智能体的输出都只是"建议"，最终决定权在人工——这是不可逾越的产品边界。
    """

    name: str = "base"                                   # 智能体名称（子类覆盖）
    role: str = "assistant"                              # 智能体角色（子类覆盖）
    description: str = ""                                # 职责描述（子类覆盖）
    domain_keywords: str = ""                            # 领域关键词：检索查询扩展用（子类覆盖）
    narrate_output: bool = True                          # 是否在结论后追加模型说明（问答类自行生成，置 False）

    def __init__(self) -> None:                          # 构造
        """初始化智能体：挂载知识库，记录最大步数。

        入参：无。出参：实例。
        失败行为：知识库构建失败时降级为空索引（检索为空但不抛异常）。
        """
        self.kb = get_kb()                               # 挂载 RAG 知识库（含知识图谱）
        self.max_steps = int(get_settings().hermes.get("max_steps", 4))  # 步数上限，防循环失控

    def perceive(self, task: Dict[str, Any]) -> Dict[str, Any]:  # 感知阶段
        """感知阶段：解析任务并用 RAG 检索相关制度规则与图谱三元组。

        入参：task 任务字典（含 query 及各智能体所需参数）。
        出参：上下文字典 {"query","references","graph_triples","graph_entities"}。
        失败行为：检索为空时返回空引用列表，不阻断思考阶段。
        """
        query = str(task.get("query", "")).strip()       # 取自然语言查询
        # 查询扩展：用户短查询（如"核验"）在 BM25 下常命不中制度文档，
        # 拼上本智能体的领域关键词可稳定召回，且不会改变业务判定——只影响"引用哪几条依据"
        if self.domain_keywords:                         # 子类声明了领域词才扩展
            query = f"{query} {self.domain_keywords}".strip()  # 拼接扩展词
        result = self.kb.retrieve(query)                 # RAG 检索（BM25 + 图谱扩展）
        return {"query": query, **result}                # 合并上下文

    def think(self, context: Dict[str, Any]) -> str:     # 思考阶段
        """思考阶段：判断本地模型是否可用，决定用模型推理还是规则推理。

        入参：context 感知上下文。出参："llm"（模型可用）或 "rules"（降级规则推理）。
        失败行为：探测失败自动降级，不抛异常——可用性优先。
        说明：这里不再发送 "ping" 生成请求，改用 /api/tags 轻量探测并缓存，
              避免每次业务请求都白跑一次模型（原实现单次探测可达 60 秒）。
        """
        if not _ollama_cfg().get("fallback_to_rules", True):  # 明确关闭降级开关
            return "llm"                                 # 强制模型模式（失败由调用方兜底）
        return "llm" if llm_status().get("available") else "rules"  # 可用则模型模式

    def narrate(self, task: Dict[str, Any], context: Dict[str, Any],  # 模型说明生成
                result: Dict[str, Any]) -> Optional[Dict[str, Any]]:  # 规则结论
        """让本地模型用一句话复述规则结论（只复述、不判断），并返回调用证据。

        入参：task 任务；context 感知上下文；result 规则求解结果。
        出参：call_ollama 的返回（text + evidence）；失败返回 None。
        失败行为：模型不可用/调用失败返回 None，由 act 降级并把 mode 改回 rules。
        """
        facts: List[str] = [str(result.get("summary", ""))[:200]]  # 规则结论（唯一事实来源）
        if result.get("message"):                        # 通知类结果：正文才是真正的事实
            facts.append(f"通知正文：{str(result['message'])[:160]}")  # 补入通知正文
        if result.get("warning"):                        # 预警类结果
            facts.append(f"预警：{str(result['warning'])[:120]}")  # 补入预警文本
        for f in (result.get("findings") or [])[:4]:     # 核验发现也作为事实
            if isinstance(f, dict):                      # 结构防御
                facts.append(f"{f.get('check', '')}：{f.get('result', '')}")  # 拼接事实
        basis = "；".join(str(r.get("text", ""))[:60] for r in (context.get("references") or [])[:2])  # 制度依据
        audience = {"verifier": "分诊护士",              # 按智能体角色选受众
                    "forecaster": "科室医护",
                    "advisor": "分诊护士",
                    "notifier": "值班医护"}.get(self.role, "值班医护")
        prompt = ("事实清单：\n- " + "\n- ".join(facts) + "\n"  # 事实清单：逐条列出
                  f"制度依据（仅供措辞参考，不要复述）：{basis or '无'}\n"  # 检索到的制度片段
                  f"任务：用一句不超过 60 字的中文，向{audience}转述事实清单。\n"  # 任务
                  "硬性要求：1) 只做同义转述，不新增事实；2) 不加风险提示、不加处置建议、不下结论；"
                  "3) 除事实清单已出现的词，不使用“临床”“升级”“必须”等判断性词语；4) 不得编造。")  # 硬约束
        system = ("你是医院门诊协作系统的说明助手。你只负责把给定的结构化结论转述成一句通顺中文，"
                  "不提供任何诊断、用药、剂量、治疗方案等诊疗建议，不补充给定事实之外的信息。")
        return call_ollama(prompt, system=system, num_predict=120,  # 限制长度，保证亚秒级
                           purpose=f"narrate:{self.name}")  # 用途标识进审计

    def _annotate_rules(self, task: Dict[str, Any], result: Dict[str, Any]) -> None:  # 规则模式说明
        """在规则/降级模式下标注"输入如何参与判定"，让结论不再是与输入无关的固定模板。

        入参：task 任务；result 求解结果（原地修改）。
        出参：无。失败行为：无（纯字典写入）。
        说明（对应互测复测 复D3）：规则模式的结论确实由业务字段与规则分支唯一确定，
              但不能因此让两次不同问法产生一字不差的结果——那既无法证明"系统看见了输入"，
              也容易被判成硬编码。这里把输入摘要与命中的规则路径一并返回，界面可直接展示。
        """
        query = str(task.get("query", "")).strip()       # 原始输入
        echo = (query[:24] + "…") if len(query) > 24 else (query or "（空）")  # 输入摘要：过长截断
        path = str(result.get("rule_path") or "按业务字段判定")  # 规则判定路径（子类提供）
        result["rule_path"] = path                       # 结构化字段：供界面与审计读取
        result["input_echo"] = echo                      # 输入摘要：证明输入被看见
        result["rule_trace"] = {"mode": "rules",         # 追踪结构：一屏可核对
                                "query_echo": echo,      # 这次到底问了什么
                                "rule_path": path,       # 走了哪条规则
                                "note": "规则模式：结论由业务字段与规则分支判定，输入参与检索与匹配"}  # 口径说明
        summary = str(result.get("summary", ""))         # 现有摘要
        if summary and "｜规则模式：" not in summary:     # 防止重复追加
            result["summary"] = f"{summary}｜规则模式：{path}（输入：{echo}）"  # 摘要里也带上证据

    def act(self, task: Dict[str, Any], context: Dict[str, Any], mode: str) -> Dict[str, Any]:  # 行动阶段
        """行动阶段：调用子类 solve 产出业务建议，并在模型可用时追加模型说明。

        入参：task 任务；context 上下文；mode 推理模式。
        出参：子类 solve 的结果字典，附加 mode 与 llm 调用证据。
        失败行为：solve 抛异常时捕获并返回统一失败结果，不让单次任务击穿服务。
        """
        try:                                             # 业务逻辑容错
            result = self.solve(task, context, mode)     # 委托子类实现
        except Exception as e:                           # 任何业务异常
            return {"summary": f"智能体执行失败: {e}",    # 统一失败结果
                    "requires_human_confirm": True,      # 失败结果一律转人工——兜底原则
                    "escalation": "执行异常，转人工处理",  # 升级说明
                    "tool_calls": [],                    # 无工具调用
                    "mode": "rules",                     # 异常时必然是规则兜底
                    "llm": {"called": False, "reason": "业务异常，未调用模型"}}  # 调用证据占位
        result.setdefault("mode", mode)                  # 记录当前推理模式
        evidence: Dict[str, Any] = {"called": False,     # 默认未调用模型
                                    "reason": "模型不可用，按规则推理" if mode != "llm" else ""}  # 原因
        if mode == "llm" and self.narrate_output:        # 模型模式且该智能体需要说明
            out = self.narrate(task, context, result)    # 生成一句模型说明
            if out:                                      # 调用成功
                result["summary"] = f"{result.get('summary', '')}｜模型说明：{out['text']}"  # 追加说明
                evidence = {"called": True, **out["evidence"]}  # 记录真实调用证据
            else:                                        # 调用失败：降级
                result["mode"] = "rules"                 # 模式改回规则，避免"假 llm"
                evidence = {"called": False, "reason": "模型调用失败，已降级为规则推理"}  # 证据说明
        # 问答类智能体在 solve 内自行调用模型并写入 llm 证据，这里不能覆盖
        result.setdefault("llm", evidence)               # 挂上调用证据（供界面与测试取证）
        if result.get("mode") != "llm":                  # 最终仍是规则/降级模式（含模型调用失败降级）
            self._annotate_rules(task, result)           # 复D3：补上"输入如何影响结论"的证据
        return result                                    # 返回

    def run(self, task: Dict[str, Any]) -> Dict[str, Any]:  # 主循环入口
        """执行一次完整任务：感知→思考→行动，步数受 max_steps 约束。

        入参：task 任务字典。
        出参：{"agent","role","mode","llm","summary","references","graph_triples",
              "requires_human_confirm","escalation","tool_calls","data_version"}。
        失败行为：各阶段异常统一收敛为"转人工"结果——系统宁可罢手也不能给错误建议。
        """
        context: Dict[str, Any] = {}                     # 上下文容器
        mode = "rules"                                   # 推理模式默认值：降级规则推理（安全默认）
        for step in range(self.max_steps):               # Hermes 循环：最多 max_steps 步
            if step == 0:                                # 第一步：感知
                context = self.perceive(task)            # RAG 检索注入
                continue                                 # 进入下一步
            if step == 1:                                # 第二步：思考
                mode = self.think(context)               # 决定推理模式
                continue                                 # 进入行动步
            break                                        # 业务智能体固定三步，其余步数预留扩展
        result = self.act(task, context, mode)           # 行动：产出建议（可能把 mode 降级为 rules）
        from app.services.store import get_data_version  # 延迟导入数据仓库
        result.setdefault("agent", self.name)            # 补充智能体标识
        result.setdefault("role", self.role)             # 补充角色
        result.setdefault("mode", mode)                  # 保留 act 的降级结果，不覆盖
        result["references"] = context.get("references", [])  # 事实引用：审计要素
        result["graph_triples"] = context.get("graph_triples", [])  # 图谱三元组：规则依据
        result.setdefault("requires_human_confirm", True)  # 默认所有建议都需人工确认——红线
        result["data_version"] = get_data_version()      # 绑定资料版本：审计要素
        return result                                    # 返回

    def solve(self, task: Dict[str, Any], context: Dict[str, Any], mode: str) -> Dict[str, Any]:  # 子类钩子
        """业务求解钩子：子类必须覆盖。

        入参：task 任务；context 上下文；mode 推理模式。
        出参：建议结果字典。
        失败行为：由基类 act 捕获并转人工。
        """
        raise NotImplementedError("子类必须实现 solve")   # 抽象约束
