(function (root) {
  "use strict";
  const EXACT = "exact_match", NORMALIZED = "normalized_match", TOOL = "tool_call";
  const BADCASES = ["意图识别错误", "参数提取错误", "模型幻觉", "工具调用错误", "指令执行失败", "上下文错误", "其他"];
  const ACTIONS = { ALERT_MOTION_ON: true, ALERT_MOTION_OFF: false };
  const PASS = "通过", FAIL = "失败", PENDING = "待补测";
  const REVIEW_OPTIONS = ["待复核", "语义通过", "部分满足", "语义失败", "无法判断"];
  const SPACE = /[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+/g;
  const has = (object, key) => Object.prototype.hasOwnProperty.call(object, key);

  function normalize(text, casefold) {
    return Array.from(text.normalize("NFKC"), char => has(casefold, char) ? casefold[char] : char.toLowerCase())
      .join("").replace(SPACE, " ").replace(/^ | $/g, "");
  }

  function execute(online, before, action) {
    if (!has(ACTIONS, action)) return { result: "设备无法识别指令", after: before };
    if (!online) return { result: "设备离线", after: before };
    return { result: "指令已执行", after: ACTIONS[action] };
  }

  function score(row, rule, casefold) {
    const applied = row.score_rule || rule;
    if (applied === TOOL) {
      const expected = JSON.parse(row.expected);
      let actual;
      try { actual = JSON.parse(row.actual); } catch (error) { actual = null; }
      const validCount = !row.tools || row.api_native_tool_calls === undefined || row.api_native_tool_calls === 1;
      const sameName = validCount && actual && actual.name === expected.name && Object.keys(actual).length === 2;
      const match = Boolean(sameName && canonical(actual.arguments) === canonical(expected.arguments));
      return { ...row, rule: applied, rule_pass: match, rule_reason: match ? "工具与参数一致" : "工具或参数不符合约定",
        badcase_hint: match ? "" : sameName ? "参数提取错误" : "工具调用错误" };
    }
    const exact = row.expected === row.actual;
    const match = applied === NORMALIZED
      ? normalize(row.expected, casefold) === normalize(row.actual, casefold) : exact;
    const scored = Object.assign({}, row, {
      rule: applied, rule_pass: match,
      rule_reason: !row.actual ? "模型返回空文本" : exact ? "原文完全一致"
        : match ? "规范化后文本一致" : "文本存在差异"
    });
    if (row.device_test) {
      const camera = row.device_test;
      const result = execute(camera.online, camera.alert_before, row.actual);
      scored.device_pass = exact && result.after === camera.alert_after &&
        result.result === (camera.online ? "指令已执行" : "设备离线");
      scored.device_result = result.result;
      scored.device_alert_after = result.after;
    }
    return scored;
  }

  function canonical(value) {
    if (!value || typeof value !== "object") return JSON.stringify(value);
    if (Array.isArray(value)) return "[" + value.map(canonical).join(",") + "]";
    return "{" + Object.keys(value).sort().map(key => JSON.stringify(key) + ":" + canonical(value[key])).join(",") + "}";
  }

  function csvRecords(text) {
    const rows = [], line = [];
    let field = "", quoted = false, ended = false;
    function addField() {
      line.push(field);
      field = "";
      ended = false;
    }
    function addRow() {
      addField();
      if (line.length > 1 || line[0]) rows.push(line.slice());
      line.length = 0;
    }
    for (let index = 0; index < text.length; index++) {
      const char = text[index];
      if (quoted) {
        if (char === '"' && text[index + 1] === '"') { field += '"'; index++; }
        else if (char === '"') { quoted = false; ended = true; }
        else field += char;
      } else if (char === ",") addField();
      else if (char === "\r" || char === "\n") {
        if (char === "\r" && text[index + 1] === "\n") index++;
        addRow();
      } else if (!field && !ended && char === '"') quoted = true;
      else if (ended || char === '"') throw new Error("CSV 引号格式有误。");
      else field += char;
    }
    if (quoted) throw new Error("CSV 引号未闭合。");
    addRow();
    const header = (rows.shift() || []).map(name => name.trim());
    if (new Set(header).size !== header.length || header.includes("")) throw new Error("CSV 表头重复或留空。");
    return rows.map((row, index) => {
      if (header.length !== row.length) throw new Error("CSV 第 " + (index + 2) + " 条记录列数有误。");
      const record = Object.create(null);
      header.forEach((name, column) => { record[name] = row[column]; });
      return record;
    });
  }

  function recordOf(item, questionsOnly) {
    if (!item || typeof item !== "object" || Array.isArray(item)) throw new Error("每条记录需要是一个对象。");
    const result = {};
    for (const name of ["id", "input", "expected"]) {
      if (name === "expected" && item.score_rule === TOOL && item.expected && typeof item.expected === "object") {
        result.expected = JSON.stringify(item.expected);
        continue;
      }
      if (typeof item[name] !== "string" || !item[name].trim()) throw new Error("缺少非空文本字段 " + name + "。");
      result[name] = name === "id" ? item[name].trim() : item[name];
    }
    result.category = typeof item.category === "string" && item.category.trim() ? item.category.trim() : "未分类";
    const required = typeof item.required === "string" ? item.required.trim().toLowerCase() : item.required;
    if (![undefined, null, "", true, false, "true", "false", "1", "0"].includes(required)) {
      throw new Error("required 请填 true 或 false。");
    }
    result.required = [true, "true", "1"].includes(required);
    result.score_rule = typeof item.score_rule === "string" ? item.score_rule.trim() : "";
    if (result.score_rule && ![EXACT, NORMALIZED, TOOL].includes(result.score_rule)) throw new Error("单题匹配规则有误。");
    if (result.score_rule === TOOL) {
      const expected = typeof result.expected === "string" ? JSON.parse(result.expected) : result.expected;
      if (!expected || typeof expected.name !== "string" || !expected.name || !expected.arguments ||
          typeof expected.arguments !== "object" || Array.isArray(expected.arguments) || Object.keys(expected).length !== 2) {
        throw new Error("工具题参考答案需包含工具名 name 与参数对象 arguments。");
      }
      result.expected = JSON.stringify(expected);
      if (item.tools) {
        const tools = typeof item.tools === "string" ? JSON.parse(item.tools) : item.tools;
        if (!Array.isArray(tools) || !tools.length || tools.some(tool =>
          !tool || tool.type !== "function" || !tool.function || typeof tool.function.name !== "string")) {
          throw new Error("tools 需要是 OpenAI 兼容工具列表。");
        }
        result.tools = tools;
      }
    }
    let checks = item.checkpoints || [];
    if (typeof checks === "string") checks = checks.trim().startsWith("[") ? JSON.parse(checks) : checks.split("|");
    if (!Array.isArray(checks) || checks.some(point => typeof point !== "string" || !point.trim()) || checks.length > 10) {
      throw new Error("检查要点需要是 1 到 10 项非空文本。");
    }
    result.checkpoints = checks.map(point => point.trim());
    if (new Set(result.checkpoints).size !== result.checkpoints.length) throw new Error("检查要点不能重复。");
    if (item.device_test && !(typeof item.device_test === "string" && !item.device_test.trim())) {
      const test = typeof item.device_test === "string" ? JSON.parse(item.device_test) : item.device_test;
      if (!test || !["online", "alert_before", "alert_after"].every(key => typeof test[key] === "boolean") ||
          !has(ACTIONS, result.expected) || test.alert_after !== (test.online ? ACTIONS[result.expected] : test.alert_before)) {
        throw new Error("虚拟设备的动作码或预期状态有误。");
      }
      result.device_test = { online: test.online, alert_before: test.alert_before, alert_after: test.alert_after };
    }
    if (!questionsOnly) {
      if (typeof item.actual !== "string" && !(result.score_rule === TOOL && item.actual && typeof item.actual === "object")) {
        throw new Error("实际回答 actual 需要是文本或工具调用对象。");
      }
      result.actual = typeof item.actual === "string" ? item.actual : JSON.stringify(item.actual);
      result.model = typeof item.model === "string" && item.model.trim() ? item.model.trim() : "未命名模型";
      const latency = item.latency_ms;
      if (latency !== null && latency !== undefined && latency !== "") {
        if ((typeof latency !== "number" && typeof latency !== "string") ||
            !String(latency).trim() || !Number.isFinite(Number(latency)) || Number(latency) < 0) {
          throw new Error("延迟应为非负毫秒数。");
        }
        result.latency_ms = Number(latency);
      }
    }
    return result;
  }

  function caseKey(row) { return JSON.stringify([row.model || "", row.id]); }

  function parseData(text, filename, questionsOnly) {
    text = text.replace(/^\ufeff/, "");
    let values;
    if (/\.csv$/i.test(filename)) values = csvRecords(text);
    else if (/\.jsonl$/i.test(filename)) values = text.split("\n").filter(line => line.trim()).map((line, index) => {
      try { return JSON.parse(line); }
      catch (error) { throw new Error("JSONL 第 " + (index + 1) + " 条记录格式有误。"); }
    });
    else throw new Error("请选择 CSV 或 JSONL 文件。");
    if (!values.length || values.length > 300) throw new Error("手机端每次可导入 1 到 300 条记录。");
    const seen = new Set();
    return values.map((item, index) => {
      try {
        const row = recordOf(item, questionsOnly);
        const key = caseKey(row);
        if (seen.has(key)) throw new Error("模型与题号组合重复。");
        seen.add(key);
        return row;
      } catch (error) { throw new Error("第 " + (index + 1) + " 条记录 · " + error.message); }
    });
  }

  function targetOf(slot, provider, model, base, key) {
    const addresses = { OpenAI: "https://api.openai.com/v1", DeepSeek: "https://api.deepseek.com", OpenRouter: "https://openrouter.ai/api/v1" };
    const url = new URL(has(addresses, provider) ? addresses[provider] : base.trim());
    if (url.protocol !== "https:" || url.username || url.password || url.search || url.hash) {
      throw new Error("请填写不含凭据或参数的 HTTPS API 地址。");
    }
    if (!model.trim() || !/^[!-~]+$/.test(key.trim())) throw new Error("请填写模型 ID 和 API Key。");
    const path = url.pathname.replace(/\/+$/, "");
    url.pathname = path.endsWith("/chat/completions") ? path : path + "/chat/completions";
    return { name: slot + " · " + provider + " / " + model.trim(), provider: provider,
      model: model.trim(), endpoint: url.toString(), key: key.trim() };
  }

  function payloadFor(target, prompt, tools) {
    const messages = [{ role: "user", content: prompt }];
    if (target.prompt) messages.unshift({ role: "system", content: target.prompt });
    const request = { model: target.model, messages: messages, stream: false };
    request[target.provider === "OpenAI" ? "max_completion_tokens" : "max_tokens"] = 1024;
    if (target.provider === "DeepSeek") request.thinking = { type: "disabled" };
    if (tools) { request.tools = tools; request.tool_choice = "auto"; }
    return request;
  }

  async function collect(plan, targets, call, progress) {
    const answers = [], failures = [], stopped = new Set();
    let done = 0;
    for (const item of plan) {
      const target = targets.find(candidate => candidate.name === item.model);
      if (!target) throw new Error("模型配置和评测计划不一致。");
      if (stopped.has(item.model)) failures.push({ model: item.model, id: item.id, reason: "该模型前序调用中断。" });
      else {
        const result = await call(target, payloadFor(target, item.input, item.tools));
        if (result.error) {
          failures.push({ model: item.model, id: item.id, reason: result.error });
          if (result.stop) stopped.add(item.model);
        } else answers.push({ ...item, actual: item.tools && result.tool_actual !== undefined ? result.tool_actual : result.actual,
          latency_ms: result.latency_ms, api_native_tool_calls: result.tool_calls, api_total_tokens: result.total_tokens,
          api_cost_usd: target.provider === "OpenRouter" && typeof result.cost_usd === "number" ? result.cost_usd : undefined });
      }
      if (progress) progress(++done, plan.length);
    }
    return { answers: answers, failures: failures };
  }

  function verdict(question, answer, review) {
    if (!answer) return PENDING;
    if (question.device_test && !answer.device_pass) return FAIL;
    if (review && ["语义失败", "部分满足"].includes(review.status)) return FAIL;
    if (review && review.status === "无法判断") return PENDING;
    if (question.checkpoints.length) {
      const checks = review && review.checks || {};
      if (question.checkpoints.some(point => checks[point] === "缺失")) return FAIL;
      return question.checkpoints.every(point => checks[point] === "满足") ? PASS : PENDING;
    }
    return answer.rule_pass ? PASS : FAIL;
  }

  function report(run, model, baseline, baselineModel) {
    const answers = new Map(run.answers.map(row => [caseKey(row), row]));
    const reviews = run.reviews || {};
    const oldPlan = baseline ? baseline.plan.filter(row => row.model === baselineModel) : [];
    const oldCases = new Map(oldPlan.map(row => [row.id, row]));
    const oldAnswers = new Map(baseline ? baseline.answers.map(row => [caseKey(row), row]) : []);
    const plan = run.plan.filter(row => row.model === model);
    const ids = new Set(plan.map(row => row.id));
    let regressions = 0, comparable = 0;
    const details = plan.map(item => {
      const answer = answers.get(caseKey(item)), review = reviews[caseKey(item)];
      const status = verdict(item, answer, review);
      const reviewReasons = { 部分满足: "人工复核：部分满足", 无法判断: "人工复核：无法判断，待补证据" };
      const reason = answer && (!item.device_test || answer.device_pass) && review ? reviewReasons[review.status] || "" : "";
      const prior = oldCases.get(item.id);
      let change = "";
      if (baseline && !prior) change = "基线无此题";
      if (prior) {
        const same = ["input", "expected", "category", "checkpoints", "device_test", "tools"].every(
          field => JSON.stringify(item[field]) === JSON.stringify(prior[field])
        ) && (item.score_rule || run.rule) === (prior.score_rule || baseline.rule);
        const oldStatus = verdict(prior, oldAnswers.get(caseKey(prior)), (baseline.reviews || {})[caseKey(prior)]);
        if (!same) change = "评分条件变化";
        else if ([status, oldStatus].includes(PENDING)) change = "缺少可判定结果";
        else {
          comparable++;
          change = status === oldStatus ? (status === FAIL ? "持续失败" : "持续通过") : status === PASS ? "已修好" : "退步";
          if (change === "退步") regressions++;
        }
      }
      return { id: item.id, category: item.category, required: item.required, status, reason, change };
    });
    oldPlan.filter(item => item.required && !ids.has(item.id)).forEach(item => details.push(
      { id: item.id, category: item.category, required: true, status: PENDING, change: "本轮无此题" }
    ));
    const must = details.filter(item => item.required), omitted = (run.omitted || []).filter(id => !details.some(row => row.id === id));
    const pending = details.filter(item => item.status === PENDING).length + omitted.length;
    const decision = regressions || must.some(item => item.status === FAIL) ? "暂缓发布"
      : pending || (baseline && !comparable) ? PENDING : must.length ? "可发布" : "待设置必测题";
    return { decision, details, pending, regressions, comparable, omitted,
      required: must.length, passed: must.filter(item => item.status === PASS).length };
  }

  function csvExport(rows, fields) {
    function quote(value) {
      const raw = value == null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value);
      const escaped = typeof value === "string" && /^(?:[\t\r\n]|\s*[=+\-@＝＋－＠])/.test(raw) ? "'" + raw : raw;
      return '"' + escaped.replace(/"/g, '""') + '"';
    }
    return "\ufeff" + [fields, ...rows.map(row => fields.map(key => row[key]))].map(row => row.map(quote).join(",")).join("\r\n");
  }

  function paired(run, first, second) {
    const side = new Map(run.answers.filter(row => row.model === second).map(row => [row.id, row]));
    const pairs = [];
    for (const left of run.answers.filter(row => row.model === first)) {
      const right = side.get(left.id);
      if (!right || !["input", "expected", "category", "rule", "checkpoints", "device_test", "tools"].every(
        field => JSON.stringify(left[field]) === JSON.stringify(right[field])
      )) continue;
      pairs.push({ id: left.id, first: left.rule_pass, second: right.rule_pass });
    }
    return pairs;
  }

  const core = { EXACT, NORMALIZED, TOOL, BADCASES, REVIEW_OPTIONS, ACTIONS, normalize, execute, score, parseData, recordOf,
    caseKey, targetOf, payloadFor, collect, report, csvExport, paired };
  if (typeof module === "object" && module.exports) module.exports = core;
  else root.LabCore = core;
}(typeof window === "undefined" ? globalThis : window));
