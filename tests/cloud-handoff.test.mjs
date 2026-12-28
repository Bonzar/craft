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
const blocked = { ...report, partial: false, blocked: true };
check(followUp(original, blocked).action === "return", "available step");
check(followUp(original, { ...blocked, availableStep: null }).action === "escalate-in-line",
  "no available step");
for (const availableStep of ["   ", "\t\n", "", undefined, true, 1, {}]) {
  const result = followUp(original, { ...blocked, availableStep });
  check(result.action === "escalate-in-line" && result.keepOpen, "no substantive step");
}
check(followUp(original, { ...blocked, availableStep: "  compare outputs  " }).action
  === "return", "nonempty step with surrounding spaces");
for (const key of ["reason", "availableStep", "criteria"]) {
  let rejected = false;
  try { followUp(original, { ...report, [key]: "" }); } catch { rejected = true; }
  check(rejected, "incomplete return");
}

check(followUp(original, { ...report, accepted: true }).keepOpen, "partial wins");
check(followUp(original, { accepted: true }).action === "check-closure-rules",
  "acceptance does not close automatically");
