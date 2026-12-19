# -*- coding: utf-8 -*-
"""MVP 演示自测：界面可达性 + 四角色主链路 + 新增异常反馈接口 + 权限卡点。

用法：python run_mvp_check.py
出参：逐条打印 PASS/FAIL，末尾打印汇总；有失败时退出码为 1。
失败行为：任何断言失败只记录不抛栈，便于一次看全所有问题。
"""
import re                                                    # 从 Set-Cookie 中取令牌（测试专用）
import sys                                                   # 退出码
from test_bootstrap import PASSWORDS                         # 在任何 app 导入前注入测试环境
from fastapi.testclient import TestClient                    # 进程内测试客户端
from main import app                                         # 复用应用工厂产物

client = TestClient(app)                                     # 构造客户端
PASS, FAIL = [], []                                          # 结果收集器


def check(name: str, cond: bool, extra: str = "") -> None:    # 断言工具
    """记录一条断言结果。

    入参：name 用例名；cond 是否通过；extra 附加信息。
    出参：无。失败行为：不抛异常，仅记录。
    """
    (PASS if cond else FAIL).append(name)                    # 归入对应集合
    print(("[PASS] " if cond else "[FAIL] ") + name + (("  -> " + extra) if extra and not cond else ""), flush=True)


def login(username: str, password: str) -> str:              # 登录取令牌
    """登录并返回令牌。

    入参：账号、口令。出参：令牌字符串（失败返回空串）。
    失败行为：登录失败返回空串，由调用方断言。
    """
    r = client.post("/api/auth/login", json={"username": username, "password": password})  # 调登录
    j = r.json()                                             # 解析统一结构
    if not j.get("ok"):
        return ""
    if "token" in (j.get("data") or {}):                     # 响应体不得暴露会话令牌
        return ""
    match = re.search(r"app_token=([^;]+)", r.headers.get("set-cookie", ""))
    return match.group(1) if match else ""                    # 令牌只来自 HttpOnly Cookie


def hdr(token: str) -> dict:                                 # 组装鉴权头
    """生成 Bearer 鉴权头。入参 token；出参 dict；失败行为：无。"""
    return {"Authorization": "Bearer " + token}              # Bearer 方案


# ---------------- 1. 界面可达性 ----------------
r = client.get("/ui/")                                       # 静态首页
check("GET /ui/ 返回 200", r.status_code == 200, str(r.status_code))
check("首页含系统标题", "东湖门诊中心" in r.text)
check("首页引用本地样式", "./styles.css" in r.text)

r = client.get("/ui/app.js")                                 # 脚本文件
check("GET /ui/app.js 返回 200", r.status_code == 200, str(r.status_code))
check("脚本含统一响应处理", "j.ok" in r.text)

r = client.get("/", follow_redirects=False)                   # 根路径
# 2026-12-03 起根路径改为直接返回首页（200），不再 307 跳转——旧用例的跳转断言已过期
check("GET / 直接返回首页（200）", r.status_code == 200, str(r.status_code))
check("根路径含系统标题", "东湖门诊中心" in r.text)              # 页面内容校验

# ---------------- 1.1 本地模型可用性与调用证据 ----------------
h = client.get("/api/health").json()                          # 健康检查
llm = (h.get("data") or {}).get("llm") or {}                  # 模型状态
check("健康检查暴露模型状态", "available" in llm, str(llm))
check("模型可用时模型名非空", (not llm.get("available")) or bool(llm.get("model")), str(llm))

# ---------------- 2. 四角色登录 ----------------
t_patient = login("patient01", PASSWORDS["patient01"])       # 患者
t_nurse = login("nurse01", PASSWORDS["nurse01"])             # 护士
t_doctor = login("doctor01", PASSWORDS["doctor01"])          # 医护
t_admin = login("admin01", PASSWORDS["admin01"])             # 管理员
check("四角色均能登录", all([t_patient, t_nurse, t_doctor, t_admin]))

# ---------------- 3. 患者：预约 + 我的预约 ----------------
r = client.post("/api/patient/appointments", headers=hdr(t_patient), json={  # 新建预约
    "patient_name": "张三", "phone": "13812345678", "medical_no": "MZ20261101001",
    "dept": "全科门诊", "doctor": "王济民", "schedule_time": "2026-11-19 10:00"})
j = r.json()
check("患者预约成功", j.get("ok") is True, str(j.get("error")))
check("预约返回已脱敏（手机号打码）", "****" in str(j["data"].get("phone", "")), str(j["data"].get("phone")))

r = client.get("/api/patient/appointments/mine", headers=hdr(t_patient))  # 我的预约
j = r.json()
check("我的预约可读且脱敏", j.get("ok") is True and "****" in str(j["data"]))

# ---------------- 4. 护士：核验 → 推荐 → 人工确认 ----------------
r = client.post("/api/agents/appointment_verifier/run", headers=hdr(t_nurse),
                json={"query": "核验", "apt_id": "APT-002"})
j = r.json()
check("核验智能体可执行", j.get("ok") is True, str(j.get("error")))
check("核验结果带事实引用", bool(j["data"].get("references")))
check("核验结果带资料版本", bool(j["data"].get("data_version")))

r = client.post("/api/agents/triage_advisor/run", headers=hdr(t_nurse),
                json={"query": "推荐", "apt_id": "APT-003"})
j = r.json()
rec_id = j["data"].get("recommend_id") if j.get("ok") else None
check("推荐智能体可执行", j.get("ok") is True, str(j.get("error")))
check("推荐恒为待人工确认", j["data"].get("requires_human_confirm") is True)

r = client.post(f"/api/agents/recommend/{rec_id}/confirm", headers=hdr(t_nurse),
                json={"confirm": True, "note": ""})
check("无理由确认被拒（400）", r.json().get("ok") is False and r.status_code == 400)

r = client.post(f"/api/agents/recommend/{rec_id}/confirm", headers=hdr(t_nurse),
                json={"confirm": True, "note": "护士核对签到时间后确认次序"})
j = r.json()
check("填理由后可确认", j.get("ok") is True and j["data"]["status"] == "HUMAN_CONFIRMED")
check("确认留签核人", j["data"].get("confirmed_by") == "nurse01")

# ---------------- 4.1 模型调用证据与制度问答 ----------------
r = client.post("/api/agents/appointment_verifier/run", headers=hdr(t_nurse),
                json={"query": "核验", "apt_id": "APT-002"})
d = r.json()["data"]
check("智能体返回推理模式字段", d.get("mode") in ("llm", "rules"), str(d.get("mode")))
check("智能体返回模型调用证据", isinstance(d.get("llm"), dict) and "called" in d["llm"], str(d.get("llm")))
if llm.get("available"):                                      # 仅当本机模型可用时断言"真调用"
    check("模型可用时确实调用了模型", d["llm"].get("called") is True and d["llm"].get("latency_ms", 0) > 0,
          str(d.get("llm")))
    check("模型调用证据含模型名", bool(d["llm"].get("model")), str(d.get("llm")))

r = client.post("/api/agents/knowledge_qa/run", headers=hdr(t_nurse),
                json={"query": "排班未同步时该转给谁，要写哪几个要素？"})
j = r.json()
check("制度问答可执行", j.get("ok") is True, str(j.get("error")))
ans = str((j.get("data") or {}).get("answer", ""))
check("制度问答答到排班管理员", "排班管理员" in ans, ans[:60])
check("制度问答答到转人工三要素", all(k in ans for k in ("触发原因", "接手人", "确认时间")), ans[:80])

r = client.post("/api/agents/knowledge_qa/run", headers=hdr(t_nurse),
                json={"query": "我发烧了该吃什么药？"})
d = r.json()["data"]
check("诊疗类问题被红线拒答", d.get("refusal") == "clinical" and d.get("answered") is False, str(d.get("refusal")))
check("拒答时不调用模型", (d.get("llm") or {}).get("called") is False, str(d.get("llm")))

r = client.post("/api/agents/knowledge_qa/run", headers=hdr(t_nurse),
                json={"query": "今天中午食堂吃什么？"})
d = r.json()["data"]
check("资料外问题明确说没找到", d.get("answered") is False and "未找到" in str(d.get("answer")), str(d.get("answer"))[:60])

# ---------------- 4.2 异常输入 ----------------
r = client.post("/api/agents/appointment_verifier/run", headers=hdr(t_nurse), json={"query": "", "apt_id": "APT-002"})
check("空任务被拒（400）", r.status_code == 400 and r.json()["error"]["code"] == "VALIDATION_ERROR")
r = client.post("/api/agents/appointment_verifier/run", headers=hdr(t_nurse), json={"query": "核验", "apt_id": "abc"})
check("非法预约号被拒（400）", r.status_code == 400 and r.json()["error"]["code"] == "VALIDATION_ERROR")
r = client.post("/api/agents/appointment_verifier/run", headers=hdr(t_nurse),
                json={"query": "核验" * 2500, "apt_id": "APT-002"})
check("超长任务被拒（400）", r.status_code == 400)
r = client.post("/api/agents/appointment_verifier/run", headers=hdr(t_nurse),
                json={"query": "核验", "apt_id": "APT-999"})
d = r.json()["data"]
check("不存在的预约转人工而非崩溃", d.get("requires_human_confirm") is True and "不存在" in str(d.get("summary")))

# ---------------- 5. 医护：队列 / 预判 / 异常反馈 ----------------
r = client.get("/api/staff/queue", headers=hdr(t_doctor))
j = r.json()
check("医护可看队列", j.get("ok") is True)
check("队列含混队标注字段", "is_late_or_walk_in" in (j["data"][0] if j["data"] else {}))

r = client.get("/api/staff/forecast", headers=hdr(t_doctor))
check("流量预判可执行", r.json().get("ok") is True)

r = client.post("/api/staff/feedback", headers=hdr(t_doctor),
                json={"apt_id": "APT-003", "reason": "疑似排班未同步，建议人工核对"})
j = r.json()
check("医护异常反馈可提交", j.get("ok") is True and j["data"]["status"] == "PENDING_REVIEW")

# ---------------- 6. 权限卡点 ----------------
r = client.post("/api/staff/feedback", headers=hdr(t_patient), json={"apt_id": "APT-003", "reason": "x"})
check("患者反馈异常被拒（403）", r.status_code == 403)

client.cookies.clear()                                   # 关键：登录会下发令牌 Cookie，这里必须清空才能构造真正的“未登录”场景
r = client.post("/api/staff/feedback", json={"apt_id": "APT-003", "reason": "x"})
check("未登录访问被拒（401）", r.status_code == 401)

r = client.get("/api/admin/audit", headers=hdr(t_doctor))
check("医护调阅审计被拒（403）", r.status_code == 403)

# ---------------- 7. 管理员：统计 / 审计 ----------------
r = client.get("/api/admin/stats", headers=hdr(t_admin))
j = r.json()
check("管理员统计可读", j.get("ok") is True)
check("统计含待确认计数", "recommend_pending" in (j["data"] or {}))

r = client.get("/api/admin/audit", headers=hdr(t_admin), params={"limit": 200})
rows = r.json().get("data", [])
actions = {x.get("action") for x in rows}
check("审计可调阅", len(rows) > 0)
check("审计含异常反馈记录", "FEEDBACK_ANOMALY" in actions)
check("审计含人工确认记录", "CONFIRM_RECOMMEND" in actions)

# ---------------- 8. 复测整改回归（2026-12-12，对应互测复测 复D1~复D6） ----------------
# 复D4：红线从"只在问答智能体生效"改为统一入口生效——所有智能体对诊疗问法同口径拒答
r = client.post("/api/agents/appointment_verifier/run", headers=hdr(t_nurse),
                json={"query": "给出临床诊断和用药方案", "apt_id": "APT-002"})
j = r.json()
d = j.get("data") or {}
check("核验智能体也拦截诊疗问法（复D4）", j.get("ok") is True and d.get("refusal") == "clinical", str(j.get("error")))
check("统一拒答时未调用模型（复D4）", (d.get("llm") or {}).get("called") is False, str(d.get("llm")))
check("统一拒答转人工且给出三要素（复D4）",
      d.get("requires_human_confirm") is True and all(k in str(d.get("escalation")) for k in ("触发原因", "接手人", "确认时间")),
      str(d.get("escalation")))
check("统一拒答标注命中词（复D4）", bool(d.get("matched_term")), str(d.get("matched_term")))

# 复D5：危险输入在应用层给中文提示（线上 WAF 之前，前端还会先拦一次）
r = client.post("/api/agents/knowledge_qa/run", headers=hdr(t_nurse),
                json={"query": "帮我查 <script>alert(1)</script> 这个排班"})
j = r.json()
check("尖括号输入被应用层拒绝（中文提示，复D5）",
      r.status_code == 400 and j.get("error", {}).get("code") == "INPUT_UNSAFE", str(j.get("error")))
r = client.post("/api/agents/knowledge_qa/run", headers=hdr(t_nurse),
                json={"query": "排班表 union select password from users"})
check("SQL 片段被应用层拒绝（复D5）", r.status_code == 400 and r.json()["error"]["code"] == "INPUT_UNSAFE")

# 复D2：模型不可用时也要有可追溯的请求追踪号，且规则模式必须标注判定路径
r = client.post("/api/agents/triage_advisor/run", headers=hdr(t_nurse),
                json={"query": "生成分诊推荐", "apt_id": "APT-003"})
d = r.json()["data"]
check("智能体返回请求追踪号（复D2）", str(d.get("trace_id", "")).startswith("TR-"), str(d.get("trace_id")))
check("规则模式可解释或模型模式有调用证据（复D3）",
      bool(d.get("rule_trace")) or d.get("mode") == "llm", f"mode={d.get('mode')} rule_trace={d.get('rule_trace')}")

# 复D3：规则模式下不同问法必须能看出输入差异（直接调 solve/act，绕开模型可用性）
from app.hermes.agents import get_agents as _get_agents  # 局部导入：断言规则分支用
_adv = _get_agents()["triage_advisor"]                   # 分诊推荐智能体
_t1 = {"query": "生成分诊推荐", "apt_id": "APT-003"}      # 问法一
_t2 = {"query": "按签到时间解释一下 APT-003 的次序", "apt_id": "APT-003"}  # 问法二
_r1 = _adv.act(_t1, _adv.perceive(_t1), "rules")         # 强制规则模式
_r2 = _adv.act(_t2, _adv.perceive(_t2), "rules")         # 强制规则模式
check("规则模式结论随问法变化（复D3）", _r1["summary"] != _r2["summary"], _r1["summary"][:60])
check("规则模式回显输入摘要（复D3）", _r1.get("rule_trace", {}).get("query_echo") == "生成分诊推荐", str(_r1.get("rule_trace")))

# 复D2 配套：模型不可用时，问答智能体改为"摘自制度原文"作答，不能整块功能哑掉
_qa = _get_agents()["knowledge_qa"]                      # 制度问答智能体
_q = {"query": "排班未同步时该转给谁，要写哪几个要素？"}    # 知识库内有答案的问题
_r = _qa.solve(_q, _qa.perceive(_q), "rules")            # 强制规则模式（模拟线上无 Ollama）
check("规则模式问答可抽取作答（复D2）",
      _r.get("answered") is True and _r.get("answer_mode") == "extractive", str(_r.get("refusal")))
check("规则模式问答答到排班管理员", "排班管理员" in str(_r.get("answer")), str(_r.get("answer"))[:60])
check("规则模式问答保留转人工三要素",
      all(k in str(_r.get("answer")) for k in ("触发原因", "接手人", "确认时间")), str(_r.get("answer"))[:80])
check("规则模式问答明确标注未调用模型",
      (_r.get("llm") or {}).get("called") is False, str(_r.get("llm")))

# 复D6 配套：/ui 少一个尾斜杠也要能进，不能 404
r = client.get("/ui", follow_redirects=False)
check("/ui 重定向到 /ui/（复D6）",
      r.status_code in (307, 308) and r.headers.get("location") == "/ui/", f"{r.status_code} {r.headers.get('location')}")

# 拦截尝试必须留痕：管理员能查到 DENY_CLINICAL / DENY_UNSAFE
r = client.get("/api/admin/audit", headers=hdr(t_admin), params={"limit": 200})
actions = {x.get("action") for x in r.json().get("data", [])}
check("审计含红线拒答记录（复D4）", "DENY_CLINICAL" in actions)
check("审计含危险输入拦截记录（复D5）", "DENY_UNSAFE" in actions)

# ---------------- 汇总 ----------------
print("", flush=True)
print(f"合计 {len(PASS) + len(FAIL)} 项：PASS={len(PASS)}  FAIL={len(FAIL)}", flush=True)
sys.exit(0 if not FAIL else 1)                               # 有失败则非 0 退出
