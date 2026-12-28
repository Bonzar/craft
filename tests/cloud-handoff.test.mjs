// Run with node tests/cloud-handoff.test.mjs. No sessions or network.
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
const report = { partial: true, goalClosed: true, reason: "missing evidence",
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
const assigned = { ...original, manager };
const blocked = { ...report, partial: false, blocked: true, responsive: true,
  delivery: "unsent", step: "read", done: "opened", remaining: "compare",
  source: "history", options: "request access" };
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

const obstacle = { ...blocked, availableStep: null };
const notice = followUp(assigned, obstacle);
check(notice.recipient === manager && notice.goalAction === "hold" &&
  Object.keys(notice.notice).length === 6, "report first, no early release");
const superior = opaque();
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
for (const key of Object.keys(notice.notice))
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
check(partial.keepOpen && partial.action === "escalate-in-line" &&
  partial.independentStep === "read other evidence", "parallel work remains available");
check(followUp({ ...assigned, goal: null }, delivered).goalAction === "no-goal",
  "no substitute when there is no goal");
check(followUp({ ...assigned, goal: undefined }, delivered).goalAction === "hold",
  "unknown goal cannot be stopped");
