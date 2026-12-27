---
name: craft-sync
description: "Проверь запуск Craft Sync (Craftsync, craft-sync) или покажи справку и доступные флаги утилиты из Bonzar/craft без подключения к Craft."
---

# Craft Sync

Для проверки запуска или запроса «Craftsync» без указания операции выведи
справку. Работай из корня доверенной рабочей копии `Bonzar/craft`.
Проверь через `env -i PATH="$PATH" GOTOOLCHAIN=local go version`, что доступен Go версии из
`modules/craft-sync/src/go.mod` или новее. При необходимости выбери уже
установленный Go через `PATH` только для этого запуска. Если исходники
или компилятор недоступны, сообщи, чего не хватает, и остановись.

Собери команду во временном каталоге и запусти её с пустым окружением,
чтобы в справку не попали настройки подключения.

```sh
(
  set -eu
  cd modules/craft-sync/src
  tmp=$(mktemp -d)
  trap 'rm -rf -- "$tmp"' EXIT
  env -i PATH="$PATH" TMPDIR="$tmp" GOCACHE="$tmp/cache" GOPATH="$tmp/go" \
    GOTOOLCHAIN=local GOPROXY=off GOWORK=off CGO_ENABLED=0 \
    go build -buildvcs=false -mod=readonly -ldflags="-s -w" -o "$tmp/craft-sync" .
  env -i "$tmp/craft-sync" --help
)
```

Сообщи код выхода и назови два флага из фактической справки в stderr.
При ошибке укажи сбойный шаг. Эта проверка не требует чтения базы,
обновления индекса или снимка. Не запускай утилиту без аргументов.
