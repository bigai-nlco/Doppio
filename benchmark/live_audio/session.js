// No localStorage, inline HTML, control messages or externally hosted content.
const roles = { asr: "ASR", decision: "Decision", reasoning: "Reasoning", tts: "TTS" };
const stages = {
  transcribe: "识别", classify: "意图和目标", review: "复核", resolve: "补全判断",
  select: "选择", plan: "候选计划", correction: "修正计划格式", inspect: "观察画面",
  chat: "对话", clarify: "澄清", phrase: "合成", read_insertion: "文字回读",
  locate_word: "定位文字", inspect_pointer: "复核指针"
};
const states = {
  running: "调用中", ok: "已返回", cancelled: "取消", timeout: "超时",
  abstained: "部分或全部未决", rejected: "未通过校验", error: "出错"
};
const signals = {
  intent_reused: "复用预判", intent_invalidated: "预判已失效", pending_answer: "带入上轮追问",
  reasoning_escalation: "转交推理模型", decision_unavailable: "决策服务不可用",
  direct_target_missing: "未锁定直接操作目标", window_current: "选中当前窗口",
  window_spatial: "按位置选择窗口", window_stale: "窗口依据失效", window_ambiguous: "窗口不唯一",
  window_origin_stale: "原窗口依据过期", window_candidate_changed: "候选窗口已变化",
  window_layout_changed: "窗口布局已变化", window_geometry_ambiguous: "窗口几何不唯一",
  window_ax_unavailable: "辅助功能无法绑定窗口", window_raise_unconfirmed: "置前操作未确认",
  window_activation_failed: "应用激活失败", window_foreground_mismatch: "切换后前台不匹配",
  window_focus_mismatch: "切换后焦点不匹配", window_operator_busy: "用户正在操作",
  window_permission: "缺少窗口权限", window_revoked: "切换权限已撤销",
  window_placed: "窗口位置和尺寸已核实", window_activated: "已核实指定窗口置前",
  window_first_frame_ms: "回执后首帧", window_receipt_ms: "窗口回执耗时",
  reference_bound: "已绑定只读参考窗", reference_observed: "已核对参考内容",
  reference_reused: "已关联上次参考", reference_stale: "参考画面已变化",
  reference_read_failed: "参考图读取失败", reference_inaccurate: "参考特征未获验证",
  window_controls_ms: "切换后首次控件扫描", window_controls_missing: "切换后缺少控件扫描",
  reference_denied: "参考请求未通过复核", reference_unavailable: "未确定来源和目标",
  plan_correction: "重新请求有效计划", correction_refresh: "重新取景修正未执行步骤",
  correction_stale: "纠错期间依据已变化", stream_review_overlap: "已开始复核，规划仍在生成",
  review_target_declined: "目标未通过复核", review_scope_declined: "范围未通过复核",
  review_safety_declined: "安全复核未通过", context_amended: "任务已更新",
  window_focus_conflict: "前台焦点冲突", window_focus_timeout: "焦点确认超时",
  window_focus_recovered: "焦点已重新确认", window_verified: "窗口切换已验证",
  window_refused: "窗口切换遭拒", window_timeout: "窗口切换超时", question: "向用户追问",
  goal_blocked: "目标受阻", execution_blocked: "执行条件不足", question_suppressed: "已阻止重复追问",
  invalid_plan: "候选操作格式错误", resolution_invalid: "补全结果不符合选项约束",
  planner_failed: "规划失败", goal_done: "目标检查完成", receipt_timeout: "等待回执超时",
  receipt_posted: "Mac 提供了操作时间戳", receipt_no_timestamp: "回执无操作时间戳",
  delivery_unknown: "操作可能已发生", delivery_started: "已部分执行", delivery_none: "Mac 未执行",
  dispatch_cancelled: "等待回执时撤销", launch_requested: "已请求启动应用",
  launch_foreground_verified: "已确认目标应用在前台", launch_unverified: "未确认应用到达前台",
  field_readback_verified: "字段回读已验证", field_readback_unconfirmed: "字段回读未确认",
  window_close_verified: "窗口关闭已验证", folder_open_verified: "目录打开已验证", folder_verified: "目录创建已验证",
  folder_move_verified: "目录移动已验证", window_search_verified: "窗口查询已验证",
  receipt_focus_verified: "输入框已聚焦", goal_scan_timeout: "未等到新增控件",
  goal_pending_input: "操作仍在等待输入", goal_commit_unknown: "无法核验操作是否已提交",
  view_answered: "已根据后续画面回复", turn_step_limit: "已到步骤上限",
  stream_rebound: "已按新画面定位下一步", stream_replanned: "已丢弃旧计划的后续步骤",
  stream_continuation: "沿用同次规划的下一步", recovery_new_scan: "已取得拒绝后的新控件扫描",
  focus_progress: "已聚焦，仍需验证结果", link_hit: "点击位置不属于目标链接",
  link_identity: "链接身份变化", link_document: "页面身份变化", link_unavailable: "链接无法复核",
  goal_denied: "动作复核拒绝", input_obscured: "目标命中未通过", receipt_stale: "目标依据已失效",
  observed_change: "观察到画面变化", verification_observed: "观察到操作后的画面",
  verification_unchanged: "操作后画面无变化", effect_unknown: "操作效果未知",
  speech_empty: "没有有效语音", playback_ms: "首段语音", first_output_ms: "首次输出",
  interrupted_tts: "播报被打断", interrupted_work: "任务被打断", takeover: "本地接管",
  view_change: "共享画面变化", work_done: "控制流程结束", tts_error: "语音合成失败",
  focus_unreadable: "无法读取焦点窗口", focus_nonunique: "多个窗口位置重合",
  focus_mismatch: "焦点与当前窗口不匹配", focus_matched: "前台窗口匹配",
  input_foreground: "前台校验拒绝", input_permission: "权限或操作授权不足"
};
const failures = /^(execution_blocked|goal_blocked|window_focus_conflict|window_stale|window_ambiguous|job_error|delivery_unknown|delivery_started|receipt_refused|launch_unverified|effect_unknown|field_readback_unconfirmed|planner_failed|tts_error|mic_error)$|(_timeout|_failed|_invalid|_refused)$/;
const relevant = /^(escalate_|foreground_|clarify_|recovery_|input_|intent_(launch|navigate|command|chat|inspect|guide|clarify|stop|cancel|ignore|content|other)$)/;
const duration = n => n < 1000 ? Math.round(n) + " ms" : (n / 1000).toFixed(2) + " s";
const offset = n => "+" + (n / 1000).toFixed(3) + "s";
const pretty = data => JSON.stringify(data, null, 2);
const el = (tag, cls = "", text = "") => {
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = text;
  return node;
};

function details(parent, title, data) {
  const box = el("details");
  box.append(el("summary", "", title));
  if (data) box.append(el("pre", "", pretty(data)));
  parent.append(box);
  return box;
}

export function describeCall(c) {
  if (c.validation) return c.validation.map(e => e.path.join(".") + " · " + e.type).join(" / ");
  if (c.error) return c.error;
  const result = c.result;
  if (c.role === "decision" || c.stage === "resolve") {
    const votes = result && typeof result === "object" ? result : {};
    return (c.questions ?? Object.keys(votes)).map(key => {
      const v = c.votes?.[key];
      const choice = votes[key] ?? (v ? v.choice + "（未采纳）" : "未决");
      return key + " → " + choice + (v ? " " + (v.probability * 100).toFixed(1) + "%" : "");
    }).join("  ·  ");
  }
  if (result?.alternatives) return result.alternatives.map(a => a.op).join(" / ") +
    (result.more ? " · 后续还有步骤" : "");
  return typeof result === "string" ? result : "";
}

export function outcome(t) {
  const has = name => t.signals.has(name);
  const final = t.end?.execution?.outcome;
  if (t.end?.execution?.partial) return ["已下发部分操作 · 任务未确认完成", "warn"];
  if (t.uncertain || final === "unknown" || has("effect_unknown") || has("receipt_timeout"))
    return ["执行未确认", "bad"];
  if (has("planner_failed") || final === "failed") return [has("planner_failed") ? "规划失败" : "执行失败", "bad"];
  if (final === "blocked") return ["执行受阻", "bad"];
  if (t.end?.execution?.playback_interrupted) return ["处理已结束 · 播报被打断", "warn"];
  if (final === "cancelled") return ["已中断", "warn"];
  if (final === "question") return [t.sent ? "追问 · 已下发过操作" : "追问 · 无下发", "warn"];
  if (final === "refused" && !t.refused) return ["Mac 拒绝 · 查看回执", "bad"];
  if (final && Object.hasOwn(signals,final) && !t.error && t.end.status !== "error")
    return [(t.refused ? "恢复后 · " : "") + signals[final], "ok"];
  if (final === "unverified" && !t.error)
    return [t.refused ? "恢复后 Mac 已接受 · 效果未验证" : "Mac 已接受 · 效果未验证", "warn"];
  if (t.verified && t.refused && t.lastAccepted && !t.error && !t.uncertain)
    return ["恢复后 · " + t.verified, "ok"];
  if (t.refused && !t.accepted && has("delivery_none")) return ["Mac 拒绝 · 未执行", "bad"];
  if (t.refused) return ["Mac 拒绝 · 查看回执", "bad"];
  if (t.error || t.end?.status === "error" || has("execution_blocked")) return ["执行受阻", "bad"];
  if (has("question")) return [t.sent ? "追问 · 已下发过操作" : "追问 · 无下发", "warn"];
  if (has("goal_blocked")) return ["目标受阻", "bad"];
  if (t.end?.status === "discarded") return ["未提交", "warn"];
  if (t.end?.status === "cancelled" && t.end.execution?.work_status !== "done") return ["已中断", "warn"];
  if (has("goal_done")) return ["目标检查完成", "ok"];
  if (has("launch_unverified") || has("field_readback_unconfirmed")) return ["结果未验证", "warn"];
  if (t.verified) return [t.verified, "ok"];
  if (t.sent > t.accepted) return [t.end ? "未收到回执" : "等待 Mac", t.end ? "warn" : "live"];
  if (t.accepted) return ["Mac 已接受 · 效果未验证", "warn"];
  if (t.reply) return [has("interrupted_tts") ? "已回复 · 播报中断" : "已回复", "ok"];
  if (t.end) return ["已结束 · 无下发", "plain"];
  return [t.asr ? "处理中" : "正在听", "live"];
}

class Turn {
  constructor(e, owner) {
    this.owner = owner;
    this.at = e.at - e.ms;
    this.calls = new Map();
    this.signals = new Set();
    this.n = this.sent = this.accepted = this.refused = 0;
    this.models = e.models || {};
    this.root = el("details", "turn");
    this.root.open = true;
    const summary = el("summary");
    const head = el("div", "headline");
    this.ref = el("span", "ref");
    this.badge = el("span");
    this.transcript = el("div", "transcript", "等待 ASR 提交…");
    this.problem = el("div", "problem bad");
    this.stats = el("div", "stats");
    this.timeline = el("div", "timeline");
    this.feed = el("div");
    const metrics = el("details", "metrics");
    this.raw = el("pre");
    metrics.append(el("summary", "", "识别修订、全部指标与本轮汇总"), this.raw);
    this.timeline.append(this.feed, metrics);
    head.append(this.ref, el("time", "clock", new Date(this.at).toLocaleTimeString("zh-CN", { hour12: false })), this.badge);
    summary.append(head, this.transcript, this.problem, this.stats);
    this.root.append(summary, this.timeline);
  }

  line(ms, title, tone = "", label = "", timing = "") {
    const row = el("div", "event");
    const body = el("div", "body"), head = el("div", "call-head");
    head.append(el("span", "tag " + tone, title));
    if (label) head.append(el("span", "phase", label));
    if (timing) head.append(el("span", "duration", timing));
    body.append(head);
    row.append(el("span", "time", offset(ms)), el("i", "dot " + tone), body);
    this.feed.append(row);
    return body;
  }

  model(e) {
    const c = e.call, running = c.status === "running";
    const tone = running ? "live" : c.status === "ok" ? "" :
      ["abstained", "cancelled"].includes(c.status) ? "warn" : "bad";
    const previous = this.calls.get(c.id);
    const body = this.line(c.start_ms ?? e.ms, roles[c.role] + " · " + (stages[c.stage] || c.stage),
      tone, "#" + c.id + (c.precommit ? " · 提交前" : "") + " · " + states[c.status],
      running ? "" : duration(c.ms));
    if (previous) previous.row.replaceWith(body.parentNode);
    this.calls.set(c.id, { row: body.parentNode, call: c });
    const note = describeCall(c);
    if (tone === "bad") {
      this.fault = true;
      this.problem.textContent = [roles[c.role] + " #" + c.id, stages[c.stage] || c.stage,
        states[c.status], note].filter(Boolean).join(" · ");
    }
    if (note) body.append(el("div", "detail", note));
    if (!running) details(body, "调用详情 · " + (this.models[c.role] || c.role), c);
  }

  snapshot(e) {
    const { image, controls, windows, ...meta } = e;
    const body = this.line(e.ms, "共享窗口", "", (e.app || "桌面") + " · #" + e.seq);
    const box = details(body, (image ? "查看画面与" : "") + "窗口及控件（" +
      windows.length + " / " + controls.length + "）");
    if (image && /^\/9j\//.test(image)) {
      const img = el("img");
      img.alt = "共享窗口画面 #" + e.seq;
      img.loading = "lazy";
      img.src = "data:image/jpeg;base64," + image;
      img.onclick = () => img.classList.toggle("full");
      box.append(img);
      this.owner.pictures.push(img);
      if (this.owner.pictures.length > 24) {
        const old = this.owner.pictures.shift();
        old.removeAttribute("src");
        old.replaceWith(el("div", "phase", "这张画面已从内存中释放"));
      }
    } else if (e.same_as) box.append(el("div", "phase", "画面同 #" + e.same_as));
    else if (e.omitted) box.append(el("div", "phase", "画面已跳过 · " + e.omitted));
    box.append(el("pre", "", pretty({ ...meta, windows, controls })));
  }

  push(e) {
    if (e.n !== this.n + 1) {
      this.gap = true;
      this.line(e.ms, "部分日志丢失", "warn", "请核对本地记录");
    }
    this.n = e.n;
    this.ref.textContent = "E" + e.epoch + " / T" + e.turn;
    const note = (title, tone, label, text) => {
      const body = this.line(e.ms, title, tone, label);
      if (text) body.append(el("div", "detail", text));
      return body;
    };
    switch (e.kind) {
      case "onset":
        this.line(e.ms, "检测到语音", "", e.control ? "桌面控制已启用" : "仅观察");
        break;
      case "asr":
        this.asr = e.text;
        this.transcript.textContent = e.text;
        this.line(e.ms, "ASR 已提交", "live");
        break;
      case "partial":
        this.transcript.textContent = e.text + "…";
        this.raw.append(offset(e.ms) + "   ASR 暂定文本  " + e.text + "\n");
        break;
      case "call": this.model(e); break;
      case "snapshot": this.snapshot(e); break;
      case "dispatch": {
        this.sent++;
        this.lastOp = e.action.op;
        this.lastAccepted = false;
        this.verified = "";
        const body = note("下发 #" + e.step, "live", e.action.op + " · 画面 #" + e.seq);
        body.append(el("pre", "", pretty(e.action)));
        break;
      }
      case "receipt": {
        const r = e.receipt;
        this.lastAccepted = r.result === "ok";
        if (this.lastAccepted) this.accepted++;
        else {
          this.refused++;
          this.problem.textContent = ["下发 #" + e.step, this.lastOp, r.result, r.reason,
            r.foreground_cause, r.delivery && "delivery=" + r.delivery].filter(Boolean).join(" · ");
        }
        const body = note("回执 #" + e.step, r.result === "ok" ? "ok" : "bad",
          [r.result, r.reason, r.foreground_cause, r.delivery && "delivery=" + r.delivery].filter(Boolean).join(" · "), r.info);
        details(body, "完整回执", r);
        break;
      }
      case "unconfirmed":
        this.uncertain = true;
        this.line(e.ms, "回执 #" + e.step, "warn", "等待已取消，无法确认是否执行");
        break;
      case "reply":
        this.reply = true;
        note("Doppio 回复", "live", e.spoken ? "请求播报" : "文字", e.text);
        break;
      case "overlay": details(this.line(e.ms, "画面标注"), "查看参数", e.marks); break;
      case "error":
        this.error = true;
        if (!this.problem.textContent) this.problem.textContent = e.message;
        note("错误", "bad", "", e.message);
        break;
      case "metric": {
        const { name, value } = e;
        this.signals.add(name);
        this.raw.append(offset(e.ms) + "   " + name + " = " + value + "\n");
        if (name === "turn_step") this.line(e.ms, "规划步骤 " + value, "live");
        if (failures.test(name)) {
          this.fault = true;
          if (!this.problem.textContent) this.problem.textContent =
            signals[name] ? signals[name] + " · " + name : name;
        }
        if (["launch_foreground_verified", "field_readback_verified", "window_activated", "window_placed",
             "folder_open_verified", "folder_verified", "folder_move_verified","window_close_verified","window_search_verified"].includes(name))
          this.verified = signals[name];
        if (signals[name] || relevant.test(name) || failures.test(name)) {
          const timing = name.endsWith("_ms") ? duration(value) : "";
          this.line(e.ms, signals[name] || name, failures.test(name) ? "bad" :
            name.startsWith("escalate_") ? "warn" : "", signals[name] ? name : "", timing);
        }
        break;
      }
      case "summary":
        this.end = e;
        for (const s of e.execution?.steps ?? []) {
          const state = signals[s.evidence] ?? (s.evidence || (s.receipt === "ok" ? "效果未验证" : "无核验"));
          const detail = [s.operation, s.receipt, s.delivery, s.reason, s.detail, state,
            s.plan_call ? "规划 #" + s.plan_call : "", s.ms != null ? duration(s.ms) : ""].filter(Boolean);
          note("动作 #" + s.index, s.receipt === "ok" ? "" : "warn", detail.join(" · "));
        }
        if (!this.asr) this.transcript.textContent = "无已提交的 ASR 文本";
        this.raw.append("\n" + pretty(e));
        break;
      case "omitted": this.gap = true; this.line(e.ms, "记录超过上限", "warn"); break;
    }
    const [status, tone] = outcome(this);
    this.badge.textContent = status + (this.gap ? " · 日志不完整" : "");
    this.badge.className = "status " + tone;
    this.problem.className = "problem " + (tone === "ok" ? "warn" : "bad");
    this.issue = this.gap || this.fault || this.refused || tone === "bad" || tone === "warn";
    this.stats.replaceChildren();
    for (const [role, label] of Object.entries(roles)) {
      const calls = [...this.calls.values()].map(v => v.call).filter(c => c.role === role);
      const count = this.end?.counts[role] ?? calls.length;
      const ms = this.end?.total_ms[role] ?? calls.reduce((n, c) => n + (c.ms ?? 0), 0);
      const stat = el("span", "stat", label + " ");
      stat.append(el("b", "", "×" + count), count ? " · " + duration(ms) : "");
      this.stats.append(stat);
    }
    this.stats.append(el("span", "stat", "下发 " + this.sent + " · 接受 " + this.accepted + " · 拒绝 " + this.refused));
    if (this.end) this.stats.append(el("span", "stat", "总计 " + duration(this.end.elapsed_ms)));
  }
}

export class SessionLog {
  constructor() {
    this.panel = document.querySelector("#session");
    this.list = document.querySelector("#turns");
    this.filter = document.querySelector("#issues");
    this.state = document.querySelector("#log-state");
    this.filter.onclick = () => {
      this.onlyIssues = !this.onlyIssues;
      this.refresh();
    };
    document.querySelector("#collapse").onclick = () => {
      for (const t of this.turns.values()) t.root.open = false;
    };
    this.reset();
  }

  reset() {
    clearTimeout(this.timer);
    const socket = this.socket;
    this.socket = null;
    socket?.close();
    this.turns = new Map();
    this.pictures = [];
    this.onlyIssues = false;
    this.evicted = 0;
    this.list.replaceChildren();
    this.panel.hidden = true;
    document.body.classList.remove("paired");
    this.state.className = "";
    this.state.textContent = "正在连接日志…";
    this.refresh();
  }

  show() {
    document.body.classList.add("paired");
    this.panel.hidden = false;
    clearTimeout(this.timer);
    this.timer = setTimeout(() => {
      if (!this.panel.hidden && !this.socket) this.unavailable();
    }, 5000);
  }

  unavailable() {
    this.state.textContent = "日志连接已断开 · 音频通道独立运行";
    this.state.className = "bad";
  }

  connect(ticket) {
    clearTimeout(this.timer);
    const socket = this.socket = new WebSocket("wss://" + location.host + "/session");
    socket.onopen = () => { if (socket === this.socket) socket.send(ticket); };
    socket.onclose = socket.onerror = () => { if (socket === this.socket) this.unavailable(); };
    socket.onmessage = ({ data }) => {
      if (socket !== this.socket) return;
      if (data === "waiting") {
        this.state.textContent = "等待桌面日志源 · 若一直没有日志，请在本机退出 Doppio Live，用 start.command --app-only 重新启动并配对。音频服务可保持运行。";
        this.state.className = "warn";
        return;
      }
      if (data === "ready" || this.state.className === "warn") {
        this.state.textContent = "实时日志已连接";
        this.state.className = "ok";
        if (data === "ready") return;
      }
      try {
        this.push(JSON.parse(data));
      } catch {
        this.state.textContent = "部分事件无法显示";
        this.state.className = "warn";
      }
    };
  }

  push(event) {
    const key = event.started_us;
    let turn = this.turns.get(key);
    if (!turn) {
      turn = new Turn(event, this);
      this.turns.set(key, turn);
      this.list.prepend(turn.root);
      if (this.turns.size > 60) {
        const [oldKey, old] = this.turns.entries().next().value;
        this.turns.delete(oldKey);
        this.pictures = this.pictures.filter(img => !old.root.contains(img));
        old.root.remove();
        this.evicted++;
      }
    }
    turn.push(event);
    this.refresh();
  }

  refresh() {
    const turns = [...this.turns.values()];
    let issues = 0, actions = 0;
    for (const turn of turns) {
      if (turn.issue) issues++;
      actions += turn.sent;
      turn.root.hidden = this.onlyIssues && !turn.issue;
    }
    document.querySelector("#counts").textContent = (this.evicted ? "最近 " : "") +
      turns.length + " 轮　·　" + actions + " 次下发　·　" + issues + " 轮需关注";
    this.filter.setAttribute("aria-pressed", String(this.onlyIssues));
    const hint = document.querySelector("#hint");
    hint.hidden = Boolean(this.onlyIssues ? issues : turns.length);
    hint.textContent = this.onlyIssues ? "当前没有需要关注的轮次。" :
      "等待第一句语音。识别、模型调用和执行回执将在这里实时更新。";
  }
}
