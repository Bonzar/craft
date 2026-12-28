// Run with node modules/agent-system/tests/notice.test.mjs.
// Instruction contracts and a synthetic trace model. No client, clock or dispatch.
import { readFileSync } from "node:fs";
const guide = readFileSync(new URL("../skill/references/coordination.md", import.meta.url), "utf8");
const roles = readFileSync(new URL("../skill/references/roles-escalation.md", import.meta.url), "utf8");
function check(value, label) {
  if (!value) throw new Error(label);
}
for (const term of ["той же страницы", "только перечитай фактическое состояние",
  "5 секунд", "удваивай", "Retry-After", "карточка + адресат + версия поручения",
  "Смена приоритета меняет версию", "Перед каждой отправкой", "до результата",
  "Повтор уведомления, не новое поручение", "без нового назначения, записи или исполнения",
  "Автодоставку не включай", "операцию, время UTC, стадию и очищенную ошибку",
  "через 10 минут", "не сбрасывают срок", "Продолжай независимую работу"])
  check(guide.includes(term), term);
check(!/единственного повтора|один раз уведомь/.test(guide + roles), "no old cap");
check(roles.includes("ключ поручения") && roles.includes("Координацию"), "escalation route");

const original = { card: "A", recipient: "B", version: 1, priority: 2 };
const key = x => JSON.stringify([x.card, x.recipient, x.version]);
function decide(x) {
  if (["denied", "permanent"].includes(x.error)) return "stop";
  if (x.op === "read") return x.error === "temporary" ? "same-page" : "done";
  if (x.op !== "notice") return "inspect-only";
  if (x.receipt || x.revoked || x.transferred || key(x) !== key(original) ||
      x.priority !== original.priority) return "stop";
  if (!x.verified) return "check";
  return "marked-notice";
}
const notice = { ...original, op: "notice", verified: true };
const pause = (attempt, retryAfter = 0) => Math.max(5 * 2 ** attempt, retryAfter);
const page = { op: "read", cursor: "p2", error: "temporary" };
const reads = [0, 1, 2].map(i => [decide(page), page.cursor, pause(i, i === 1 ? 17 : 0)]);
check(reads.every(([a, cursor]) => a === "same-page" && cursor === "p2") &&
  reads.map(x => x[2]).join() === "5,17,20" && decide({op:"read"}) === "done", "read retry");
for (const op of ["activate", "launch", "write", "assign"])
  check(decide({ op, error: "unknown" }) === "inspect-only", op);
for (const patch of [{ receipt: true }, { revoked: true }, { transferred: true },
  { recipient: "C" }, { version: 2, priority: 1 }, { priority: 1 },
  { error: "permanent" }, { error: "denied" }])
  check(decide({ ...notice, ...patch }) === "stop", JSON.stringify(patch));
check(decide({ ...notice, verified: false }) === "check", "unreadable receipt");
check(key(original) !== key({ ...original, version: 2 }), "version changes key");
const receipts = new Map();
let executions = 0;
function receive(x) {
  if (receipts.has(key(x))) return receipts.get(key(x));
  const receipt = { accepted: key(x) };
  receipts.set(key(x), receipt);
  executions++;
  return receipt;
}
const attempts = ["temporary", "temporary", "temporary", "unknown"];
check(attempts.every(error => decide({ ...notice, error }) === "marked-notice"),
  "retry transient failures until delivery");
check(decide({ ...notice, error: "temporary", receipt: true }) === "stop",
  "recheck after pause before attempting delivery");
const lost = receive({ ...notice, uuid: "input1" });
const replay = receive({ ...notice, uuid: "input2" });
check(lost === replay && executions === 1 && receipts.size === 1, "lost receipt, single execution");
check(decide({ ...notice, receipt: replay }) === "stop", "receipt ends retries");
const first = 100;
const escalates = now => now - first >= 600;
check(!escalates(first + 599) && escalates(first + 600) && pause(7) > 600,
  "deadline independent of retry delay");
