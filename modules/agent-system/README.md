# Локальные утилиты agent-system

Все команды запускаются из корня проверенной копии репозитория в терминале вызывающего агента. Модуль не устанавливает службу, не создаёт базу данных и не хранит адресную книгу. Данные из документов не исполняются как команды.

## Одно сообщение

```sh
python3 -IB modules/agent-system/lib/message.py "$CONFIG" "$HOST_ALIAS" "$CLI"
```

Из доверенной среды передайте абсолютные пути к конфигурации (`CONFIG`) и `codex` (`CLI`), а также имя подключения (`HOST_ALIAS`). Они не входят в JSON.

На входе одна строка JSON. Обязательны `thread` (UUID существующего чата) и `text` (одна строка обычного текста до 500 символов). Для ссылок передайте вместе три UUID в `space`, `card`, `source`. При совпадении двух последних формируется одна ссылка. Ввод не дублируется на экране. До запуска сверьте адресата и полномочия.

Команда вызывает Codex CLI один раз. Вывод `accepted` требует событий `thread.started` с ожидаемым идентификатором и `turn.started`. Это означает начало хода. Финальный ответ программа не выводит. Дождитесь выхода процесса, даже если состояние уже напечатано.

При `busy`, `disconnected` или `unknown` возможен повтор после сверки адреса и актуальности запроса. Число после сигнала задаёт минимальную паузу в секундах. Например, `busy 35` означает ожидание не менее 35 секунд. После обрыва адресат может получить две копии. При любом другом отказе программа прекращает отправку.

## Проверка версии

Фабрики `lib/review.js` и `lib/review-tools.js` принимают зависимости вызывающей сессии. По умолчанию выполняется только чтение.

```js
const profile = [configPath, hostAlias, cliPath]
const io = reviewTools(tools, {repo, space, profile})
const review = makeReview(io, {board, staff, active, self})
const request = {task, reviewer, question}
const preview = await review(request)
```

`repo` задаёт путь к проверенной рабочей копии. `space`, `board`, `staff`, `active` и `self` обозначают пространство, две коллекции, представление и запись отправителя. Вызов `review(request, "submit")` перед отправкой повторно читает источник. При изменении версии или получателя возвращается `changed`. Для временных сбоев интервал повтора растёт с 5 до 60 секунд. После `submitted` процесс с указанным `session` нужно дочитать до завершения.

Значение поля Craft типа `blockLink` передаётся как `{"title":"Пример","blockId":"<UUID>"}`. В ответе проверьте `title` и `reference.blockId`, у поля `relation` — `relations[].blockId`.

## Чтение активной очереди

`lib/work-queue.js` читает текущее представление. Дополнительно запрашивает только карточки, где нужна проверка ссылок. Не назначает работу, не посылает сообщения и не меняет текущий ход.

```js
const pending = workQueue(io, {board, active, self, office, rule})
const items = await pending()
io.onBusy = task => pending.report(task, notify)
```

`office` и `rule` — UUID подразделения и правила адресации вопроса. `self` — собственная запись. Порядок совпадает с представлением. Перед действием перечитайте найденную задачу. `check` означает, что по полям и ссылкам нельзя однозначно определить следующий шаг.

`notify` получает локальное событие с идентификаторами или `queue-unavailable` при ошибке чтения. Вызов `onBusy` показывает остальные дела до паузы в `review`. Для обычной отправки `pending()` можно вызвать непосредственно после `busy`. Вывод не подтверждает доставку.

## Оценка доступной ёмкости

`python3 -IB modules/agent-system/lib/capacity.py` возвращает оценку по окнам лимитов текущей сессии. `hold` и `unknown` не дают положительной оценки. Расчёт не резервирует ёмкость.

## Какой ответ относится к исправленной версии

`python3 -IB modules/agent-system/lib/replies.py` принимает один снимок через стандартный ввод. Вместо реальных данных используйте условные целые номера. Порядок номеров не задаёт порядок версий. Поле `replaces` ссылается на предыдущую версию.

```json
{
  "complete": true,
  "requests": [
    {"key": 1, "block": 11, "version": 1, "replaces": null},
    {"key": 2, "block": 12, "version": 2, "replaces": 1}
  ],
  "rows": [
    {"block": 11, "version": 1, "answers": [{"answer": 101, "version": 1}]},
    {"block": 12, "version": 2, "answers": []}
  ],
  "history": null
}
```

Результат примера — `[{"key": 2, "action": "wait"}]`. Для второй версии ещё нет ответа. При `history: null` доступно только сопоставление. Если полнота снимка неизвестна, укажите `complete: false`. Режим `--recover` принимает пару снимков `before` и `current` с общей нумерацией. Ни один режим не отправляет сообщения.

## Тесты

```sh
python3 -B -m unittest discover -s modules/agent-system/tests
node tests/cloud-handoff.test.mjs
node modules/agent-system/tests/notice.test.mjs
node modules/agent-system/tests/review.test.mjs
node modules/agent-system/tests/review-bridge.test.mjs
node modules/agent-system/tests/work-queue.test.mjs
```
