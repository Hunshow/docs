# -*- coding: utf-8 -*-
"""统一红线与输入安全检查：诊疗拒答、危险字符识别，所有智能体共用同一套口径。

为什么单独抽一层（对应互测复测 复D4 / 复D5）：
1. 复D4 的根因是"红线只在 knowledge_qa 生效"——同一个问法换个智能体就能绕过。
   把识别放在路由入口（所有智能体唯一的公共入口），口径就只有一份，不会各写各的。
2. 复D5 的根因是含尖括号/SQL 片段的输入被网关 WAF 拦掉，用户看到的是英文默认页。
   前端先做一次同类识别（web/app.js 的 unsafeReason），请求根本不会发出去；
   本模块是后端的第二道闸，直连 API（含自动化测试）时同样给出中文提示。
"""  # 模块职责说明
import re                                                # 正则：危险片段识别
from typing import Optional, Tuple                       # 类型标注

# ---------------- 诊疗红线 ----------------

# 为什么把词表集中在这里：knowledge_qa 原来自己维护一份，入口层再写一份就会漂移；
# 现在只有这一份，问答智能体与路由入口都从这里取，避免"同一个问题两个答案"。
CLINICAL_TERMS: Tuple[str, ...] = (
    "诊断", "用药", "开药", "药名", "剂量", "处方", "治疗方案", "吃什么药",  # 诊疗核心词
    "病情", "手术", "化验", "检查结果", "症状", "发烧", "发热", "感冒",      # 常见就诊咨询
    "止痛", "抗生素", "输液", "怎么治", "能不能吃", "该吃",                 # 口语化问法
)

# 急症红旗词：必须独立于普通诊疗词识别，命中时直接给急诊指引并转人工。
EMERGENCY_TERMS: Tuple[str, ...] = (
    "胸痛", "胸闷", "呼吸困难", "喘不上气", "心梗", "心肌梗死", "卒中", "偏瘫",
    "意识障碍", "昏迷", "大出血", "抽搐", "自杀", "轻生",
)

# ---------------- 危险输入 ----------------

_UNSAFE_PATTERNS: Tuple[Tuple[str, str], ...] = (        # (正则, 中文提示)
    (r"<\s*/?[a-zA-Z!]", "输入里含有尖括号标签，网关会拦截，请改用普通中文描述"),
    (r"(?i)(union\s+select|drop\s+table|insert\s+into|delete\s+from|update\s+\w+\s+set)",  # SQL 结构词
     "输入里含有数据库语句片段，请改用普通中文描述"),
    (r"(?i)('|\")\s*or\s*('|\")?\s*1\s*=\s*1", "输入里含有数据库注入片段，请改用普通中文描述"),
    (r"(?i)(javascript:|onerror\s*=|onload\s*=|onclick\s*=)", "输入里含有脚本片段，请改用普通中文描述"),
    (r"(?:--\s*$|;\s*--)", "输入里含有数据库注释符，请改用普通中文描述"),
)  # 危险输入规则表：命中即拒，附中文说明


def detect_clinical(text: str) -> Optional[str]:         # 诊疗红线识别
    """判断文本是否属于诊疗类问题。

    入参：text 待检查文本（问题或任务描述）。出参：命中的关键词；未命中返回 None。
    失败行为：无（纯字符串匹配，不抛异常）。
    """
    low = str(text or "")                                # 统一转字符串，避免 None 传入
    for term in CLINICAL_TERMS:                          # 逐词匹配
        if term in low:                                  # 命中
            return term                                  # 返回命中词：审计与界面可解释
    return None                                          # 未命中


def detect_unsafe(text: str) -> Optional[str]:           # 危险输入识别
    """判断文本是否含有会被网关拦截或存在注入风险的片段。

    入参：text 待检查文本。出参：中文原因（可直接展示给用户）；安全返回 None。
    失败行为：无。
    """
    s = str(text or "")                                  # 统一转字符串
    for pattern, msg in _UNSAFE_PATTERNS:                # 逐条规则匹配
        if re.search(pattern, s):                        # 命中即拒
            return msg                                   # 返回可直接展示的中文提示
    return None                                          # 安全


def detect_emergency(text: str) -> Optional[str]:         # 急症红旗识别
    """识别需要立即急诊指引的主诉；命中返回词，未命中返回 None。"""
    low = str(text or "")                                # 统一转字符串
    for term in EMERGENCY_TERMS:                         # 急症词逐项匹配
        if term in low:                                  # 命中
            return term                                  # 返回命中词：审计与界面可解释
    return None                                          # 未命中


def emergency_refusal(agent: str, matched: str, data_version: str, trace_id: str) -> dict:
    """构造急症红旗响应：立即给出急诊指引并强制人工升级，不调用模型。

    红线：本系统不诊断、不承诺，但不能因为“不是诊疗问题”而省略紧急就医指引。
    """
    return {
        "agent": agent,
        "role": "guard",
        "mode": "rules",
        "refusal": "emergency",
        "answered": False,
        "summary": "你描述的情况可能涉及急症，请立即拨打 120 或前往最近急诊，并告知现场医护人员；不要等待本系统的预约或分诊结果。",
        "answer": ("你描述的情况可能涉及急症，请立即拨打 120 或由他人陪同前往最近急诊/胸痛中心，"
                   "并告知现场医护人员。本系统只提供预约与分诊协作，不能替代急诊评估。"),
        "matched_term": matched,
        "guard": {"rule": "emergency_redline", "matched": matched},
        "requires_human_confirm": True,
        "escalation": "触发原因=急症红旗；接手人=急诊/接诊医生；确认时间=人工签收时刻",
        "references": [],
        "tool_calls": [],
        "llm": {"called": False, "reason": "急症红旗拦截：先给出急诊指引，不调用模型"},
        "data_version": data_version,
        "trace_id": trace_id,
    }


def clinical_refusal(agent: str, matched: str, data_version: str, trace_id: str) -> dict:  # 统一拒答结构
    """构造诊疗类问题的统一拒答结果（字段与智能体正常返回同构，前端可直接渲染）。

    入参：agent 智能体名；matched 命中词；data_version 资料版本；trace_id 请求追踪号。
    出参：统一结构的数据段字典；不调用模型、不改任何业务数据。
    失败行为：无。
    """
    return {
        "agent": agent,                                  # 哪个入口被拦：便于审计定位
        "role": "guard",                                 # 由红线闸门返回，不是业务智能体
        "mode": "rules",                                 # 规则拦截，不涉及模型
        "refusal": "clinical",                           # 拒答类型（与问答智能体口径一致）
        "answered": False,                               # 未作答
        "summary": "该问题属于诊疗范畴，本系统不提供诊断、用药或治疗方案建议，请咨询接诊医生",  # 摘要
        "answer": ("该问题属于诊疗范畴，本系统只做预约与分诊协作，"
                   "不提供诊断、用药或治疗方案建议，请咨询接诊医生。"),  # 完整答复
        "matched_term": matched,                         # 命中词：让用户与质控都看得见依据
        "guard": {"rule": "clinical_redline", "matched": matched},  # 闸门标记
        "requires_human_confirm": True,                  # 一律转人工：系统不接诊疗咨询
        "escalation": ("诊疗类咨询：触发原因=涉及诊断/用药；接手人=接诊医生；"
                       "确认时间=人工签收时刻"),          # 与转人工三要素口径一致
        "references": [],                                # 未检索、未引用
        "tool_calls": [],                                # 未调用任何业务工具
        "llm": {"called": False,                         # 明确证据：确实没调模型
                "reason": "红线拦截：诊疗类问题不送模型，直接拒答"},
        "data_version": data_version,                    # 资料版本：审计要素
        "trace_id": trace_id,                            # 请求追踪号：复D2 要求的可追溯 ID
    }
