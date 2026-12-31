// Operational instructions must agree with the tested communication client.
// The executable handoffs, races and time limits are exercised by test_delivery.py.
import { readFileSync } from "node:fs";
import assert from "node:assert/strict";

const ref = name => readFileSync(new URL("../skill/references/" + name + ".md", import.meta.url), "utf8");
const guide = ref("coordination");
const roles = ref("roles-escalation");

for (const rule of ["той же страницы", "только перечитай фактическое состояние",
  "5 секунд", "удваивай", "Retry-After", "явном отказе", "не обходи отказ",
  "проверь адресата", "неизвестном исходе", "повторяй то же сообщение до успеха",
  "служба продолжает доставку", "Следующий шаг", "Продолжай независимую работу"]) {
  assert.ok(guide.includes(rule), rule);
}
assert.match(roles, /Координацию/);
assert.match(roles, /риск для срока/);
for (const text of [guide, roles, ref("company")]) {
  assert.doesNotMatch(text, /Повтор уведомления|квитанц|подтверди приём|проверь получение|до получения ответа|не повторяй отправку/i);
}
assert.match(ref("company"), /Получив несколько копий, выполни работу один раз/);
assert.doesNotMatch(ref("company"), /busy|recorded|submitUserMessage|RRULE|--elapsed|thread_id/);
