/* ============================================================================
   东湖门诊 · MVP 前端交互逻辑
   原则：所有数据都走本机 FastAPI 接口，前端不做任何业务判定（判定归后端与人工）
   统一响应结构：{ ok: bool, data: any, error: { code, msg } }
   ========================================================================== */

/* ---------------- 全局状态 ---------------- */
const S = {
  role: null,         // 角色：patient / nurse / dept_staff / admin
  username: null,     // 账号
  display: null,      // 展示名
  recommendId: null,  // 当前待人工确认的推荐编号
};

/* 角色 → 页签配置：页签 id 与面板 id 一一对应 */
const TABS = {
  patient: [
    { id: "patient-book", label: "预约挂号" },
    { id: "queue-check", label: "候诊进度" },
    { id: "qa", label: "制度问答" },
  ],
  nurse: [
    { id: "verify", label: "核验与分诊推荐" },
    { id: "queue", label: "叫号队列" },
    { id: "notify", label: "协同提醒" },
    { id: "queue-check", label: "候诊进度" },
    { id: "qa", label: "制度问答" },
  ],
  dept_staff: [
    { id: "queue", label: "我的队列" },
    { id: "forecast", label: "流量预判" },
    { id: "notify", label: "异常反馈" },
    { id: "qa", label: "制度问答" },
  ],
  admin: [
    { id: "admin", label: "统计与审计" },
    { id: "queue", label: "队列总览" },
    { id: "forecast", label: "流量预判" },
    { id: "qa", label: "制度问答" },
  ],
  demo_admin: [
    { id: "admin", label: "统计与审计" },
    { id: "queue", label: "队列总览" },
    { id: "forecast", label: "流量预判" },
    { id: "qa", label: "制度问答" },
  ],
};

/* 角色中文名 */
const ROLE_CN = { patient: "患者", nurse: "分诊/护士", dept_staff: "科室医护", admin: "管理员", demo_admin: "管理员（只读）" };

/* ---------------- 基础工具 ---------------- */

/** 调用本机 API。入参 path 相对 /api 的路径、method、body；出参解析后的统一结构。
 *  失败行为：网络异常返回 {ok:false,error:{code:"NETWORK"}}；401 自动登出。 */
async function api(path, method = "GET", body = null) {
  // 会话令牌只在 HttpOnly Cookie 中；浏览器 JS 读取不到，也不写入 URL/本地存储。
  const opt = { method, headers: {}, credentials: "same-origin" };  // 组装请求参数
  if (body !== null) {                                       // 有请求体
    opt.headers["Content-Type"] = "application/json";        // JSON 内容类型
    opt.body = JSON.stringify(body);                         // 序列化
  }
  try {
    const r = await fetch("/api" + path, opt);               // 发起请求（同源，Cookie 自动携带）
    const j = await r.json();                                // 解析统一结构
    if (j && j.ok === false && j.error && j.error.code === "AUTH_REQUIRED") logout();  // 令牌失效则登出
    return j;                                                // 返回结构
  } catch (e) {
    return { ok: false, data: null, error: { code: "NETWORK", msg: "无法连接本地服务：" + e.message } };
  }
}

/** 简单 HTML 转义，防止数据里的尖括号破坏页面结构。入参任意值；出参字符串。 */
function esc(v) {
  if (v === null || v === undefined) return "-";             // 空值统一显示短横
  return String(v).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

/** 底部轻提示。入参文本；出参无；失败行为：无。 */
let toastTimer = null;                                       // 定时器句柄
function toast(msg) {
  const el = document.getElementById("toast");               // 取提示条
  el.textContent = msg;                                      // 设置文案
  el.hidden = false;                                         // 显示
  clearTimeout(toastTimer);                                  // 清掉上一个定时器
  toastTimer = setTimeout(() => { el.hidden = true; }, 2200); // 2.2 秒后隐藏
}

/** 前端预检：识别含尖括号 / SQL / 脚本片段的输入。入参文本；出参中文原因或空串。
 *  为什么要在前端拦一次（互测复测 复D5）：线上网关的 WAF 会直接把这类请求打成 403 英文页，
 *  用户看到的是"链接不完整"式的默认错误页，根本不知道该怎么办；在前端拦下就不会发出请求，
 *  提示也是项目自己的中文口径。后端 app/security/guard.py 是同一套规则的第二道闸。 */
function unsafeReason(text) {
  const t = String(text || "");                              // 统一转字符串
  if (/<\s*\/?[a-zA-Z!]/.test(t))                            // 尖括号标签
    return "输入里有尖括号标签，网关会拦截；请用普通中文描述你的问题";
  if (/(union\s+select|drop\s+table|insert\s+into|delete\s+from|update\s+\w+\s+set)/i.test(t))  // SQL 结构词
    return "输入里有数据库语句片段；请用普通中文描述你的问题";
  if (/(['"])\s*or\s*(['"])?\s*1\s*=\s*1/i.test(t))          // 注入片段
    return "输入里有数据库注入片段；请用普通中文描述你的问题";
  if (/(javascript:|onerror\s*=|onload\s*=|onclick\s*=)/i.test(t))  // 脚本片段
    return "输入里有脚本片段；请用普通中文描述你的问题";
  return "";                                                 // 安全
}

/** 读取 /api/health，把"当前是规则模式"这件事显示在顶部。入参无；出参无。
 *  复测 复D2 的问题是"线上拿不出模型证据"，这件事本身无法在托管环境改变（平台没有 Ollama）；
 *  能改且必须改的是口径：让进入系统的人一眼看到当前模式，而不是靠对比两次问法去猜。 */
async function loadModeBanner() {
  const el = document.getElementById("mode-banner");         // 提示条
  if (!el) return;                                          // 页面缺元素时静默
  try {
    const r = await fetch("/api/health");                   // 健康检查：公开接口
    const j = await r.json();                               // 统一结构
    const llm = (j && j.data && j.data.llm) || {};          // 模型状态
    if (llm.available) {                                    // 本地模型可用：不显示提示
      el.hidden = true;                                     // 隐藏
      return;                                               // 结束
    }
    el.hidden = false;                                      // 显示
    el.innerHTML = "当前为 <b>规则模式</b>：本机/线上未连上本地模型（" +
      esc(llm.configured || "未配置") + "），智能体按制度与业务字段判定，" +
      "每次结果都会标注「规则模式」与判定路径。<b>真实模型调用请以本地运行（python main.py + Ollama）为准。</b>";  // 口径说明
  } catch (e) {                                             // 健康检查失败
    el.hidden = true;                                       // 不打扰用户
  }
}

/** 渲染表格。入参 tableId、列定义 [{key,label,render?}]、数据数组；出参无。 */
function renderTable(tableId, cols, rows) {
  const t = document.getElementById(tableId);                // 取表格
  t.querySelector("thead").innerHTML =
    "<tr>" + cols.map(c => `<th>${esc(c.label)}</th>`).join("") + "</tr>";  // 表头
  if (!rows || rows.length === 0) {                          // 空数据
    t.querySelector("tbody").innerHTML =
      `<tr><td colspan="${cols.length}" style="color:#6b7785">暂无数据</td></tr>`;  // 占位行
    return;                                                  // 结束
  }
  t.querySelector("tbody").innerHTML = rows.map(r =>
    "<tr>" + cols.map(c => `<td>${c.render ? c.render(r) : esc(r[c.key])}</td>`).join("") + "</tr>"
  ).join("");                                                // 行拼接
}

/** 结果块渲染：把键值结构输出为可读区块。入参容器 id、HTML 片段；出参无。 */
function setResult(id, html) { document.getElementById(id).innerHTML = html; }

/** 渲染模型调用证据徽标。入参 agent 返回的 data；出参 HTML 字符串。
 *  为什么要把模型名和毫秒数显示出来：测试"智能体是不是真的"时，
 *  这是现场截图能直接读到的一手证据，比事后翻日志更快。 */
function llmBadge(d) {
  const l = (d && d.llm) || {};                              // 取调用证据
  if (l.called) {                                            // 真实调用了模型
    return `<div class="kv"><span class="k">模型调用</span><span class="badge ok">${esc(l.model)} · ${esc(l.latency_ms)} ms · ${esc(l.at)}</span></div>`;
  }
  return `<div class="kv"><span class="k">模型调用</span><span class="badge warn">未调用：${esc(l.reason || "规则模式")}</span></div>`;  // 如实标注未调用
}

/** 渲染推荐/核验结果的通用卡片。入参 agent 返回的 data；出参 HTML 字符串。 */
function agentCard(d) {
  if (!d) return "无返回数据";                                // 兜底
  const esc2 = esc;                                          // 别名，便于阅读
  let h = "";                                                // 累积 HTML
  h += `<div class="kv"><span class="k">摘要</span><span>${esc2(d.summary)}</span></div>`;  // 摘要
  if (d.escalation)                                          // 有升级说明
    h += `<div class="kv"><span class="k">转人工</span><span class="badge warn">${esc2(d.escalation)}</span></div>`;
  const need = d.requires_human_confirm ?                            // 是否需要人工
    '<span class="badge warn">需人工确认</span>' :
    '<span class="badge ok">无需人工终审</span>';
  h += `<div class="kv"><span class="k">人工环节</span><span>${need}</span></div>`;  // 人工环节标识
  if (Array.isArray(d.findings) && d.findings.length) {      // 核验发现
    h += '<div class="kv"><span class="k">核验发现</span><span></span></div>';        // 小标题
    h += "<ul>" + d.findings.map(f => `<li>${esc2(f.check)}：${esc2(f.result)}</li>`).join("") + "</ul>";
  }
  if (Array.isArray(d.references) && d.references.length) {  // RAG 事实引用
    h += '<div class="kv"><span class="k">事实引用</span><span></span></div>';
    h += "<ul>" + d.references.slice(0, 4).map(r =>
      `<li>${esc2(r.doc || r.source || "知识库")}：${esc2((r.text || "").slice(0, 80))}…</li>`).join("") + "</ul>";
  }
  if (d.data_version)                                        // 资料版本
    h += `<div class="kv"><span class="k">资料版本</span><span>${esc2(d.data_version)}</span></div>`;
  const mode = d.mode === "llm" ? "llm（本地模型）" : "rules（规则降级）";  // 推理模式
  h += `<div class="kv"><span class="k">推理模式</span><span class="badge info">${esc2(mode)}</span></div>`;
  h += llmBadge(d);                                          // 模型调用证据
  if (d.rule_trace)                                          // 规则模式下的判定证据（复D3：输入必须可追溯）
    h += `<div class="kv"><span class="k">规则证据</span><span>${esc2(d.rule_trace.rule_path)}` +
         ` · 输入「${esc2(d.rule_trace.query_echo)}」</span></div>`;
  if (d.trace_id)                                            // 追踪号：截图取证时与审计对得上（复D2）
    h += `<div class="kv"><span class="k">追踪号</span><span class="badge info">${esc2(d.trace_id)}</span></div>`;
  if (d.refusal === "clinical")                              // 统一红线拒答（复D4）
    h += `<div class="kv"><span class="k">红线拦截</span><span class="badge danger">诊疗类问题已拒答` +
         (d.matched_term ? `（命中：${esc2(d.matched_term)}）` : "") + "</span></div>";
  if (d.refusal === "emergency")                             // 急症红旗：立即展示急诊指引徽标
    h += `<div class="kv"><span class="k">急症提示</span><span class="badge danger">请立即前往急诊/拨打 120` +
         (d.matched_term ? `（命中：${esc2(d.matched_term)}）` : "") + "</span></div>";
  return h;                                                  // 返回片段
}

/* ---------------- 登录 / 登出 ---------------- */

/** 执行登录。入参 username、password；出参无（失败在界面提示）。 */
async function doLogin(username, password) {
  const j = await api("/auth/login", "POST", { username, password });  // 调登录接口
  const msg = document.getElementById("login-msg");                   // 提示位
  if (!j.ok) {                                                       // 失败
    msg.className = "msg err";                                       // 红色
    msg.textContent = j.error.msg || "登录失败";                      // 文案
    return;                                                          // 结束
  }
  S.role = j.data.role;                                              // 存角色
  S.username = j.data.username;                                      // 存账号
  S.display = j.data.display_name;                                   // 存展示名
  enterApp();                                                        // 进入业务界面；令牌仅存在于 HttpOnly Cookie
}

/** 匿名测试入口登录。入参 role；出参无（失败在登录提示位显示）。 */
async function demoLogin(role) {
  const msg = document.getElementById("login-msg");                   // 提示位
  const j = await api("/auth/demo-login", "POST", { role });          // 调匿名测试登录接口
  if (!j.ok) {                                                       // 失败
    msg.className = "msg err";                                       // 红色
    msg.textContent = (j.error && j.error.msg) || "测试入口暂不可用";  // 文案
    return;                                                          // 结束
  }
  S.role = j.data.role;                                              // 存角色
  S.username = j.data.username;                                      // 存账号
  S.display = j.data.display_name;                                   // 存展示名
  enterApp();                                                        // 进入业务界面
}

/** 进入业务界面：渲染身份、页签、默认面板。入参无；出参无。 */
function enterApp() {
  document.getElementById("view-login").hidden = true;               // 隐藏登录
  document.getElementById("view-app").hidden = false;               // 显示业务
  document.getElementById("who-text").textContent =
    `${S.display}（${ROLE_CN[S.role] || S.role}）`;                    // 顶部身份
  document.getElementById("btn-logout").hidden = false;             // 显示退出
  const tabs = TABS[S.role] || [];                                  // 当前角色页签
  const nav = document.getElementById("tabs");                      // 页签容器
  nav.innerHTML = tabs.map((t, i) =>
    `<button class="tab${i === 0 ? " active" : ""}" data-panel="${t.id}">${esc(t.label)}</button>`).join("");  // 渲染页签
  nav.querySelectorAll(".tab").forEach(b => {                        // 绑定点击
    b.onclick = () => switchPanel(b.dataset.panel, b);               // 切换
  });
  if (tabs.length) switchPanel(tabs[0].id, nav.querySelector(".tab"));  // 默认第一个
  if (S.role === "patient") prepBookForm();                         // 患者预填预约表单
}

/** 切换面板。入参 panelId、触发按钮；出参无。 */
function switchPanel(panelId, btn) {
  document.querySelectorAll(".panel").forEach(p => { p.hidden = true; });  // 全部隐藏
  const p = document.getElementById("panel-" + panelId);             // 目标面板
  if (p) p.hidden = false;                                           // 显示目标
  document.querySelectorAll(".tab").forEach(b => b.classList.remove("active"));  // 清激活态
  if (btn) btn.classList.add("active");                              // 设置激活态
  if (panelId === "queue") loadQueue();                              // 队列自动加载
  if (panelId === "admin") { loadStats(); }                          // 统计自动加载
}

/** 退出登录：清空状态并回到登录页。入参无；出参无。 */
let loggingOut = false;                                     // 防重入标志：避免 401 触发登出时反复调用登出接口
function logout() {
  if (!loggingOut) {                                        // 未在登出中
    loggingOut = true;                                      // 置位，阻断递归
    // 通知后端吊销当前令牌并删除 HttpOnly Cookie；令牌对前端 JS 不可见。
    fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" })
      .catch(() => {}).finally(() => { loggingOut = false; });
  }
  S.role = null; S.username = null; S.display = null; S.recommendId = null;
  sessionStorage.removeItem("mvp_token");                           // 清理旧版本遗留的令牌键
  sessionStorage.removeItem("mvp_user");
  document.getElementById("view-app").hidden = true;                 // 隐藏业务
  document.getElementById("view-login").hidden = false;             // 显示登录
  document.getElementById("btn-logout").hidden = true;               // 隐藏退出
  document.getElementById("who-text").textContent = "未登录";        // 复位身份
}

/* ---------------- 患者 ---------------- */

/** 预填预约表单：患者姓名默认为登录账号展示名、时段默认「今天 09:00」，减少演示时手输。入参无；出参无。 */
function prepBookForm() {
  const nm = document.getElementById("bk-name");                     // 患者姓名输入
  if (nm && !nm.value && S.display) nm.value = S.display;            // 未填时预填登录展示名——与"我的预约"口径一致
  const el = document.getElementById("bk-time");                     // 时段输入
  if (!el.value) {                                                   // 未填时
    const d = new Date();                                            // 当前时间
    const pad = n => String(n).padStart(2, "0");                     // 补零
    el.value = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T09:00`;  // 格式化为 datetime-local
  }
}

/** 提交预约。入参无（读表单）；出参无（结果写提示位）。 */
async function book() {
  const payload = {                                                  // 组装请求体
    patient_name: document.getElementById("bk-name").value.trim(),
    phone: document.getElementById("bk-phone").value.trim(),
    medical_no: document.getElementById("bk-medical").value.trim(),
    dept: document.getElementById("bk-dept").value,
    doctor: document.getElementById("bk-doctor").value,
    schedule_time: (document.getElementById("bk-time").value || "").replace("T", " "),
  };
  const bad = unsafeReason(payload.patient_name) || unsafeReason(payload.medical_no);  // 前端预检：复D5
  if (bad) { toast(bad); return; }                                    // 拦下危险输入
  const j = await api("/patient/appointments", "POST", payload);     // 调接口
  const m = document.getElementById("book-msg");                     // 提示位
  if (!j.ok) {                                                       // 失败
    m.className = "msg err"; m.textContent = j.error.msg; return;     // 显示错误
  }
  m.className = "msg ok";                                            // 成功样式
  m.textContent = `预约成功：${j.data.apt_id}（${j.data.dept} / ${j.data.doctor} / ${j.data.schedule_time}）`;  // 回显（已脱敏）
  loadMine();                                                        // 刷新列表
}

/** 加载我的预约。入参无；出参无。 */
async function loadMine() {
  const j = await api("/patient/appointments/mine");                 // 调接口
  if (!j.ok) { toast(j.error.msg); return; }                         // 失败提示
  renderTable("tbl-my", [
    { key: "apt_id", label: "预约号" },
    { key: "patient_name", label: "姓名" },
    { key: "phone", label: "手机号" },
    { key: "medical_no", label: "病历号" },
    { key: "dept", label: "科室" },
    { key: "doctor", label: "医生" },
    { key: "schedule_time", label: "时段" },
    { key: "status", label: "状态" },
  ], j.data);                                                        // 渲染（字段已脱敏）
}

/** 查询候诊进度。入参无；出参无。 */
async function checkQueue() {
  const apt = document.getElementById("qc-apt").value.trim();        // 预约号
  const j = await api("/patient/queue/position/" + encodeURIComponent(apt));  // 调接口
  if (!j.ok) { setResult("qc-out", `<span class="badge danger">${esc(j.error.msg)}</span>`); return; }
  const d = j.data;                                                  // 结果
  setResult("qc-out",
    `<div class="kv"><span class="k">预约号</span><span>${esc(d.apt_id)}</span></div>` +
    `<div class="kv"><span class="k">当前位次</span><span>${d.position ? "第 " + d.position + " 位" : '<span class="badge warn">不在队列</span>'}</span></div>` +
    `<div class="kv"><span class="k">口径说明</span><span>${esc(d.notice)}</span></div>`);
}

/* ---------------- 队列 ---------------- */

/** 加载队列。入参无；出参无。 */
async function loadQueue() {
  const j = await api("/staff/queue");                               // 调接口
  if (!j.ok) { toast(j.error.msg); return; }                         // 失败提示
  renderTable("tbl-queue", [
    { key: "position", label: "位次" },
    { key: "apt_id", label: "预约号" },
    { key: "dept", label: "科室" },
    { key: "doctor", label: "医生" },
    { key: "check_in_time", label: "签到时间" },
    {
      key: "is_late_or_walk_in", label: "混队标注",                    // 迟到/加号标注
      render: r => r.is_late_or_walk_in
        ? '<span class="badge warn">迟到/加号</span>'
        : '<span class="badge ok">正常</span>',
    },
  ], j.data);
}

/* ---------------- 护士：核验 / 分诊推荐 ---------------- */

/** 执行预约核验。入参无；出参无。 */
async function verify() {
  const apt = document.getElementById("vf-apt").value.trim();        // 预约号
  const j = await api("/agents/appointment_verifier/run", "POST", { query: "核验预约", apt_id: apt });  // 调智能体
  if (!j.ok) { setResult("vf-out", `<span class="badge danger">${esc(j.error.msg)}</span>`); return; }
  setResult("vf-out", agentCard(j.data));                            // 渲染结果
}

/** 生成分诊推荐。入参无；出参无。 */
async function triage() {
  const apt = document.getElementById("tr-apt").value.trim();        // 预约号
  const j = await api("/agents/triage_advisor/run", "POST", { query: "生成分诊推荐", apt_id: apt });  // 调智能体
  if (!j.ok) { setResult("tr-out", `<span class="badge danger">${esc(j.error.msg)}</span>`); return; }
  const d = j.data;                                                  // 结果
  setResult("tr-out", agentCard(d));                                 // 渲染
  const hasRec = !!(d.recommendation && d.recommend_id);              // 是否产出可用推荐
  S.recommendId = hasRec ? d.recommend_id : null;                     // 记住推荐号
  document.getElementById("tr-actions").hidden = !hasRec;             // 无推荐时不显示确认按钮
  if (hasRec) toast("推荐已生成，状态：待人工确认");                   // 提示
}

/** 人工确认 / 驳回推荐。入参 confirm 布尔；出参无。 */
async function confirmRec(confirm) {
  if (!S.recommendId) { toast("请先生成推荐"); return; }              // 前置校验
  const note = document.getElementById("tr-note").value.trim();       // 人工理由
  if (!note) { toast("必须填写人工改动/驳回理由"); return; }            // 质控要求：无理由不得提交
  const bad = unsafeReason(note);                                     // 前端预检：复D5
  if (bad) { toast(bad); return; }                                    // 拦下危险输入
  const j = await api("/agents/recommend/" + encodeURIComponent(S.recommendId) + "/confirm",
    "POST", { confirm, note });                                       // 提交确认
  if (!j.ok) { toast(j.error.msg); return; }                          // 失败提示
  const d = j.data;                                                   // 结果
  toast(confirm ? "已人工确认（留痕完成）" : "已驳回（留痕完成）");      // 提示
  setResult("tr-out",
    `<div class="kv"><span class="k">推荐编号</span><span>${esc(d.recommend_id)}</span></div>` +
    `<div class="kv"><span class="k">状态</span><span class="badge ${confirm ? "ok" : "danger"}">${esc(d.status)}</span></div>` +
    `<div class="kv"><span class="k">签核人</span><span>${esc(d.confirmed_by)}</span></div>` +
    `<div class="kv"><span class="k">人工说明</span><span>${esc(d.human_note)}</span></div>` +
    `<div class="kv"><span class="k">确认时间</span><span>${esc(d.confirm_time)}</span></div>` +
    `<div class="kv"><span class="k">资料版本</span><span>${esc(d.data_version)}</span></div>`);
  document.getElementById("tr-actions").hidden = true;                // 收起操作区
  S.recommendId = null;                                               // 清空状态
}

/* ---------------- 协同提醒 / 异常反馈 ---------------- */

/** 生成通知。入参无；出参无。 */
async function notify() {
  const payload = {                                                   // 组装任务
    query: "生成协同提醒",
    apt_id: document.getElementById("nt-apt").value.trim(),
    notify_type: document.getElementById("nt-type").value,
    reason: document.getElementById("nt-reason").value.trim(),
    receiver: document.getElementById("nt-receiver").value.trim(),
  };
  const bad = unsafeReason(payload.reason) || unsafeReason(payload.receiver);  // 前端预检：复D5
  if (bad) { toast(bad); return; }                                    // 拦下危险输入
  // 科室医护没有 send_notify 权限，走反馈异常接口；护士走智能体
  const j = S.role === "dept_staff"
    ? await api("/staff/feedback", "POST", { apt_id: payload.apt_id, reason: payload.reason })  // 异常反馈
    : await api("/agents/collab_notifier/run", "POST", payload);       // 协同提醒智能体
  if (!j.ok) { setResult("nt-out", `<span class="badge danger">${esc(j.error.msg)}</span>`); return; }
  const d = j.data;                                                   // 结果
  if (d.message !== undefined) {                                      // 智能体返回结构
    setResult("nt-out",
      `<div class="kv"><span class="k">面向对象</span><span class="badge info">${esc(d.audience)}</span></div>` +
      `<div class="kv"><span class="k">文案</span><span>${esc(d.message)}</span></div>` +
      `<div class="kv"><span class="k">发送约束</span><span>${d.requires_human_confirm ?
        '<span class="badge warn">需人工确认后发送</span>' : '<span class="badge ok">可直接发送</span>'}</span></div>`);
  } else {                                                            // 异常反馈返回结构
    setResult("nt-out",
      `<div class="kv"><span class="k">反馈编号</span><span>${esc(d.feedback_id)}</span></div>` +
      `<div class="kv"><span class="k">状态</span><span class="badge warn">${esc(d.status)}</span></div>` +
      `<div class="kv"><span class="k">说明</span><span>${esc(d.note)}</span></div>`);
  }
}

/* ---------------- 流量预判 ---------------- */

/** 执行流量预判。入参无；出参无。 */
async function forecast() {
  const j = await api("/staff/forecast");                             // 调接口
  if (!j.ok) { setResult("fc-out", `<span class="badge danger">${esc(j.error.msg)}</span>`); return; }
  const d = j.data;                                                   // 结果
  setResult("fc-out",
    `<div class="kv"><span class="k">预判摘要</span><span>${esc(d.summary)}</span></div>` +
    `<div class="kv"><span class="k">预判时段</span><span>${esc(d.peak_hour)} 时</span></div>` +
    `<div class="kv"><span class="k">预计人次</span><span>${esc(d.expected_count)}</span></div>` +
    `<div class="kv"><span class="k">当前在队</span><span>${esc(d.queue_size)}</span></div>` +
    `<div class="kv"><span class="k">预警</span><span>${d.warning ?
      '<span class="badge warn">' + esc(d.warning) + "</span>" :
      '<span class="badge ok">无异常</span>'}</span></div>` +
    llmBadge(d) +                                                     // 模型调用证据
    `<div class="kv"><span class="k">资料版本</span><span>${esc(d.data_version)}</span></div>`);
}

/* ---------------- 制度问答 ---------------- */

/** 提问制度/流程问题。入参无；出参无。
 *  回答只来自知识库；资料不足会明确说没找到；诊疗类问题由后端红线直接拒答。 */
async function ask() {
  const q = document.getElementById("qa-q").value.trim();              // 问题
  const out = document.getElementById("qa-out");                       // 结果容器
  if (!q) { toast("请先输入问题"); return; }                            // 空问题拦截
  const bad = unsafeReason(q);                                         // 前端预检：复D5（先于网关 WAF）
  if (bad) {                                                          // 危险输入：本地拦下
    out.innerHTML = `<div class="msg err">${esc(bad)}</div>`;           // 中文提示，不发请求
    return;                                                           // 结束
  }
  out.innerHTML = '<span class="hint">正在检索知识库并调用本地模型…</span>';  // 加载态
  const j = await api("/agents/knowledge_qa/run", "POST", { query: q });  // 调问答智能体
  if (!j.ok) {                                                         // 失败
    out.innerHTML = `<div class="msg err">${esc((j.error && j.error.msg) || "请求失败")}</div>`;  // 错误提示
    return;                                                            // 结束
  }
  const d = j.data;                                                    // 结果
  let h = `<div class="kv"><span class="k">回答</span><span>${esc(d.answer || d.summary)}</span></div>`;  // 回答
  const state = d.answered ? '<span class="badge ok">已依据资料回答</span>'
                           : '<span class="badge warn">未作答 / 明确拒答</span>';  // 作答状态
  h += `<div class="kv"><span class="k">作答状态</span><span>${state}</span></div>`;  // 状态
  if (d.answer_mode) {                                                 // 作答方式：模型生成 / 原文抽取
    const how = { llm: "本地模型生成", extractive: "规则模式·摘自制度原文" }[d.answer_mode] || d.answer_mode;
    h += `<div class="kv"><span class="k">作答方式</span><span class="badge info">${esc(how)}</span></div>`;
  }
  if (d.refusal) {                                                     // 拒答原因
    const why = { clinical: "涉及诊疗，红线拒答", no_reference: "资料中无相关依据",
                  llm_unavailable: "本地模型不可用", llm_failed: "模型调用失败" }[d.refusal] || d.refusal;
    h += `<div class="kv"><span class="k">处理方式</span><span class="badge info">${esc(why)}</span></div>`;
  }
  if (Array.isArray(d.sources) && d.sources.length)                    // 引用的资料文件
    h += `<div class="kv"><span class="k">引用资料</span><span>${esc(d.sources.join("、"))}</span></div>`;
  h += llmBadge(d);                                                    // 模型调用证据
  if (d.rule_trace)                                                    // 规则模式的判定路径（复D3）
    h += `<div class="kv"><span class="k">规则证据</span><span>${esc(d.rule_trace.rule_path)} · 输入「${esc(d.rule_trace.query_echo)}」</span></div>`;
  if (d.trace_id)                                                      // 追踪号（复D2）
    h += `<div class="kv"><span class="k">追踪号</span><span class="badge info">${esc(d.trace_id)}</span></div>`;
  out.innerHTML = h;                                                   // 渲染
}

/* ---------------- 管理员：统计 / 审计 ---------------- */

/** 加载统计。入参无；出参无。 */
async function loadStats() {
  const j = await api("/admin/stats");                                // 调接口
  if (!j.ok) { toast(j.error.msg); return; }                          // 失败提示
  const d = j.data;                                                   // 数据
  const items = [                                                     // 指标卡定义
    ["预约总量", d.appointment_total, ""],
    ["爽约量", d.no_show_total, "warn"],
    ["迟到/加号", d.late_or_walk_in_total, "warn"],
    ["待人工确认", d.recommend_pending, "warn"],
    ["已确认", d.recommend_confirmed, "ok"],
    ["已驳回", d.recommend_rejected, "danger"],
  ];
  document.getElementById("st-cards").innerHTML = items.map(([t, n, cls]) =>
    `<div class="stat"><div class="n ${cls}">${esc(n)}</div><div class="t">${esc(t)}</div></div>`).join("") +
    `<div class="stat"><div class="n" style="font-size:14px">${esc(d.data_version)}</div><div class="t">资料版本</div></div>`;  // 版本卡
}

/** 调阅审计。入参无；出参无。 */
async function loadAudit() {
  const biz = document.getElementById("au-biz").value.trim();          // 业务编号过滤
  const q = biz ? "?biz_id=" + encodeURIComponent(biz) + "&limit=80" : "?limit=80";  // 查询串
  const j = await api("/admin/audit" + q);                             // 调接口
  if (!j.ok) { toast(j.error.msg); return; }                           // 失败提示
  renderTable("tbl-audit", [
    { key: "ts", label: "时间" },
    { key: "actor", label: "操作人" },
    { key: "role", label: "角色" },
    { key: "action", label: "动作" },
    { key: "biz_id", label: "业务编号" },
    { key: "data_version", label: "资料版本" },
    { key: "decision", label: "结论", render: r => {
        const m = { PENDING_HUMAN: "warn", HUMAN_CONFIRMED: "ok", REJECTED: "danger", DENIED: "danger" };  // 结论色
        const c = m[r.decision] || "info";                             // 默认色
        return `<span class="badge ${c}">${esc(r.decision)}</span>`;    // 徽标
      } },
  ], j.data);
}

/* ---------------- 事件绑定 ---------------- */

/** 页面初始化：绑定全部交互事件并尝试恢复会话。入参无；出参无。 */
function boot() {
  document.getElementById("btn-login").onclick = () =>                 // 登录按钮
    doLogin(document.getElementById("login-user").value.trim(),
            document.getElementById("login-pass").value);              // 传表单值
  document.getElementById("btn-logout").onclick = logout;              // 退出

  document.getElementById("btn-book").onclick = book;                  // 提交预约
  document.getElementById("btn-my").onclick = loadMine;                // 刷新我的预约
  document.getElementById("btn-qc").onclick = checkQueue;              // 查候诊进度
  document.getElementById("btn-queue").onclick = loadQueue;            // 刷新队列
  document.getElementById("btn-verify").onclick = verify;              // 执行核验
  document.getElementById("btn-triage").onclick = triage;              // 生成推荐
  document.getElementById("btn-confirm").onclick = () => confirmRec(true);   // 确认
  document.getElementById("btn-reject").onclick = () => confirmRec(false);   // 驳回
  document.getElementById("btn-notify").onclick = notify;              // 生成通知
  document.getElementById("btn-forecast").onclick = forecast;          // 流量预判
  document.getElementById("btn-qa").onclick = ask;                     // 制度问答
  document.getElementById("qa-q").addEventListener("keydown", e => {   // 回车即提问
    if (e.key === "Enter") ask();                                      // 键盘快捷
  });
  document.getElementById("btn-stats").onclick = loadStats;            // 刷新统计
  document.getElementById("btn-audit").onclick = loadAudit;            // 调阅审计

  restoreSession();                                                    // 用 HttpOnly Cookie 恢复会话
  loadDemoOptions();                                                   // 查询公开测试入口（默认关闭）
}

/** 查询并渲染匿名测试入口；服务端未开启时不显示任何按钮。 */
async function loadDemoOptions() {
  const box = document.getElementById("demo-login");
  const holder = document.getElementById("demo-buttons");
  if (!box || !holder) return;
  try {
    const r = await fetch("/api/auth/demo-options", { credentials: "same-origin" });
    const j = await r.json();
    const options = (j && j.ok && j.data && j.data.enabled) ? (j.data.options || []) : [];
    if (!options.length) { box.hidden = true; holder.innerHTML = ""; return; }
    holder.innerHTML = options.map(o =>
      `<button class="quick-btn" data-role="${esc(o.role)}">${esc(o.label)}</button>`).join("");
    holder.querySelectorAll(".quick-btn").forEach(b => {               // 绑定测试角色按钮
      b.onclick = () => demoLogin(b.dataset.role);
    });
    box.hidden = false;                                                // 服务端开启后显示
  } catch (e) {
    box.hidden = true;                                                 // 网络异常时保持隐藏
  }
}

/** 刷新页面后通过 /api/auth/me 恢复会话；Cookie 由浏览器自动携带。 */
async function restoreSession() {
  try {
    const r = await fetch("/api/auth/me", { method: "GET", credentials: "same-origin" });
    const j = await r.json();
    if (j && j.ok && j.data) {
      S.role = j.data.role; S.username = j.data.username; S.display = j.data.display_name;
      enterApp();
    }
  } catch (e) {
    // 网络/会话失效时保持登录视图；不把异常内容展示给用户。
  }
  loadModeBanner();                                                    // 启动即查一次运行模式（复D2 口径）
}

boot();  // 启动
