// Run with node tests/cloud-handoff.test.mjs. No sessions or network.
import { readFileSync } from "node:fs";
import { admission } from "../modules/vm-changes/skill/admission.mjs";
import { followUp } from "../modules/craft-task/skill/follow-up.mjs";

function check(condition, name) {
  if (!condition) throw new Error(name);
}

let sequence = 0;
const opaque = () => String(++sequence);
const selection = { kind: "saved", explicit: true, id: opaque() };
const threadId = opaque();
const observation = {
  threadId, kind: "saved", origin: "target-session", fresh: true,
  status: { source_config_id: selection.id },
};
const input = { selection, threadId, observation };
check(admission(input) === "eligible", "confirmed saved environment");
check(admission({ ...input, selection: { ...selection, explicit: false } })
  === "stop-before-launch", "no selector");
check(admission({ selection, threadId }) === "deny", "no status");
for (const patch of [
  { kind: "Default" }, { kind: "unknown" }, { status: {} },
  { status: { source_config_id: opaque() } }, { threadId: opaque() },
  { origin: "launcher" }, { fresh: false }, { error: true },
]) {
  check(admission({ ...input, observation: { ...observation, ...patch } })
    === "deny", "unverified observation");
}

const original = Object.freeze({ task: opaque(), thread: threadId, owner: opaque(), goal: opaque() });
const report = { partial: true, goalClosed: true, goalStatus: "complete", reason: "missing evidence",
  availableStep: "compare the outputs", criteria: "all outputs match" };
for (const canResume of [true, false]) {
  const result = followUp(original, { ...report, canResume });
  check(result.action === "return" && result.keepOpen, "partial with closed goal");
  check(Object.keys(original).every(k => result[k] === original[k]), "same assignment");
  check(result.goalAction === (canResume ? "resume-same-and-verify"
    : "record-limit-and-continue"), "goal recovery");
  check(result.reason === report.reason && result.next === report.availableStep &&
    result.criteria === report.criteria, "actionable return");
}
const manager = opaque();
const topManager = opaque();
const externalEntry = opaque();
const assigned = { ...original, manager, topManager, externalEntry };
const blocked = { ...report, goalClosed: false, goalStatus: "active", partial: false, blocked: true, responsive: true,
  delivery: "unsent", step: "read", done: "opened", remaining: "compare",
  source: "history", options: "request access" };

// A failed operation must preserve both the escalation and the original goal.
for (const [canResume, expected] of [
  [true, "resume-same-and-verify"],
  [false, "record-limit-and-continue"],
]) {
  const failed = { ...blocked, ...report, blocked: false, operationFailed: true,
    observedGoal: original.goal, canResume };
  const out = followUp(assigned, failed);
  check(out.goal === original.goal && out.goalAction === expected, "closed goal: " + expected);
  check(out.keepOpen && out.criterion === failed.criteria && out.criterionOwner === original.owner &&
    out.nextStep === failed.availableStep, "retain unresolved work: " + expected);
  check(out.action === "escalate-in-line" && out.recipient === manager &&
    out.notice.reason === failed.reason && out.notice.availableWork.includes(failed.availableStep),
    "preserve failure notice: " + expected);
}
check(followUp(original, blocked).action === "return", "available step");
check(followUp(assigned, { ...blocked, availableStep: null }).action === "escalate-in-line",
  "no available step");
for (const availableStep of ["   ", "\t\n", "", undefined, true, 1, {}]) {
  const result = followUp(assigned, { ...blocked, availableStep });
  check(result.action === "escalate-in-line" && result.keepOpen, "no substantive step");
}
check(followUp(assigned, { ...blocked, availableStep: "  compare outputs  " }).action
  === "return", "nonempty step with surrounding spaces");
for (const key of ["reason", "availableStep", "criteria"]) {
  let rejected = false;
  try { followUp(original, { ...report, [key]: "" }); } catch { rejected = true; }
  check(rejected, "incomplete return");
}

check(followUp(original, { ...report, accepted: true }).keepOpen, "partial wins");
check(followUp(original, { accepted: true }).action === "check-closure-rules",
  "acceptance does not close automatically");

const obstacle = { ...blocked, availableStep: null, sessionStop: {
  scope: "session", thread: original.thread, continuation: "impossible", source: opaque(),
} };
const notice = followUp(assigned, obstacle);
check(notice.recipient === manager && notice.goalAction === "hold" &&
  notice.notice.availableWork.length === 0, "report first, no early release");
const superior = topManager;
check(followUp({ ...assigned, owner: manager, manager: superior }, obstacle)
  .recipient === superior, "manager reports one level up");
const delivered = { ...obstacle, delivery: "confirmed", recipient: manager,
  receipt: opaque(), observedGoal: original.goal, contextPreserved: true,
  goalStatus: "active", release: "unattempted", canStopBlocked: true };
const ready = followUp(assigned, delivered);
check(ready.goalAction === "stop-blocked-and-verify" && ready.keepOpen &&
  ready.goal === original.goal, "confirmed delivery permits native blocked stop");
const finished = { ...delivered, release: "confirmed", goalStatus: "blocked" };
const verified = followUp(assigned, finished);
check(verified.goalAction === "verified-blocked" && verified.nextOwner === manager &&
  verified.keepOpen, "verified release still needs a decision");

function independent(input, reason, assignment = assigned) {
  const out = followUp(assignment, input);
  check(out.action === "independent-check" && out.keepOpen && out.limit === reason &&
    out.goalAction === "hold" && out.nextOwner === "manager-or-duty" &&
    out.task === original.task && out.thread === original.thread &&
    out.goal === original.goal && out.owner === original.owner, reason);
}
for (const manager of [undefined, original.owner, [opaque(), opaque()]])
  independent(obstacle, "verify-direct-manager", { ...assigned, manager });
for (const key of ["step", "reason", "done", "remaining", "source", "options"])
  independent({ ...obstacle, [key]: " " }, "incomplete-handoff");
independent({ ...obstacle, responsive: false }, "verify-delivery-without-resending");
for (const patch of [{ delivery: undefined }, { delivery: "unknown" },
  { receipt: "" }, { recipient: superior }])
  independent({ ...delivered, ...patch }, "verify-delivery-without-resending");
for (const patch of [{ release: "unknown" }, { release: undefined },
  { canStopBlocked: false }, { responsive: false }, { release: "confirmed" },
  { release: "confirmed", goalStatus: "complete" }])
  independent({ ...delivered, ...patch }, "verify-release-without-retrying");
independent({ ...delivered, release: "unavailable" }, "record-unavailable");
independent({ ...finished, observedGoal: opaque() }, "verify-original-context");
independent({ ...finished, contextPreserved: false }, "verify-original-context");
const partial = followUp(assigned, { ...obstacle, partial: true, accepted: true,
  independentStep: "read other evidence" });
check(partial.keepOpen && partial.goalAction === "continue" && partial.action === "escalate-in-line" &&
  partial.independentStep === "read other evidence", "parallel work remains available");
check(followUp({ ...assigned, goal: null }, delivered).goalAction === "no-goal",
  "no substitute when there is no goal");
check(followUp({ ...assigned, goal: undefined }, delivered).goalAction === "hold",
  "unknown goal cannot be stopped");

const active = { ...delivered, sessionStop: undefined, accepted: true,
  facts: "checked history", unknown: "delivery time", unverifiedCriterion: "receipt" };
for (const patch of [
  { missedSignals: 3 }, { missedSignals: 100 }, { operationFailed: true },
  { timerUnobserved: true }, { waiting: true }, { negativeResult: true },
  { sessionStop: { ...obstacle.sessionStop, scope: "operation" } },
  { sessionStop: { ...obstacle.sessionStop, thread: opaque() } },
  { sessionStop: { ...obstacle.sessionStop, source: "" } },
  { sessionStop: obstacle.sessionStop, independentStep: "check other output" },
]) {
  const out = followUp(assigned, { ...active, ...patch });
  check(out.keepOpen && out.goalAction === "continue" && out.criterionOwner === original.owner &&
    out.criterion === "receipt" && out.facts === active.facts && out.unknown === active.unknown &&
    out.managerActions.includes("refer-to-specialist"), "only the unsupported criterion is open");
}
for (const patch of [{ missedSignals: 3 }, { waiting: true }, { timerUnobserved: true },
  { negativeResult: true }, { operationFailed: true, availableStep: "use second route" }]) {
  const out = followUp(assigned, { ...delivered, sessionStop: undefined, blocked: false,
    accepted: true, ...patch });
  check(out.keepOpen && out.goalAction === "continue", "never close or stop for a local gap");
}
const missed = followUp(assigned, { ...active, missedSignals: 3, delivery: "unknown" });
check(missed.action === "independent-check" && missed.goalAction === "continue",
  "three missed signals require a check, not a goal change");
const manual = { status: "untried", authorized: true, viaEntryPoint: true };
const exhausted = { primary: "exhausted", alternatives: "exhausted", manual };
function failure(patch) {
  return followUp(assigned, { ...active, technical: { ...exhausted, ...patch } });
}
check(failure({ primary: "untried" }).technical.next === "normal-route", "normal route first");
check(failure({ alternatives: "available" }).technical.next === "normal-alternatives",
  "standard alternatives before manual");
check(failure({}).technical.next === "one-manual-end-to-end-check", "authorized fallback");
for (const patch of [{ authorized: false }, { viaEntryPoint: false },
  { status: "unknown" }, { status: "failed" }])
  check(failure({ manual: { ...manual, ...patch } }).technical.next !==
    "one-manual-end-to-end-check", "no unsafe or repeated manual attempt");
const success = { ...manual, status: "success", source: opaque() };
const result = failure({ manual: success });
check(result.keepOpen && result.goalAction === "continue" &&
  result.technical.userProof === success.source && result.technical.repairWithOwner &&
  !result.technical.mechanismProof, "user success while automation is broken");
const recovery = { route: "normal", status: "success", source: success.source };
check(!failure({ manual: success, recovery }).technical.mechanismProof, "no reused proof");
const separate = { ...recovery, source: opaque() };
check(failure({ manual: success, recovery: separate }).technical.mechanismProof === separate.source,
  "independent normal-route evidence");

check(!failure({ manual: { ...success, authorized: false } }).technical.userProof,
  "unverified manual route does not establish an authorized result");
const alternate = followUp(assigned, { ...delivered,
  technical: { ...exhausted, alternatives: "available" } });
check(alternate.goalAction === "continue" && alternate.technical.next === "normal-alternatives",
  "available alternative contradicts session stop");
check(followUp(assigned, { ...delivered, sessionStop: {
  ...obstacle.sessionStop, source: delivered.receipt } }).goalAction === "continue",
  "notification receipt is not evidence that the whole session cannot continue");
const proofs = followUp(assigned, { accepted: true,
  technical: { ...exhausted, manual: success, recovery: separate } });
check(proofs.action === "check-closure-rules" && proofs.technical.userProof === success.source &&
  proofs.technical.mechanismProof === separate.source, "retain both sources at review");

const upper = { ...assigned, owner: topManager, manager: externalEntry };
check(followUp(upper, obstacle).recipient === externalEntry, "only top reports outside");
independent(obstacle, "verify-escalation-line", { ...assigned, manager: externalEntry });
independent(obstacle, "verify-escalation-line", { ...assigned, topManager: undefined });
check(followUp({ ...upper, manager }, obstacle).limit === "verify-escalation-line",
  "top cannot report below itself");
independent(delivered, "verify-escalation-line", { ...assigned, manager: externalEntry });
const responseDue = opaque();
const resolutionDue = opaque();
const timed = followUp({ ...assigned, responseDue, resolutionDue }, active);
check(timed.responseDue === responseDue && timed.resolutionDue === resolutionDue &&
  timed.keepOpen && timed.goalAction === "continue", "separate response and repair deadlines");
check(followUp({ ...assigned, responseDue }, active).resolutionDue === null,
  "response deadline does not set repair deadline");
check(followUp({ ...assigned, resolutionDue }, active).responseDue === null,
  "repair deadline does not set response deadline");

const userSource = opaque();
const withProof = followUp(assigned, { ...delivered,
  technical: { ...exhausted, alternatives: "available", userSource } });
check(withProof.keepOpen && withProof.goalAction === "continue" &&
  withProof.technical.next === "normal-alternatives" &&
  withProof.technical.userProof === userSource && withProof.technical.repairWithOwner,
  "user proof must not mask a normal alternative or allow goal release");
const normalWithProof = followUp(assigned, { ...delivered,
  technical: { primary: "untried", userSource } });
check(normalWithProof.goalAction === "continue" && normalWithProof.keepOpen &&
  normalWithProof.technical.userProof === userSource &&
  normalWithProof.nextStep === "normal-route", "user proof preserves the primary route");
const handoff = followUp(assigned, { ...obstacle, independentStep: "compare evidence",
  availableStep: "check input", technical: { ...exhausted, alternatives: "available", userSource } });
check(handoff.goalAction === "continue" && handoff.notice.availableWork.join("|") ===
  "check input|compare evidence|normal-alternatives", "notice lists remaining available work");
check(handoff.responseDue === null && handoff.technical.userProof === userSource,
  "technical notice retains proof without inventing a deadline");

// Check the published instructions, not a second implementation of the workflow.
const skill = readFileSync(new URL("../modules/craft-task/skill/SKILL.md", import.meta.url), "utf8");
const sections = skill.split(/^## Сверка делегированной работы на каждом синке\s*$/m);
check(sections.length === 2, "one delegation section");
const rules = sections[1].split(/^## /m)[0].replace(/\s+/g, " ");
function ordered(...steps) {
  let offset = 0;
  for (const step of steps) {
    const pos = rules.indexOf(step, offset);
    if (pos < 0) return false;
    offset = pos + step.length;
  }
  return true;
}
check(ordered("До начала зависимой работы", "очередь ответственной команды",
  "ожидаемый результат", "оба совпали", "в исходной карточке без дубля",
  "Подтверди начало работы в проверенной карточке"), "valid link reuses one task");
check(ordered("ссылки нет", "очередь или результат не совпали", "ссылку у постановщика",
  "только независимое", "проверяет дубли", "после полной проверки подходящей карточки нет",
  "создаёт одну", "снова сверь очередь и результат", "Подтверди начало работы"),
  "missing or wrong link must be resolved before dependent work");
check(ordered("Самостоятельную находку", "в своей очереди", "через её владельца",
  "доказательства и независимое решение", "в той же карточке", "сохраняет незавершённое",
  "следующее действие по очереди"), "one history and a next step");
check(ordered("мотивацию роли", "задачи и сроки остаются в очереди",
  "действующей карточки роли", "единый источник", "фактический эффект",
  "независимое решение", "прежний учёт", "не начисляй", "Контрольные примеры не оплачиваются",
  "Повторно результат не учитывай", "без подсказки"), "role discovery and credit safeguards");

// Static contracts only. Actual routing needs independent role trials after import.
const system = readFileSync(new URL("../modules/agent-system/skill/SKILL.md", import.meta.url), "utf8");
const coordination = readFileSync(new URL("../modules/agent-system/skill/references/coordination.md", import.meta.url), "utf8");
const roles = readFileSync(new URL("../modules/agent-system/skill/references/roles-escalation.md", import.meta.url), "utf8");
const lifecycle = readFileSync(new URL("../modules/agent-system/skill/references/lifecycle-autonomy.md", import.meta.url), "utf8");
const acceptance = readFileSync(new URL("../modules/agent-system/skill/references/acceptance-points.md", import.meta.url), "utf8");
check(system.startsWith("---\nname: agent-system\n") && system.includes("Открой только его"), "single selective entry");
check(system.includes("Обычная работа с карточкой или заметкой Craft"), "ordinary Craft excluded");
const planning = readFileSync(new URL("../modules/agent-system/skill/references/planning.md", import.meta.url), "utf8");
const refs = [...system.matchAll(/\]\(references\/([a-z-]+)\.md\)/g)].map(m => m[1]);
const company = readFileSync(new URL("../modules/agent-system/skill/references/company.md", import.meta.url), "utf8");
check(refs.length === 6 && new Set(refs).size === 6, "one company and five technical routes");
check(refs[0] === "company" && system.indexOf("references/company.md") < system.indexOf("# Техническая поддержка"),
  "company work is separate from technical support");
check(company.includes("описания, требований и решений раздела") &&
  company.includes("Заметки") && company.includes("не задают правил"), "project sections govern decisions");
check(company.includes("рабочую ссылку") && company.includes("усилиям человека") &&
  !/RRULE|company-handover|submitUserMessage|thread_id/.test(company), "colleagues see business language");
check(company.includes("в сообщении или в поле карточки") &&
  company.includes("из действующего проекта") && company.includes("из корзины") &&
  company.includes("не ссылайся"), "new citations need a live source even when an old link opens");
check(coordination.includes("из действующего проекта") &&
  acceptance.includes("из действующего проекта"), "authors and reviewers check the same live source");
check(lifecycle.includes("python3 -IB modules/agent-system/lib/capacity.py") &&
  !lifecycle.includes("company-handover capacity"), "capacity stays in Cloud");
for (const [name, body] of Object.entries({ company, planning, coordination, "roles-escalation": roles,
  "lifecycle-autonomy": lifecycle, "acceptance-points": acceptance })) {
  check(refs.includes(name) && body.startsWith("# "), "linked reference: " + name);
}
check(roles.includes("непосредственного руководителя") && lifecycle.includes("ручная передача") &&
  acceptance.includes("прежний учёт"), "role, autonomy and credit sources");
const description = system.match(/^description: (.+)$/m)?.[1] ?? "";
for (const trigger of ["назначения", "приёма поручения", "смене приоритета",
  "молчании", "блоке", "эскалации"]) {
  check(description.includes(trigger), "coordination trigger: " + trigger);
}
function contract(label, ...parts) {
  check(parts.every(part => coordination.includes(part)), label);
}
contract("top-down assignment", "очереди ответственной команды", "ожидаемый результат, приоритет и срок",
  "Только руководителю направления", "Инженеров напрямую не назначает",
  "Руководитель направления выбирает исполнителя", "сверяет результат");
check(!skill.includes("Верхний руководитель назначает исполнителя") &&
  skill.includes("Исполнителя выбирает руководитель направления"), "consistent authority");
contract("work is visible in the original card", "в исходной карточке", "первое действие по делу",
  "Дополнительного сообщения о приёме не требуется");
contract("direct reply only for assigned work", "По уже назначенной зависимости",
  "непосредственно запросившему", "Обязательных посредников и повторного согласования у руководителей нет",
  "Новое назначение по этому пути не выдавай");
contract("delivery status is distinct from starting a turn",
  "status", "--outcome", "--discussion", "из журнала доставки", "не открывает чат",
  "При отказе в проверке статуса", "сверь дело");
contract("yield only on verified mutual work", "Если встречной просьбы нет, продолжай попытки",
  "оба ждёте друг друга", "выполни встречную просьбу", "оба поручения", "повторном `busy yield`");
check(company.includes("Перед паузой") && company.includes("по приоритету") &&
  company.includes("Получив несколько копий, выполни работу один раз"),
  "the recipient can progress other work without replaying actions");
contract("preserve interrupted work", "До переключения", "остаток, владельца и шаг возобновления",
  "Оставь её открытой", "вернись к очереди");
contract("actual interruption", "При угрозе сроку", "руководитель направления",
  "до подтверждённой передачи", "При позднем ответе");
check(roles.includes("работа остановилась") && roles.includes("сотрудник уходит") &&
  roles.includes("срок под угрозой") && roles.includes("берёт дело на себя"),
  "the manager acts on a real need and can take responsibility directly");
check(!/найти заместителя|условия подмены|организует подмену|подмену на том же уровне|согласуй подмену/i
  .test([system, company, planning, roles, coordination].join("\n")), "no standing deputy requirement");
contract("partial work", "Продолжай независимую работу", "не доказывает блокировку",
  "используй vm-changes", "В рабочей карточке", "что мешает работе");
contract("independent decision", "устойчивую прямую ссылку", "конкретной версии",
  "Независимый проверяющий открывает ссылку", "недоказанную часть открытой");

const silenceRoutes = system.split("\n").filter(line =>
  line.startsWith("- ") && /молчани|квитанци|не отвечает|нет ответа/i.test(line));
check(silenceRoutes.length === 1 && silenceRoutes[0].includes("молчание") &&
  silenceRoutes[0].endsWith("(references/coordination.md)."), "one route for silence");
check(!/\.md\b|открой.*справк/i.test(coordination), "silence needs no second reference");
for (const doc of [company, system, planning, coordination, roles, lifecycle, acceptance]) {
  check(!/квитанц|подтверди приём|повторяй только уведомление|10\s+минут|submitUserMessage/i.test(doc),
    "no second retry policy or acknowledgement duty");
}
check(company.includes("Дот") && company.includes("только передаёт") &&
  company.includes("автор") && company.includes("решение"), "the messenger cannot choose the answer");
check(coordination.includes("сверь карточку") && !roles.includes("coordination.md"),
  "resolve late replies at the source");

// Finite synthetic trace only. No transport, clocks or live sessions.
const vmGuide = readFileSync(new URL("../modules/vm-changes/skill/SKILL.md", import.meta.url), "utf8");
const rpc = vmGuide.split("### Временный сбой RPC −32000")[1].split("## До изменения")[0];
check(!/квитанц|подтверди приём|запроси подтверждение/i.test(vmGuide),
  "transport instructions do not reintroduce acknowledgements");
check(rpc.includes("для чтения и thread/start") && rpc.includes("до успешной отправки") &&
  rpc.includes("сверь адресата, версию и состояние дела") &&
  rpc.includes("Повтор сообщения не разрешает повторное выполнение действий"),
  "retry work messages independently of provisioning and the underlying action");
for (const doc of [rpc, coordination, company, skill]) {
  check(!/не повторяй отправку/i.test(doc), "no blanket veto on retrying a work message");
}
for (const term of ["Лимита попыток нет", "тем же ключом идемпотентности", "Retry-After",
  "без поиска результата", "только чат из успешного ответа", "не ставь на расписание"])
  check(rpc.includes(term), term);
check(system.includes("создания и замены Cloud-сессий") &&
  system.includes("Создание и замена Cloud-сессий") && lifecycle.includes("vm-changes") &&
  !lifecycle.includes("32000"), "one lifecycle route, transport stays in vm-changes");
function trace(events, existing = false) {
  const request = Object.freeze({ method: "thread/start", config: selection.id, key: opaque() });
  const calls = [], pauses = [], assigned = [];
  if (!existing) for (const event of events) {
    if (event.cancelled || event.obsolete) break;
    calls.push(request);
    if (event.denied) break;
    if (event.code === -32000) {
      pauses.push(Math.max(event.retryAfter ?? 0, pauses.length));
      continue;
    }
    if (event.result && admission(event.result) === "eligible")
      assigned.push(event.result.threadId);
    break;
  }
  return { calls, pauses, assigned };
}
const failures = Array.from({ length: 11 }, (_, i) =>
  ({ code: -32000, retryAfter: i + 2, lateThread: opaque() }));
const deliveredOnce = trace([...failures, { result: input }, { result: input }]);
check(deliveredOnce.calls.length === 12 && deliveredOnce.calls.every(x => x === deliveredOnce.calls[0]),
  "eleven failures then success, unchanged parameters and key, no thirteenth call");
check(deliveredOnce.pauses.length === 11 && deliveredOnce.pauses.every((p,i) => p >= failures[i].retryAfter),
  "honor retry-after");
check(deliveredOnce.assigned.length === 1 && deliveredOnce.assigned[0] === threadId,
  "one eligible role, no late assignment");
check(trace([{ result: input }], true).calls.length === 0, "reuse existing chat");
for (const event of [{ denied: true, code: -32000 }, { cancelled: true }, { obsolete: true },
  { result: { ...input, observation: undefined } }]) {
  const stopped = trace([event, { result: input }]);
  check(stopped.calls.length <= 1 && !stopped.assigned.length, "stop without assignment");
}

check(description.includes("планирования системных работ") &&
  system.includes("[Планирование](references/planning.md)"), "planning trigger and route");
for (const target of ["coordination", "roles-escalation", "acceptance-points"])
  check(planning.includes("](" + target + ".md)"), "planning delegates to " + target);
function planContract(label, ...terms) {
  check(terms.every(term => planning.includes(term)), label);
}
planContract("simple correction keeps original history", "Начни с пользы", "доказательство",
  "приоритет, исполнителя, артефакт и его версию", "способ проверки", "Если зависимостей нет",
  "в одной карточке без подзадач", "при следующем рабочем шаге", "сохрани историю");
planContract("critical path first without serializing ready work", "своего исполнителя, артефакт и проверку",
  "критический путь", "Первой распредели", "независимые ветки запускай одновременно",
  "продолжай независимую работу", "срок под угрозой", "руководителю", "До передачи");
planContract("shared field has one writer", "до записи", "одного автора", "передаёт предложение",
  "доказанном разделении областей", "одну итоговую версию", "каждое изменение сохранилось");
planContract("bound expansion", "ограниченный пилот", "условие остановки", "позволит расширить");
