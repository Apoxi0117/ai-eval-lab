const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const core = require("../web/core.js");

const demo = fs.readFileSync(path.join(__dirname, "../../data/hardware_assistant_demo.jsonl"), "utf8");

test("demo scores, device checks and pairing use the desktop example dataset", () => {
  const plan = core.parseData(demo, "demo.jsonl", false);
  const exact = plan.map(row => core.score(row, core.EXACT, {}));
  const normalized = plan.map(row => core.score(row, core.NORMALIZED, {}));
  assert.equal(exact.filter(row => row.rule_pass).length, 8);
  assert.equal(normalized.filter(row => row.rule_pass).length, 9);
  assert.equal(core.paired({ answers: exact }, "演示模型 A", "演示模型 B").length, 8);
  const run = { plan, answers: exact, rule: core.EXACT, reviews: {} };
  const report = core.report(run, "演示模型 A");
  assert.equal(report.decision, "暂缓发布");
  assert.equal(report.required, 1);
  assert.equal(exact.find(row => row.id === "HW-04").device_pass, false);
  assert.equal(core.normalize("  Ｓtraße　Ａ ", { "ß": "ss" }), "strasse a");
});

test("CSV import keeps quoted multiline input, leading zeroes and empty answer", () => {
  const rows = core.parseData('\ufeffid,input,expected,actual\r\n001,"第一行\r\n第二行",NA,\r\n', "test.CSV", false);
  assert.equal(rows[0].id, "001");
  assert.equal(rows[0].input, "第一行\r\n第二行");
  assert.equal(rows[0].actual, "");
  assert.throws(() => core.parseData("id,input,expected,actual\n001,a,b,\"x", "test.csv", false), /引号/);
  const output = core.csvExport([{ value: "=example" }], ["value"]);
  assert.match(output, /"'=example"/);
});

test("offline devices keep their prior state and reject unrecognized commands", () => {
  assert.deepEqual(core.execute(true, true, "ALERT_MOTION_OFF"), { result: "指令已执行", after: false });
  assert.deepEqual(core.execute(false, true, "ALERT_MOTION_OFF"), { result: "设备离线", after: true });
  assert.deepEqual(core.execute(true, true, "constructor"), { result: "设备无法识别指令", after: true });
});

test("API request construction keeps reference answers local and failed models stop independently", async () => {
  const a = core.targetOf("A", "OpenAI", "example", "", "test-key");
  const b = core.targetOf("B", "DeepSeek", "example", "", "test-key");
  assert.throws(() => core.targetOf("A", "自定义", "test", "http://example.com", "test-key"), /HTTPS/);
  const plan = [a, b].flatMap(target => ["001", "002"].map(id => ({ id, model: target.name, input: "prompt", expected: "reference" })));
  const requests = [];
  const results = await core.collect(plan, [a, b], async (target, payload) => {
    requests.push({ target, payload });
    return target.name === a.name ? { error: "HTTP 401", stop: true } : { actual: "ok", latency_ms: 2 };
  });
  assert.equal(requests.length, 3);
  assert.equal(results.answers.length, 2);
  assert.equal(results.failures.length, 2);
  assert.equal(requests[0].payload.max_completion_tokens, 1024);
  assert.equal(requests[1].payload.thinking.type, "disabled");
  assert.ok(requests.every(item => !JSON.stringify(item.payload).includes("reference")));
});

test("release acceptance waits for checklist review and flags a comparable regression", () => {
  const question = core.recordOf({ id: "001", input: "Q", expected: "A", required: true, checkpoints: ["要点"] }, true);
  question.model = "demo";
  const answer = core.score(Object.assign({}, question, { actual: "另一种说法" }), core.EXACT, {});
  const before = { plan: [question], answers: [answer], rule: core.EXACT, reviews: {} };
  assert.equal(core.report(before, "demo").decision, "待补测");
  before.reviews[core.caseKey(question)] = { checks: { "要点": "满足" } };
  assert.equal(core.report(before, "demo").decision, "可发布");
  const after = Object.assign({}, before, { reviews: { [core.caseKey(question)]: { checks: { "要点": "缺失" } } } });
  assert.equal(core.report(after, "demo", before, "demo").regressions, 1);
});

test("shared tool scenarios preserve structured arguments and reject text in place of a native call", () => {
  const source = fs.readFileSync(path.join(__dirname, "../../data/agent_tool_questions.jsonl"), "utf8");
  const questions = core.parseData(source, "agent.jsonl", true);
  const [native, , plain] = questions;
  assert.equal(questions.length, 3);
  assert.equal(core.score({ ...native, actual: native.expected, api_native_tool_calls: 0 }, core.EXACT, {}).rule_pass, false);
  assert.equal(core.score({ ...native, actual: native.expected, api_native_tool_calls: 1 }, core.EXACT, {}).rule_pass, true);
  assert.equal(core.score({ ...plain, actual: plain.expected, api_native_tool_calls: 0 }, core.EXACT, {}).rule_pass, true);
  const exported = core.csvExport(questions, ["id", "input", "expected", "score_rule", "tools"]);
  assert.deepEqual(core.parseData(exported, "agent.csv", true)[0].tools, native.tools);
});

test("API runs include a versioned prompt and optional tools, and distinguish zero cost from missing cost", async () => {
  const target = core.targetOf("A", "OpenRouter", "model", "", "key");
  target.prompt = "format-v1";
  const row = { id: "001", input: "Q", expected: "A", model: target.name, tools: [{ type: "function" }] };
  const result = await core.collect([row, { ...row, id: "002" }], [target], async (_, payload) => {
    assert.deepEqual(payload.messages, [{ role: "system", content: "format-v1" }, { role: "user", content: "Q" }]);
    assert.equal(payload.tools, row.tools);
    return { actual: "text", tool_actual: "native", tool_calls: 1, total_tokens: 5, cost_usd: 0 };
  });
  assert.equal(result.answers[0].actual, "native");
  assert.equal(result.answers[0].api_cost_usd, 0);
  const missing = await core.collect([row], [target], async () => ({ actual: "text" }));
  assert.equal(missing.answers[0].api_cost_usd, undefined);
});

test("comparable repeated failures are distinguishable from unchanged passes", () => {
  const row = core.recordOf({ id: "001", input: "Q", expected: "A", actual: "B", model: "model" }, false);
  const run = { plan: [row], answers: [core.score(row, core.EXACT, {})], rule: core.EXACT };
  assert.equal(core.report(run, "model", run, "model").details[0].change, "持续失败");
});

test("new manual review statuses override a passing rule with distinct release outcomes", () => {
  const row = core.recordOf({ id: "001", input: "Q", expected: "A", actual: "A", model: "model", required: true }, false);
  const run = { plan: [row], answers: [core.score(row, core.EXACT, {})], rule: core.EXACT, reviews: {} };
  run.reviews[core.caseKey(row)] = { status: "部分满足" };
  assert.equal(core.report(run, "model").decision, "暂缓发布");
  run.reviews[core.caseKey(row)] = { status: "无法判断" };
  const report = core.report(run, "model");
  assert.equal(report.decision, "待补测");
  assert.equal(report.pending, 1);
  assert.match(report.details[0].reason, /待补证据/);
});
