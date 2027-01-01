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

// Exercise package boundaries without embedding deployment-specific text.
// All behaviour tests above use the installed APIs. No test contacts a service.
const root = new URL("../modules/", import.meta.url);
const read = path => readFileSync(new URL(path, root), "utf8");
const moduleFile = path => read("agent-system/" + path);
const entry = moduleFile("skill/SKILL.md");
const names = [...entry.matchAll(/\]\(references\/([a-z-]+)\.md\)/g)].map(m => m[1]);
check(entry.startsWith("---\nname: agent-system\n") && /^description: .+/m.test(entry), "package metadata");
check(names.length === 6 && new Set(names).size === names.length, "one link per reference");
check(names[0] === "company", "stable first entry");
const docs = Object.fromEntries(names.map(n => [n, moduleFile("skill/references/"+n+".md")]));
for (const [n, text] of Object.entries(docs)) {
  check(text.startsWith("# ") && text.includes("\n\n"), "empty guide: " + n);
  for (const link of text.matchAll(/\]\(([a-z-]+)\.md\)/g)) {
    check(names.includes(link[1]) && link[1] !== n, "unresolved local reference: " + n);
  }
}
for (const name of ["coordination", "roles-escalation", "acceptance-points"]) {
  check(docs.planning.includes("](" + name + ".md)"), "linked reference: " + name);
}
for (const name of ["vm-changes", "craft-task"]) {
  const doc=read(name + "/skill/SKILL.md");
  check(doc.startsWith("---\n") && doc.includes("name: " + name) && entry.includes(name),
    "referenced module: " + name);
}
const usage = moduleFile("README.md");
for (const name of ["company", "coordination", "lifecycle-autonomy"]) {
  const doc = docs[name];
  check(doc.includes("modules/agent-system/README.md"), "module usage: " + name);
  check(!/https?:|craftdocs:|block:\/\/|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}/i.test(doc),
    "no live identifiers in public references");
}
for (const [name, script] of [["coordination", "message"], ["lifecycle-autonomy", "capacity"]]) {
  const file = "agent-system/lib/" + script + ".py";
  const command = "python3 -IB modules/" + file;
  check(docs[name].includes(command) && usage.includes(command) &&
    read(file).includes('__name__ == "__main__"'), "same runnable entry: " + script);
}
const sender = moduleFile("lib/message.py");
for (const flag of ["thread","text","space","card","source","accepted","busy","disconnected","unknown","denied"]) {
  check(docs.coordination.includes("`" + flag + "`") && sender.includes('"'+flag+'"'), "documented field or signal: " + flag);
}
for (const body of [entry, ...Object.values(docs), usage, sender, moduleFile("lib/review.js"), moduleFile("lib/review-tools.js")]) {
  check(!/company-handover|lib\/channel\/|--outcome|--discussion|--assign\b|--snapshot|--pending-for|--repeat\b|sqlite/i.test(body),
    "no retired interface or delivery database");
}

// Finite synthetic trace only. No transport, clocks or live sessions.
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
