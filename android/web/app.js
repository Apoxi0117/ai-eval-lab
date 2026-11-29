(function () {
  "use strict";
  const core = window.LabCore;
  const seed = window.LabSeed;
  const screen = document.getElementById("screen");
  const nav = Array.from(document.querySelectorAll("[data-page]"));
  const file = document.getElementById("browser-file");
  const notices = document.getElementById("notice");
  const desk = { page: "eval", rule: core.EXACT, importing: "", bankId: "", runId: "", model: "",
    baseline: "", sample: "", busy: false, retry: false, pair: [], camera: null };
  const callbacks = new Map();
  const ruleNames = { exact_match: "逐字匹配", normalized_match: "规范化匹配" };
  const csvFields = ["id", "input", "expected", "actual", "category", "model", "required", "score_rule",
    "checkpoints", "device_test", "latency_ms", "rule", "rule_pass", "rule_reason", "device_pass",
    "device_result", "device_alert_after", "semantic_review", "review_note", "checkpoint_review"];
  const escape = text => String(text == null ? "" : text).replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[char]);
  let noticeTimer;

  function read(key) {
    return JSON.parse(localStorage.getItem("lab." + key) || "[]");
  }
  function save(key, value) {
    try { localStorage.setItem("lab." + key, JSON.stringify(value)); }
    catch (error) { throw new Error("手机存储不足。可先导出并删除旧记录。"); }
  }
  function id() { return Date.now().toString(36) + Math.random().toString(36).slice(2, 9); }
  function option(value, label, selected) {
    return '<option value="' + escape(value) + '"' + (value === selected ? " selected" : "") + ">" + escape(label) + "</option>";
  }
  function action(name, label, primary, value) {
    return '<button type="button" data-action="' + name + '"' + (value === undefined ? "" : ' data-value="' + escape(value) + '"') +
      (primary ? ' class="primary"' : "") + ">" + escape(label) + "</button>";
  }
  function title(text, help) { return "<h1>" + text + "</h1>" + (help ? "<p>" + help + "</p>" : ""); }
  function options(values, selected) { return values.map(value => option(value, value, selected)).join(""); }
  function checked(value) { return value ? " checked" : ""; }
  function stat(value, label) { return '<div class="stat"><strong>' + escape(value) + "</strong><span>" + label + "</span></div>"; }
  function reviewKey(row, run) { return (run.reviews || {})[core.caseKey(row)] || {}; }
  function choosePage(page) {
    desk.page = page;
    desk.retry = false;
    render();
    window.scrollTo(0, 0);
  }
  window.showNotice = function (text) {
    clearTimeout(noticeTimer);
    notices.textContent = text;
    notices.hidden = false;
    noticeTimer = setTimeout(() => { notices.hidden = true; }, 4200);
  };

  function targetFields(slot, fixed) {
    const preset = fixed ? fixed.provider : slot === "A" ? "OpenAI" : "DeepSeek";
    const model = fixed ? fixed.model : preset === "OpenAI" ? "gpt-4.1-mini" : "deepseek-flash";
    return '<fieldset><legend>模型 ' + slot + '</legend>' +
      (fixed ? '<small>' + escape(fixed.name) + '</small>' :
        '<label>服务商<select name="provider' + slot + '" data-provider="' + slot + '">' +
        options(["OpenAI", "DeepSeek", "自定义"], preset) + '</select></label>' +
        '<label>模型 ID<input name="model' + slot + '" value="' + escape(model) + '"></label>') +
      '<label data-endpoint="' + slot + '"' + (preset === "自定义" ? "" : ' hidden class="hidden"') +
      '>HTTPS API 地址<input name="endpoint' + slot + '" placeholder="https://api.example.com/v1"></label>' +
      '<label>API Key<input name="key' + slot + '" type="password" autocomplete="off"></label></fieldset>';
  }

  function renderEval() {
    const bank = read("bank");
    return '<section>' + title("运行评测", "选择现成的回答，或通过 API 自动发题。") +
      '<label>默认匹配规则<select id="default-rule">' + Object.keys(ruleNames).map(
        rule => option(rule, ruleNames[rule], desk.rule)).join("") + '</select></label></section>' +
      '<section class="panel"><h2>离线评测</h2><div class="actions">' +
      action("demo", "运行内置演示", true) + action("import", "导入一个文件", false, "answers") +
      '</div><details><summary>比较两个文件</summary><div class="actions">' +
      action("import", desk.pair[0] ? "替换模型 A" : "上传模型 A", false, "pairA") +
      action("import", desk.pair[1] ? "替换模型 B" : "上传模型 B", false, "pairB") +
      (desk.pair[0] && desk.pair[1] ? action("pair", "开始对比", true) : "") +
      '</div></details></section>' +
      '<section class="panel"><h2>API 自动评测</h2><form id="api-form">' +
      '<label>题库<select name="source">' + option("demo", "内置智能硬件题目", "demo") +
      (bank.length ? option("bank", "我的题库（" + bank.length + " 道）", "demo") : "") + '</select></label>' +
      '<label>每个模型最多测试的题数<input name="limit" type="number" min="1" max="10" value="3" required></label>' +
      targetFields("A") +
      '<details><summary>对比第二个模型</summary><label class="check"><input name="second" type="checkbox">启用模型 B</label>' +
      targetFields("B") + '</details><small>每个模型最多发 10 道题。云端调用可能收费，参考答案仅用于本机评测。</small>' +
      '<button class="primary">开始 API 评测</button></form></section>';
  }

  function renderBank() {
    const rows = read("bank");
    const row = rows.find(item => item.id === desk.bankId) || {};
    const test = row.device_test;
    const mode = test ? test.online ? "设备在线" : "设备离线" : "不执行设备测试";
    return '<section>' + title("我的题库", "保存题目和验收要求，再把它们交给评测。") +
      '<div class="actions">' + action("seed", "复制内置题目") + action("import", "导入题库", false, "questions") +
      action("bank-export", "导出题库") + '</div></section>' +
      '<section class="panel"><label>选择题目<select id="bank-choice">' + option("", "新增题目", desk.bankId) +
      rows.map(item => option(item.id, item.id + " · " + item.input, desk.bankId)).join("") + '</select></label>' +
      '<form id="bank-form"><label>题号<input name="id" required value="' + escape(row.id) + '"' +
      (row.id ? " readonly" : "") + '></label><label>场景<input name="category" value="' + escape(row.category) +
      '"></label><label>题目<textarea name="input" required>' + escape(row.input) +
      '</textarea></label><label>参考答案<textarea name="expected" required>' + escape(row.expected) +
      '</textarea></label><label class="check"><input name="required" type="checkbox"' + checked(row.required) + '>标为必测题</label>' +
      '<label>检查要点<input name="points" placeholder="先解绑 | 再添加" value="' + escape(
        row.checkpoints && row.checkpoints.length ? JSON.stringify(row.checkpoints) : ""
      ) + '"></label><label>单题匹配规则<select name="rule">' + option("", "使用默认规则", row.score_rule) +
      Object.keys(ruleNames).map(rule => option(rule, ruleNames[rule], row.score_rule)).join("") +
      '</select></label><label>虚拟摄像头<select name="device">' + options(
        ["不执行设备测试", "设备在线", "设备离线"], mode) + '</select></label>' +
      '<label class="check"><input type="checkbox" name="before"' + checked(!test || test.alert_before) +
      '>初始提醒开启</label><button class="primary">保存题目</button></form>' +
      (row.id ? '<details><summary>移除题目</summary>' + action("bank-delete", "从当前题库删除此题") + '</details>' : "") +
      '</section>';
  }

  function runLabel(run) {
    return run.source + " · " + new Date(run.created).toLocaleString("zh-CN");
  }
  function renderHistory() {
    const runs = read("runs");
    const run = runs.find(item => item.id === desk.runId);
    if (!run) {
      return '<section>' + title("评测历史", runs.length ? "" : "完成一次评测后，结果会保存在这台手机上。") +
        runs.map(item => '<button type="button" class="entry" data-action="open-run" data-value="' + item.id + '">' +
        escape(runLabel(item)) + '<small>' + item.answers.length + '/' + item.plan.length + ' 条回答</small></button>').join("") +
        '</section>';
    }
    const models = Array.from(new Set(run.plan.map(row => row.model)));
    const model = models.includes(desk.model) ? desk.model : models[0];
    desk.model = model;
    const answers = run.answers.filter(row => row.model === model);
    const baseline = runs.find(item => item.id === desk.baseline && item.id !== run.id);
    const baselineModel = baseline && (baseline.plan.some(row => row.model === model) ? model : baseline.plan[0].model);
    const report = core.report(run, model, baseline, baselineModel);
    const other = models.find(item => item !== model);
    const pairs = other ? core.paired(run, model, other) : [];
    const passed = answers.filter(row => row.rule_pass).length;
    const sample = answers.find(row => row.id === desk.sample);
    const failureList = run.failures.length ? '<details><summary>查看 ' + run.failures.length + ' 项未取得的回答</summary>' +
      run.failures.map(row => '<p>' + escape(row.model + " / " + row.id + " · " + row.reason) + '</p>').join("") + '</details>' : "";
    const retry = desk.retry ? renderRetry(run) : run.failures.length && run.targets && !runs.some(item => item.parent === run.id)
      ? action("retry", "仅重试未取得回答的题") : "";
    return '<section>' + action("history", "返回历史") + title("评测记录", escape(runLabel(run))) +
      '<label>查看模型<select id="history-model">' + options(models, model) + '</select></label><div class="stats">' +
      stat(answers.length, "收到回答") + stat(answers.length ? Math.round(100 * passed / answers.length) + "%" : "—", "规则通过率") +
      stat(answers.length - passed, "规则失败") + '</div>' + failureList + retry + '</section>' +
      (other ? '<section class="panel"><h2>同轮模型对比</h2><p>同题 ' + pairs.length + ' 道 · ' +
      escape(model) + ' 通过 ' + pairs.filter(row => row.first).length + ' 道 · ' + escape(other) + ' 通过 ' +
      pairs.filter(row => row.second).length + ' 道</p><details><summary>规则结果有分歧的题号</summary><p>' +
      escape(pairs.filter(row => row.first !== row.second).map(row => row.id).join("、") || "未发现分歧") +
      '</p></details></section>' : "") +
      '<section class="panel"><h2>发布验收</h2><label>对比基线<select id="history-baseline">' +
      option("", "仅验收本轮", desk.baseline) + runs.filter(item => item.id !== run.id).map(
        item => option(item.id, runLabel(item), desk.baseline)).join("") + '</select></label><h3>' +
      escape(report.decision) + '</h3><div class="stats">' +
      stat(report.passed + "/" + report.required, "必测通过") + stat(report.pending, "待补测") +
      stat(baseline ? report.regressions : "—", "退步") + '</div>' +
      (report.omitted.length ? '<p>未纳入的必测题 ' + escape(report.omitted.join("、")) + '</p>' : "") +
      '<details><summary>逐题验收结果</summary>' + report.details.map(item =>
        '<p>' + escape(item.id + " · " + item.status + (item.change ? " · " + item.change : "")) + '</p>').join("") +
      '</details>' + action("report-export", "导出发布报告") + '</section>' +
      '<section class="panel"><h2>回答与复核</h2><label>选择题目<select id="history-case">' +
      option("", "请选择题目", desk.sample) + answers.map(row => option(
        row.id, row.id + " · " + (row.rule_pass ? "规则通过" : "规则失败"), desk.sample)).join("") +
      '</select></label>' + (sample ? renderReview(run, sample) : "") + action("csv-export", "导出评测 CSV") +
      '<details><summary>删除历史记录</summary>' + action("run-delete", "删除这一轮记录") + '</details></section>';
  }

  function renderReview(run, row) {
    const review = reviewKey(row, run);
    return '<small>题目</small><pre>' + escape(row.input) + '</pre><small>参考答案</small><pre>' +
      escape(row.expected) + '</pre><small>实际回答</small><pre>' + escape(row.actual) +
      '</pre><p>' + escape(row.rule_reason + (row.device_result ? " · " + row.device_result : "")) +
      (row.latency_ms != null ? " · " + escape(row.latency_ms) + " ms" : "") +
      '</p><form id="review-form"><label>人工语义<select name="status">' + options(
        ["待复核", "语义通过", "语义失败"], review.status || "待复核") + '</select></label>' +
      row.checkpoints.map((point, index) => '<label>' + escape(point) + '<select name="point' + index + '">' +
        options(["待判断", "满足", "缺失"], (review.checks || {})[point] || "待判断") + '</select></label>').join("") +
      '<label>备注<input name="note" value="' + escape(review.note) + '"></label><button class="primary">保存标注</button></form>';
  }

  function renderRetry(run) {
    const models = new Set(run.failures.map(row => row.model));
    return '<form id="retry-form"><h3>补测未取得回答的题</h3><small>本次最多补发 ' + run.failures.length +
      ' 项。已有回答和原轮记录会保留。</small>' + run.targets.filter(target => models.has(target.name)).map(
        target => targetFields(target.slot, target)).join("") + '<button class="primary">开始重试</button></form>';
  }

  function renderCamera() {
    const result = desk.camera;
    return '<section>' + title("虚拟摄像头", "发送动作码，查看提醒状态是否按预期变化。") +
      '<form id="camera-form" class="panel"><label class="check"><input name="online" type="checkbox"' +
      checked(!result || result.online) + '>设备在线</label><label class="check"><input name="before" type="checkbox"' +
      checked(!result || result.before) + '>初始提醒已开启</label><label>动作码<select name="action">' +
      options(["ALERT_MOTION_OFF", "ALERT_MOTION_ON", "INVALID_ACTION"], result && result.action) +
      '</select></label><button class="primary">执行设备指令</button></form>' +
      (result ? '<div class="panel"><h2>' + escape(result.result) + '</h2><p>提醒从 ' + (result.before ? "开启" : "关闭") +
        ' 变为 ' + (result.after ? "开启" : "关闭") + '</p></div>' : "") + '</section>';
  }

  function render() {
    nav.forEach(button => {
      if (button.dataset.page === desk.page) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    });
    screen.innerHTML = { eval: renderEval, bank: renderBank, history: renderHistory, camera: renderCamera }[desk.page]();
  }
  function showRun(run) {
    desk.runId = run.id;
    desk.model = desk.baseline = desk.sample = "";
    choosePage("history");
  }
  function saveRun(source, plan, answers, failures, options) {
    const rule = options && options.rule || desk.rule;
    const run = Object.assign({
      id: id(), created: Date.now(), source: source, plan: plan, rule: rule,
      answers: answers.map(row => core.score(row, rule, seed.casefold)), failures: failures, reviews: {}
    }, options || {});
    save("runs", [run].concat(read("runs")));
    showRun(run);
  }
  function offline(rows, source) { saveRun(source, rows, rows, []); }
  function importFile(type) {
    desk.importing = type;
    if (window.AndroidLab) window.AndroidLab.openFile();
    else { file.value = ""; file.click(); }
  }
  window.receiveImport = function (filename, text) {
    try {
      let rows = core.parseData(text, filename, desk.importing === "questions");
      if (desk.importing === "questions") {
        const old = read("bank");
        save("bank", old.concat(rows.filter(row => !old.some(item => item.id === row.id))));
        render();
        window.showNotice("题库已导入，现有题号保留。");
      } else if (desk.importing === "pairA" || desk.importing === "pairB") {
        const index = desk.importing === "pairA" ? 0 : 1;
        if (new Set(rows.map(row => row.model)).size > 1) throw new Error("每份对比文件只放一个模型的输出。");
        desk.pair[index] = rows.map(row => Object.assign(row, { model: index === 0 ? "模型 A" : "模型 B" }));
        render();
        const panel = screen.querySelector("details");
        if (panel) panel.open = true;
        window.showNotice("文件已载入。");
      } else offline(rows, filename);
    } catch (error) { window.showNotice(error.message); }
  };
  file.onchange = function () {
    const input = file.files[0];
    if (input) input.text().then(text => window.receiveImport(input.name, text));
  };
  function download(name, mime, text) {
    if (window.AndroidLab) return window.AndroidLab.saveFile(name, mime, text);
    const url = URL.createObjectURL(new Blob([text], { type: mime }));
    const link = document.createElement("a");
    link.href = url; link.download = name;
    document.body.appendChild(link); link.click(); link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 200);
  }
  function ask(target, payload) {
    return new Promise(resolve => {
      const name = id();
      const timer = setTimeout(() => {
        callbacks.delete(name);
        resolve({ error: "API 请求超时。", stop: true });
      }, 45000);
      callbacks.set(name, result => { clearTimeout(timer); resolve(result); });
      window.AndroidLab.request(name, target.endpoint, target.key, JSON.stringify(payload));
    });
  }
  window.receiveApi = function (name, result) {
    const callback = callbacks.get(name);
    if (callback) { callbacks.delete(name); callback(JSON.parse(result)); }
  };

  function buildTarget(data, slot, fixed) {
    const target = core.targetOf(slot, fixed ? fixed.provider : data.get("provider" + slot),
      fixed ? fixed.model : data.get("model" + slot), data.get("endpoint" + slot) || "", data.get("key" + slot) || "");
    return Object.assign(target, { slot: slot });
  }
  function chosenQuestions() {
    const items = new Map();
    seed.demo.forEach(row => { if (!items.has(row.id)) items.set(row.id, core.recordOf(row, true)); });
    return Array.from(items.values());
  }
  async function runRemote(event, retry) {
    if (!window.AndroidLab) throw new Error("API 自动评测需要在安卓版中打开。");
    let plan, targets, original;
    const data = new FormData(event.target);
    if (retry) {
      original = read("runs").find(run => run.id === desk.runId);
      if (!original || read("runs").some(run => run.parent === original.id)) throw new Error("请打开最新的重试记录。");
      const failed = new Set(original.failures.map(core.caseKey));
      plan = original.plan.filter(row => failed.has(core.caseKey(row)));
      const names = new Set(plan.map(row => row.model));
      targets = original.targets.filter(target => names.has(target.name)).map(target => buildTarget(data, target.slot, target));
    } else {
      const questions = data.get("source") === "bank" ? read("bank") : chosenQuestions();
      const limit = Number(data.get("limit"));
      if (!Number.isInteger(limit) || limit < 1 || limit > 10) throw new Error("题数需在 1 到 10 之间。");
      const selected = questions.slice(0, limit);
      if (!selected.length) throw new Error("题库没有可评测的题。");
      targets = [buildTarget(data, "A")];
      if (data.get("second")) targets.push(buildTarget(data, "B"));
      plan = [].concat(...targets.map(target => selected.map(row => Object.assign({}, row, { model: target.name }))));
      desk.omitted = questions.slice(limit).filter(row => row.required).map(row => row.id);
    }
    if (plan.some(row => row.input.length > 8000)) throw new Error("API 评测的单题长度上限为 8000 字符。");
    desk.busy = true;
    const buttons = Array.from(screen.querySelectorAll("button")).concat(nav);
    buttons.forEach(button => { button.disabled = true; });
    try {
      const outcome = await core.collect(plan, targets, ask, (done, total) => window.showNotice("已处理 " + done + "/" + total + " 项"));
      if (retry) saveRun("API 失败重试", original.plan, original.answers.concat(outcome.answers), outcome.failures,
        { rule: original.rule, parent: original.id, targets: original.targets, reviews: original.reviews, omitted: original.omitted });
      else saveRun("API 自动评测", plan, outcome.answers, outcome.failures, {
        targets: targets.map(target => ({ name: target.name, model: target.model, provider: target.provider, slot: target.slot })),
        omitted: desk.omitted
      });
    } finally {
      desk.busy = false;
      nav.forEach(button => { button.disabled = false; });
      if (event.target.isConnected) buttons.forEach(button => { button.disabled = false; });
      event.target.querySelectorAll('[type="password"]').forEach(input => { input.value = ""; });
    }
  }

  screen.addEventListener("change", event => {
    const element = event.target;
    if (element.id === "default-rule") desk.rule = element.value;
    if (element.id === "bank-choice") { desk.bankId = element.value; render(); }
    if (element.id === "history-model") { desk.model = element.value; desk.sample = ""; render(); }
    if (element.id === "history-case") { desk.sample = element.value; render(); }
    if (element.id === "history-baseline") { desk.baseline = element.value; render(); }
    if (element.dataset.provider) {
      const slot = element.dataset.provider;
      const form = element.form;
      const settings = form.querySelector('[data-endpoint="' + slot + '"]');
      settings.hidden = element.value !== "自定义";
      settings.classList.toggle("hidden", settings.hidden);
      form.elements["model" + slot].value = { OpenAI: "gpt-4.1-mini", DeepSeek: "deepseek-flash" }[element.value] || "";
      form.elements["key" + slot].value = "";
    }
  });
  nav.forEach(button => { button.onclick = () => { if (!desk.busy) choosePage(button.dataset.page); }; });
  screen.addEventListener("click", function (event) {
    const button = event.target.closest("[data-action]");
    if (!button || desk.busy) return;
    const name = button.dataset.action, value = button.dataset.value;
    try {
      if (name === "demo") offline(seed.demo.map(row => core.recordOf(row, false)), "内置演示");
      if (name === "import") importFile(value);
      if (name === "pair") offline(desk.pair[0].concat(desk.pair[1]), "两文件对比");
      if (name === "seed") {
        const rows = read("bank");
        save("bank", rows.concat(chosenQuestions().filter(row => !rows.some(old => old.id === row.id))));
        render(); window.showNotice("内置题目已加入题库。");
      }
      if (name === "bank-export") download("question-bank.csv", "text/csv", core.csvExport(read("bank"), csvFields.filter(n => n !== "actual")));
      if (name === "bank-delete") {
        save("bank", read("bank").filter(item => item.id !== desk.bankId));
        desk.bankId = ""; render(); window.showNotice("题目已从当前题库移除。");
      }
      if (name === "open-run") showRun(read("runs").find(run => run.id === value));
      if (name === "history") { desk.runId = ""; choosePage("history"); }
      if (name === "retry") { desk.retry = true; render(); }
      if (name === "run-delete") {
        save("runs", read("runs").filter(run => run.id !== desk.runId));
        desk.runId = ""; choosePage("history");
      }
      if (name === "csv-export" || name === "report-export") {
        const runs = read("runs"), run = runs.find(item => item.id === desk.runId);
        if (name === "csv-export") download("ai-eval-results.csv", "text/csv", core.csvExport(run.answers.map(row => {
          const review = reviewKey(row, run);
          return Object.assign({}, row, { semantic_review: review.status, review_note: review.note, checkpoint_review: review.checks });
        }), csvFields));
        else {
          const baseline = runs.find(item => item.id === desk.baseline);
          const model = baseline && (baseline.plan.some(row => row.model === desk.model) ? desk.model : baseline.plan[0].model);
          const report = core.report(run, desk.model, baseline, model);
          const header = "# 发布验收报告\n\n" + report.decision + "\n\n";
          download("release-acceptance.md", "text/plain", header + report.details.map(
            row => "- " + row.id.replace(/[\r\n]/g, " ") + " · " + row.status + (row.change ? " · " + row.change : "")).join("\n"));
        }
      }
    } catch (error) { window.showNotice(error.message); }
  });
  screen.addEventListener("submit", async event => {
    event.preventDefault();
    if (desk.busy) return;
    const data = new FormData(event.target);
    const form = event.target.id;
    try {
      if (form === "api-form" || form === "retry-form") await runRemote(event, form === "retry-form");
      if (form === "camera-form") {
        const online = data.has("online"), before = data.has("before"), action = data.get("action");
        desk.camera = Object.assign({ online, before, action }, core.execute(online, before, action));
        render();
      }
      if (form === "bank-form") {
        const item = { id: data.get("id"), input: data.get("input"), expected: data.get("expected"), category: data.get("category"),
          required: data.has("required"), score_rule: data.get("rule"), checkpoints: data.get("points").trim() };
        if (data.get("device") !== "不执行设备测试") {
          const online = data.get("device") === "设备在线", before = data.has("before");
          item.device_test = { online: online, alert_before: before, alert_after: online ? core.ACTIONS[item.expected] : before };
        }
        const verified = core.recordOf(item, true), rows = read("bank");
        if (!desk.bankId && rows.some(row => row.id === verified.id)) throw new Error("题号已存在，请换一个题号。");
        save("bank", desk.bankId ? rows.map(row => row.id === desk.bankId ? verified : row) : rows.concat(verified));
        desk.bankId = verified.id; render(); window.showNotice("题目已保存。");
      }
      if (form === "review-form") {
        const runs = read("runs"), run = runs.find(item => item.id === desk.runId);
        const row = run.answers.find(item => item.id === desk.sample && item.model === desk.model);
        const checks = Object.create(null);
        row.checkpoints.forEach((point, index) => { checks[point] = data.get("point" + index); });
        run.reviews[core.caseKey(row)] = { status: data.get("status"), note: data.get("note"), checks: checks };
        save("runs", runs); render(); window.showNotice("标注已保存。");
      }
    } catch (error) { window.showNotice(error.message); }
  });

  render();
}());
