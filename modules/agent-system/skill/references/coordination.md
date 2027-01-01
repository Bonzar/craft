# Интерфейс message.py

Команда для одного вызова в собственном терминале

```sh
python3 -IB modules/agent-system/lib/message.py "$CONFIG" "$HOST_ALIAS" "$CLI"
```

Ввод — одна строка JSON в терминале. Параметры `thread` и `text` обязательны. Группа `space`, `card`, `source` необязательна и передаётся целиком.

Код 0 и `accepted` обозначают старт хода. Код 1 сопровождается диагностикой, например `busy`, `disconnected`, `unknown`, `denied`. Справка по остальным значениям и интерфейсу JavaScript находится в `modules/agent-system/README.md`.
