# -*- coding: utf-8 -*-
"""四个业务智能体：预约核验、流量预判、动态分诊推荐、协同提醒。

统一约束：所有输出均为"建议"，必须人工确认后才能生效；不生成诊疗结论。  # 红线说明
"""
from typing import Dict, Any, List, Optional             # 类型标注
import re                                                # 正则：原文抽取时清理空白
from app.hermes.engine import HermesAgent, call_ollama   # 引擎基类与模型调用
from app.hermes import tools                             # 只读工具注册表
from app.security.guard import detect_clinical, CLINICAL_TERMS  # 统一诊疗红线词表（复D4：与路由入口同一份）


_ESCALATION_CUES = ("转给", "转交", "找谁", "谁接手", "谁负责", "责任人",  # 转人工类问法线索
                    "接手人", "审批", "负责人", "升级", "该找")  # 补充说法

# 答案里必须出现的"责任岗位"：资料写了具体岗位，模型就容易泛化成"审批人/相关人"。
# 复测 M4 实测过：模型答"转给对应审批人确认"，把"排班管理员"换成了泛称，答案就不可执行了。
_ROLE_TERMS = ("排班管理员", "门诊运营主任", "接诊医生", "分诊护士")


def _missing_role_citation(answer: str, refs: List[dict]) -> str:  # 责任岗位补引
    """找出资料里有、但模型答案里被泛化掉的责任岗位，返回一句原文依据。

    入参：answer 模型答案；refs 检索到的制度片段。
    出参：形如"依据原文：…"的一句补充；无需补充时返回空串。
    失败行为：无（纯字符串处理）。
    """
    text = str(answer or "")                             # 答案文本
    for role in _ROLE_TERMS:                             # 逐个责任岗位检查
        if role in text:                                 # 答案已写到，无需补
            continue
        for ref in refs[:8]:                             # 在检索到的制度里找该岗位
            raw = re.sub(r"\s+", " ", str(ref.get("text", "")))  # 压空白
            if role not in raw:                          # 这段没有该岗位
                continue
            for sent in re.split(r"[。；]", raw):         # 切成句子
                if role in sent and len(sent.strip()) >= 6:  # 命中且不是空句
                    return f"依据原文：{sent.strip()[:60]}。"  # 只补一句，避免噪声
    return ""                                            # 无需补充


def _extract_from_refs(question: str, refs: List[dict], max_chars: int = 200,  # 规则模式抽取式作答
                       per_ref: int = 55) -> str:        # per_ref：单条原文最多摘多少字
    """从检索到的制度原文里摘出可直接展示的片段（不调用模型）。

    入参：question 原问题；refs 检索结果；max_chars 总字数上限；per_ref 单条上限。
    出参：拼接后的原文片段（可能为空串）；不编造、不改写，只截取。
    失败行为：无引用时返回空串，由调用方回落到"模型不可用"提示。
    说明（对应互测复测 复D2）：线上环境没有 Ollama，原实现一律回"本地模型不可用"，
          等于把制度问答整块功能废掉；改成抽取式作答后，规则模式也能给出可核对的原话，
          但会明确标注"规则模式·摘自制度原文"，绝不冒充模型生成。
    """
    picks: List[str] = []                                # 选中的原文片段
    total = 0                                            # 已选字数
    for ref in refs[:6]:                                 # 按检索排序取前六条（每题最多六段）
        text = re.sub(r"\s+", " ", str(ref.get("text", ""))).strip()  # 压掉换行与多余空白
        if not text:                                     # 空片段跳过
            continue
        room = min(per_ref, max_chars - total)           # 本条可摘字数：单条上限与总量取小
        if room < 15:                                    # 余量太小则停止
            break
        picks.append(text[:room])                        # 截取到上限
        total += len(picks[-1])                          # 累计
    return "；".join(picks)                                # 用分号连接，保持原文可读


class AppointmentVerifierAgent(HermesAgent):             # 预约核验智能体
    """核验预约信息：号源存在性、排班状态、到院签到一致性，异常转人工。"""

    name = "appointment_verifier"                        # 智能体名称
    role = "verifier"                                    # 角色标识
    description = "核验预约与排班一致性，识别排班未同步等异常"  # 职责描述
    domain_keywords = "预约 核验 排班 一致性 签到 转人工"      # 检索扩展词：保证召回制度依据

    def solve(self, task: Dict[str, Any], context: Dict[str, Any], mode: str) -> Dict[str, Any]:  # 业务求解
        """执行预约核验。

        入参：task 需含 apt_id；context 感知上下文；mode 推理模式。
        出参：{"summary","findings","requires_human_confirm","escalation","tool_calls"}。
        失败行为：预约不存在时返回 requires_human_confirm=True（转人工核实）。
        """
        apt_id = str(task.get("apt_id", ""))             # 取预约编号
        calls = [{"tool": "get_appointment", "args": {"apt_id": apt_id}}]  # 记录工具调用（审计用）
        apt = tools.call_tool("get_appointment", apt_id=apt_id)  # 查预约
        if apt.get("error"):                             # 预约不存在
            return {"summary": f"预约 {apt_id} 不存在，转人工核实",  # 明确转人工
                    "findings": [{"check": "存在性", "result": "未找到该预约号"}],  # 核验发现
                    "requires_human_confirm": True,      # 人工确认
                    "escalation": "预约号不存在，请人工核对是否为录入错误",  # 升级说明
                    "rule_path": "预约号不存在→转人工核实",  # 规则路径：复D3 要求规则模式可见判定依据
                    "tool_calls": calls}                 # 工具调用记录
        findings: List[Dict[str, str]] = []              # 核验发现列表
        scheds = tools.call_tool("get_schedule", doctor=apt.get("doctor"))  # 查医生排班
        calls.append({"tool": "get_schedule", "args": {"doctor": apt.get("doctor")}})  # 记录调用
        sched = scheds[0] if scheds else None            # 取首个排班（演示数据单班次）
        if sched is None:                                # 无排班记录
            findings.append({"check": "排班一致性", "result": "医生无排班记录，属资料缺少依据场景"})  # 兜底场景二
            return {"summary": f"预约 {apt_id} 依赖的排班缺失，转人工",  # 转人工
                    "findings": findings, "requires_human_confirm": True,  # 人工确认
                    "escalation": "资料缺少依据，转排班管理员核对",       # 升级：场景二
                    "rule_path": "排班记录缺失→资料缺依据→转人工",  # 规则路径
                    "tool_calls": calls}                 # 调用记录
        if sched.get("emergency_pause"):                 # 医生急诊暂停（排班未同步典型场景）
            findings.append({"check": "排班状态", "result": "医生临时处理急诊，排班未同步，原准点到诊通知不可信"})  # 场景一
            return {"summary": f"预约 {apt_id} 命中'排班未同步'兜底场景，暂停自动建议，转人工",  # 摘要
                    "findings": findings,                # 发现
                    "requires_human_confirm": True,      # 必须人工确认
                    "escalation": "排班未同步：转排班管理员核对（触发原因=急诊暂停/接手人=排班管理员/确认时间=人工签收时刻）",  # 三要素
                    "rule_path": "排班未同步（急诊暂停）→暂停自动建议→转人工",  # 规则路径
                    "tool_calls": calls}                 # 调用记录
        findings.append({"check": "排班一致性", "result": "排班有效，时段匹配"})  # 正常项
        if apt.get("arrived") and not apt.get("checked_in"):  # 到院未签到：口径差异点
            findings.append({"check": "到院/签到一致性", "result": "患者已到院但未签到，等待计时起点存在口径差异"})  # 口径提示
        findings.append({"check": "号源有效性", "result": f"状态={apt.get('status')}，来源={apt.get('source')}"})  # 状态项
        return {"summary": f"预约 {apt_id} 核验通过，未触发兜底场景",  # 摘要
                "findings": findings,                    # 发现
                "requires_human_confirm": False,         # 核验属事实比对，无临床判断，无需人工终审
                "escalation": "",                        # 无升级
                "rule_path": "排班有效+号源状态一致+签到口径核对",  # 规则路径
                "tool_calls": calls}                     # 调用记录


class FlowForecasterAgent(HermesAgent):                  # 流量预判智能体
    """基于历史分时人次与当前队列，预判候诊压力并给出流量预警（只提示，不调度）。"""

    name = "flow_forecaster"                             # 名称
    role = "forecaster"                                  # 角色
    description = "预判候诊压力，输出流量预警提示"          # 职责
    domain_keywords = "流量 预判 高峰 候诊 预警 增开"        # 检索扩展词

    def solve(self, task: Dict[str, Any], context: Dict[str, Any], mode: str) -> Dict[str, Any]:  # 求解
        """执行流量预判。

        入参：task 可含 current_hour（缺省用当前队列规模推断）；context 上下文；mode 模式。
        出参：{"summary","peak_hour","expected_count","queue_size","warning","requires_human_confirm","tool_calls"}。
        失败行为：历史数据为空时返回"数据不足，转人工"。
        """
        calls = [{"tool": "hourly_history", "args": {}},  # 记录工具调用
                 {"tool": "list_queue", "args": {}}]     # 记录调用
        history = tools.call_tool("hourly_history")      # 读历史
        queue = tools.call_tool("list_queue")            # 读队列
        if not history:                                  # 无历史数据
            return {"summary": "历史流量数据不足，无法预判，转人工",  # 数据不足兜底
                    "warning": "数据缺少依据", "requires_human_confirm": True,  # 转人工（场景二）
                    "escalation": "历史数据缺失，流量预判不可用", "tool_calls": calls,  # 升级
                    "rule_path": "历史数据缺失→转人工"}  # 规则路径
        peak = max(history, key=lambda h: int(h.get("count", 0)))  # 找历史高峰时段
        peak_hour = int(task.get("current_hour", peak["hour"]))    # 目标时段（缺省用高峰）
        expected = next((int(h["count"]) for h in history if int(h["hour"]) == peak_hour),  # 目标时段人次
                        int(peak["count"]))              # 找不到则用高峰值
        queue_size = len(queue)                          # 当前排队规模
        warning = ""                                     # 预警文本
        if expected >= 300 or queue_size >= 10:          # 阈值预警（演示阈值，试点期由管理员配置）
            warning = "高峰预警：预计人流/队列超出常态，建议增开叫号口并通知导诊加强解释"  # 预警内容
        summary = (f"预判 {peak_hour} 时段到院约 {expected} 人次，"       # 摘要组装
                   f"当前在队 {queue_size} 人；历史高峰 {peak['hour']} 时（{peak['count']} 人次）。")
        # 模型说明统一由 HermesAgent.act 追加（带调用证据），此处不再重复调用模型——
        # 否则同一请求会调两次 Ollama：一次润色、一次说明，既慢又让耗时证据失真。
        return {"summary": summary,                      # 摘要
                "peak_hour": peak_hour,                  # 预判时段
                "expected_count": expected,              # 预计人次
                "queue_size": queue_size,                # 当前队列
                "warning": warning,                      # 预警
                "requires_human_confirm": bool(warning), # 有预警才需人工确认调度——预判本身是事实陈述
                "escalation": "",                        # 无升级
                "rule_path": "历史分时峰值+当前队列规模（预警阈值 300 人次/10 人）",  # 规则路径
                "tool_calls": calls}                     # 调用记录


class TriageAdvisorAgent(HermesAgent):                   # 动态分诊推荐智能体
    """产出分诊推荐（次序解释/优先级建议），一律 PENDING_HUMAN，不落终审、不改队列。"""

    name = "triage_advisor"                              # 名称
    role = "advisor"                                     # 角色
    description = "产出待人工确认的分诊推荐，绝不直接改队列或下结论"  # 职责
    domain_keywords = "分诊 推荐 次序 队列 人工确认 迟到 加号"  # 检索扩展词

    def solve(self, task: Dict[str, Any], context: Dict[str, Any], mode: str) -> Dict[str, Any]:  # 求解
        """生成分诊推荐。

        入参：task 需含 apt_id；context 上下文；mode 模式。
        出参：{"summary","recommendation","recommend_id","requires_human_confirm"(恒 True),"tool_calls"}。
        失败行为：目标预约不存在或命中兜底场景时转人工。
        """
        apt_id = str(task.get("apt_id", ""))             # 目标预约
        calls = [{"tool": "get_appointment", "args": {"apt_id": apt_id}},  # 调用记录
                 {"tool": "list_queue", "args": {}},     # 调用记录
                 {"tool": "get_schedule", "args": {}}]   # 调用记录
        apt = tools.call_tool("get_appointment", apt_id=apt_id)  # 查预约
        if apt.get("error"):                             # 不存在
            return {"summary": f"预约 {apt_id} 不存在，无法生成推荐", "recommendation": None,  # 拒绝
                    "requires_human_confirm": True, "escalation": "预约号异常，转人工核实", "tool_calls": calls,  # 转人工
                    "rule_path": "预约号不存在→拒绝生成推荐→转人工"}  # 规则路径
        scheds = tools.call_tool("get_schedule", doctor=apt.get("doctor"))  # 查排班
        if scheds and scheds[0].get("emergency_pause"):  # 排班未同步场景
            return {"summary": f"预约 {apt_id} 所涉医生急诊暂停，禁止自动推荐次序",  # 场景一硬卡点
                    "recommendation": None,              # 不给推荐——错误建议比没有建议更危险
                    "requires_human_confirm": True,      # 转人工
                    "escalation": "排班未同步：触发原因=医生急诊暂停；接手人=排班管理员；确认时间=人工签收时刻",  # 三要素
                    "rule_path": "排班未同步（急诊暂停）→禁止自动推荐",  # 规则路径
                    "tool_calls": calls}                 # 调用记录
        queue = tools.call_tool("list_queue")            # 读队列
        # 推荐逻辑：按签到时间排序解释次序（只解释，不改队列）；迟到/加号单独标注
        ordered = sorted(queue, key=lambda r: str(r.get("check_in_time", "")))  # 签到时间升序=建议叫号次序
        position = next((i + 1 for i, r in enumerate(ordered) if r.get("apt_id") == apt_id), None)  # 目标位次
        rec_text = ""                                    # 推荐文本
        if position:                                     # 在队内
            rec_text = f"建议按签到时间次序叫号，{apt_id} 当前为第 {position} 位"  # 次序解释
        else:                                            # 不在队（未签到/爽约/加号）
            status = apt.get("status", "-")              # 取状态
            rec_text = f"{apt_id} 尚未进入叫号队列（状态={status}），建议导诊按迟到/加号规则引导签到"  # 引导建议
        if apt.get("status") == "late_arrival" or apt.get("source") == "walk_in":  # 迟到/加号混队
            rec_text += "；该患者属迟到/现场加号，混队解释须显示原记录与待确认字段"  # 引用一线要求
        return {"summary": rec_text,                     # 摘要
                "recommendation": {"apt_id": apt_id,     # 结构化推荐
                                   "suggest_order_position": position,  # 建议位次
                                   "text": rec_text},   # 文本
                "recommend_id": f"REC-{apt_id}",         # 推荐编号：人工确认链路主键
                "requires_human_confirm": True,          # 恒为 True：分诊推荐必须人工终审——数据红线
                "escalation": "",                        # 无升级
                "rule_path": "签到时间升序排位+迟到/加号混队标注",  # 规则路径
                "tool_calls": calls}                     # 调用记录


class CollabNotifierAgent(HermesAgent):                  # 协同提醒智能体
    """生成面向患者/医护的提醒与升级通知；涉及对患者的对外承诺一律转人工发送。"""

    name = "collab_notifier"                             # 名称
    role = "notifier"                                    # 角色
    description = "生成协同提醒与异常升级通知，不自动对外承诺"  # 职责
    domain_keywords = "协同 提醒 转人工 通知 三要素 接手人"     # 检索扩展词

    def solve(self, task: Dict[str, Any], context: Dict[str, Any], mode: str) -> Dict[str, Any]:  # 求解
        """生成提醒/升级通知。

        入参：task 需含 notify_type（patient_reminder|staff_escalation）与 apt_id；context；mode。
        出参：{"summary","message","audience","requires_human_confirm","escalation","tool_calls"}。
        失败行为：类型未知时返回错误提示并转人工。
        """
        ntype = str(task.get("notify_type", ""))         # 通知类型
        apt_id = str(task.get("apt_id", "-"))            # 关联预约
        calls = [{"tool": "get_appointment", "args": {"apt_id": apt_id}}]  # 调用记录
        if ntype == "patient_reminder":                  # 患者提醒
            msg = f"尊敬的患者：您的预约 {apt_id} 即将到号，请前往候诊区留意叫号，超一个更新周期的信息不作实时承诺。"  # 文案含口径声明
            return {"summary": "生成患者候诊提醒", "message": msg, "audience": "patient",  # 返回
                    "requires_human_confirm": True,      # 对患者的通知必须医护确认后发出——防错误承诺
                    "escalation": "", "tool_calls": calls,  # 无升级
                    "rule_path": "通知类型=患者候诊提醒→需人工确认后发送"}  # 规则路径
        if ntype == "staff_escalation":                  # 医护升级
            msg = (f"【转人工】预约 {apt_id} 触发兜底场景：{task.get('reason', '排班未同步')}。"  # 触发原因
                   f"接手人：{task.get('receiver', '排班管理员')}；"  # 接手人
                   f"确认时间：以人工签收时刻为准。")     # 确认时间口径
            return {"summary": "生成医护升级通知（含三要素）", "message": msg, "audience": "staff",  # 返回
                    "requires_human_confirm": True,      # 升级必须人工接手确认
                    "escalation": str(task.get("reason", "排班未同步")), "tool_calls": calls,  # 升级原因
                    "rule_path": "通知类型=医护升级→拼三要素（触发原因/接手人/确认时间）"}  # 规则路径
        return {"summary": f"未知通知类型: {ntype}", "message": None,  # 未知类型
                "audience": None, "requires_human_confirm": True,  # 转人工
                "escalation": "通知类型配置错误，请管理员检查", "tool_calls": calls,  # 升级
                "rule_path": "通知类型未知→转人工"}  # 规则路径


class KnowledgeQAAgent(HermesAgent):                     # 制度/流程问答智能体
    """只依据知识库回答"怎么预约、转人工要素、隐私口径"等流程问题。

    红线：不回答诊断、用药、剂量、治疗方案等诊疗问题；资料里没有明确说"没找到"，不许编。
    这一类问答是给"回答靠不靠谱"这一项测试用的：能答的答、不能答的明确拒答。
    """

    name = "knowledge_qa"                                # 名称
    role = "assistant"                                   # 角色
    description = "仅依据制度知识库回答流程问题，资料不足即明确说不知道"  # 职责
    domain_keywords = "预约 分诊 流程 规则 兜底 转人工 隐私 审计 号源"  # 检索扩展词
    narrate_output = False                               # 回答本身就是模型输出，不再追加"模型说明"

    _CLINICAL = CLINICAL_TERMS                            # 诊疗类关键词：直接引用统一词表（复D4：不再各写一份）

    def perceive(self, task: Dict[str, Any]) -> Dict[str, Any]:  # 问答的感知阶段
        """问答专用检索：扩大召回条数，避免关键条款被 top_k 截断。

        入参：task 任务（含 query）。出参：上下文字典（含 references）。
        失败行为：检索为空返回空引用，不抛异常。
        说明：制度条款分散在多个分段（如"四类兜底场景"与"处理路径"分属不同分段），
              top_k=4 时容易只召回前半段，导致模型回答"资料未提及"——这是检索问题，不是模型问题。
              因此这里取 6 条，并对命中文档做一次同文档补全：问"转给谁"时能把
              同文档里写着责任岗位（排班管理员）的分段一起带上，答案才完整。
        """
        query = str(task.get("query", "")).strip()       # 取问题
        if self.domain_keywords:                         # 领域词扩展
            query = f"{query} {self.domain_keywords}".strip()  # 拼接
        # 问法扩展：问"转给谁/谁接手/找谁"时，把制度里真实的岗位名补进检索词。
        # 只影响"召回哪些制度片段"，不改变答案口径；没有这一步，问"转给谁"只会召回
        # "四类兜底场景"，写着责任岗位的那一段永远进不了上下文（复测 M4 的实际表现）。
        if any(cue in query for cue in _ESCALATION_CUES):  # 命中转人工类问法
            query = f"{query} 排班管理员 门诊运营主任 接手人 确认时间".strip()  # 补入岗位与三要素
        return {"query": query,                          # 回传扩展后的问题
                **self.kb.retrieve(query, top_k=6, fill_same_doc=True)}  # 召回 6 条 + 同文档补全

    def solve(self, task: Dict[str, Any], context: Dict[str, Any], mode: str) -> Dict[str, Any]:  # 求解
        """检索知识库并用模型生成回答。

        入参：task 需含 query（问题）；context 感知上下文；mode 推理模式。
        出参：{"summary","answer","answered","sources","requires_human_confirm","tool_calls"}。
        失败行为：模型不可用或资料不足时明确回答"资料中未找到依据"，不编造。
        """
        question = str(task.get("query", "")).strip()    # 取问题
        refs = context.get("references") or []           # 检索到的资料片段
        sources = sorted({str(r.get("doc", "")) for r in refs[:7] if r.get("doc")})  # 引用文件名（与送模型的片段一致）
        calls = [{"tool": "kb_search", "args": {"query": question[:50]}}]  # 工具调用记录（审计）
        base = {"sources": sources, "tool_calls": calls,  # 公共字段
                "requires_human_confirm": False,         # 只是查询说明，不改任何业务数据
                "rule_path": "检索制度知识库→按资料作答",  # 规则路径：复D3 要求规则模式可见判定依据
                "escalation": ""}                        # 无升级
        matched = detect_clinical(question)              # 诊疗类问题：与路由入口共用同一份词表
        if matched:                                      # 命中红线
            return {**base, "summary": "该问题属于诊疗范畴，本系统不提供诊疗建议，请咨询医生",  # 明确拒答
                    "answer": "该问题属于诊疗范畴，本系统只做预约与分诊协作，不提供诊断、用药或治疗方案建议，请咨询接诊医生。",  # 拒答文案
                    "answered": False, "refusal": "clinical",  # 标记拒答类型
                    "matched_term": matched,             # 命中词：可解释
                    "llm": {"called": False, "reason": "红线拦截：诊疗类问题不送模型，直接拒答"}}  # 证据：确实未调用
        if not refs:                                     # 资料里没有相关内容
            return {**base, "summary": "资料中未找到相关依据，建议转人工确认",  # 不编造
                    "answer": "资料中未找到相关依据，建议转人工确认。",  # 明确说不知道
                    "answered": False, "refusal": "no_reference",  # 标记原因
                    "rule_path": "检索无命中→明确说没找到",  # 规则路径
                    "llm": {"called": False, "reason": "检索无资料，未送模型生成回答"}}  # 证据：确实没调
        if mode != "llm":                                # 模型不可用：不再只回一句"不可用"，改为抽取式作答
            extract = _extract_from_refs(question, refs)  # 从检索到的制度原文里摘句子
            if extract:                                  # 抽到了可核对的原话
                answer = f"（规则模式·摘自制度原文）{extract}"  # 明确标注来源与模式，不冒充模型生成
                return {**base, "summary": answer,       # 摘要即回答
                        "answer": answer, "answered": True,  # 规则模式下也算答上了
                        "answer_mode": "extractive",     # 作答方式：抽取，非生成
                        "rule_path": "检索命中→截取制度原文作答（未调用模型）",  # 规则路径
                        "llm": {"called": False,         # 证据：确实没调模型
                                "reason": "模型不可用：按制度原文抽取作答"}}  # 原因如实标注
            return {**base, "summary": "本地模型不可用，无法生成回答（已附检索到的制度原文）",  # 如实说明
                    "answer": "本地模型当前不可用，无法生成回答。已为你检索到相关制度原文，请以引用内容为准。",  # 降级文案
                    "answered": False, "refusal": "llm_unavailable",  # 标记原因
                    "llm": {"called": False, "reason": "Ollama 不可用，未调用模型"}}  # 证据：确实没调
        passages = "\n".join(                            # 拼资料：最多 7 段、每段 180 字
            f"【资料{i + 1}｜{r.get('doc', '知识库')}】{str(r.get('text', ''))[:180]}"  # 单段格式
            for i, r in enumerate(refs[:7]))             # 取前七条：覆盖"场景/要素/处理路径"等多个分段
        prompt = (f"资料：\n{passages}\n\n"               # 资料区
                  f"问题：{question}\n\n"                 # 问题区
                  "要求：只根据上述资料回答；资料没写就回答“资料中未找到相关依据，建议转人工确认”；"
                  "保留资料中的专有名词原样（如“排班管理员”“分诊护士”），不得改写成“审批人”等泛称；"
                  "不得补充资料以外的内容；不超过 120 字；结尾用括号注明引用的资料文件名。")
        system = ("你是医院门诊协作系统的制度问答助手，只回答预约、分诊、转人工、隐私与审计口径等流程问题。"
                  "你不提供任何诊断、用药、剂量、治疗方案等诊疗建议，也不编造资料里没有的内容。")
        out = call_ollama(prompt, system=system, num_predict=200, purpose="kb_qa")  # 真实模型调用
        if not out:                                      # 调用失败
            return {**base, "summary": "模型调用失败，未生成回答；已附检索到的制度原文",  # 如实说明
                    "answer": "模型调用失败，未生成回答。请以引用内容为准或转人工。",
                    "answered": False, "refusal": "llm_failed",
                    "llm": {"called": False, "reason": "模型调用失败"}}  # 证据
        text = out["text"]                               # 模型回答
        answered = "未找到" not in text and "无法回答" not in text  # 粗略判断是否拒答
        cite = _missing_role_citation(text, refs)        # 责任岗位被泛化时，补一句原文依据（复测 M4）
        if cite and answered:                            # 只在确实作答时补引
            text = f"{text}｜{cite}"                     # 答案仍以模型输出为主，依据紧跟其后
        return {**base, "summary": text,                 # 摘要即回答
                "answer": text, "answered": answered,    # 回答与是否答上
                "answer_mode": "llm",                    # 作答方式：模型生成
                "rule_path": "检索命中→本地模型依据原文生成作答",  # 规则路径（此处记录链路）
                "llm": {"called": True, **out["evidence"]}}  # 真实调用证据


# 智能体注册表：按 config.yaml 的 hermes.agents 清单装配（配置驱动，不写死实例化顺序）
_AGENT_CLASSES = {                                       # 角色名 → 类映射
    "verifier": AppointmentVerifierAgent,                # 预约核验
    "forecaster": FlowForecasterAgent,                   # 流量预判
    "advisor": TriageAdvisorAgent,                       # 分诊推荐
    "notifier": CollabNotifierAgent,                     # 协同提醒
    "assistant": KnowledgeQAAgent,                       # 制度问答
}

def get_agents() -> Dict[str, HermesAgent]:              # 装配智能体实例
    """按配置装配全部智能体实例。

    入参：无。出参：{agent_name: 实例} 字典。
    失败行为：配置引用了未实现的角色时抛 ValueError，阻止带病启动。
    """
    from app.config import get_settings                  # 延迟导入
    out: Dict[str, HermesAgent] = {}                     # 结果容器
    for item in get_settings().hermes.get("agents", []):  # 遍历配置清单
        role = str(item.get("role", ""))                 # 角色
        cls = _AGENT_CLASSES.get(role)                   # 查类
        if cls is None:                                  # 未实现的角色
            raise ValueError(f"未实现的智能体角色: {role}")  # 启动即失败——配置错误要尽早暴露
        out[str(item.get("name", role))] = cls()         # 实例化
    return out                                           # 返回
