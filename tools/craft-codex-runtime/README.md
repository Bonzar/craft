# Codex App Server и VLESS

**Compose — кандидат.** Штатный sandbox Codex пока не проходит в проверенном rootless runtime. Для выделенной Ubuntu 24.04 amd64 также есть запасной systemd-путь, проверенный с реальной моделью и контролем отключения прокси.

## Compose

На отдельно подготовленном хосте нужны Docker Engine 29.x rootless, Compose ≥ 2.40, доверенный CA для APT и свободная подсеть 172.31.249.0/28. Нужны два разных каталога 0700, `CODEX_STATE_DIR` для постоянного owner-only профиля и `CODEX_SOCKET_DIR` для локального Unix-сокета. `XRAY_CONFIG` — локальный файл 0600 по `xray.example.json`, с выбранным владельцем VLESS-профилем. Файл монтируется только для чтения и не передаётся в build context. UID/GID 10000 внутри rootless namespace должны отображаться на реальные права файлов. Переменные передаются окружением, при необходимости `APT_CA_FILE` указывает на доверенный bundle.

Единый запуск после допуска хоста:

```sh
./compose-start.sh --approved-start
```

Скрипт проверяет хост и конфигурацию, скачивает недостающие официальные бинарники с проверкой SHA‑256, собирает образы и запускает изолированный фактический `command/exec` без сети. При отказе исходящий контур не запускается. При успехе стартуют Xray и App Server, ожидается health, повторяется офлайн smoke. Для первичной авторизации владелец сам выполняет `docker compose run --rm --no-deps codex owner-login` в приватном терминале после запуска Xray в допущенном контуре. Авторизация сохраняется в `CODEX_STATE_DIR`.

Codex прикреплён только к internal backplane, Xray дополнительно к egress. Публичных портов нет. Первый outbound Xray всегда blackhole, правила допускают только точные назначения и порт 443. `checks/mock.sh` проверяет перенос полезной нагрузки через синтетический Xray и отказ при его остановке. `checks/accept.sh --live-approved` предназначен для отдельной приёмки реального HTTPS в этом Compose-проекте. Перед ней нужен явный допуск нейтрального домена. Нужны отдельные DNS и host-gateway canary для конкретного движка. `docker compose down` останавливает проект, owner-only каталог профиля сохраняется.

### Барьер sandbox

На Ubuntu Noble для штатного непривилегированного bwrap нужны `kernel.unprivileged_userns_clone=1`, активный AppArmor и `kernel.apparmor_restrict_unprivileged_userns=1` с узким разрешением для фактического пути подписанного bwrap. Профиль systemd привязан к иному пути, его нельзя считать контейнерным. Docker документирует профиль для самого RootlessKit и отдельно указывает, что контейнерные профили AppArmor в rootless режиме не поддерживаются. Штатный запуск RootlessKit поэтому не доказывает поддержку вложенного bwrap. Контейнерный вариант требует одобренного хоста и поддерживаемого runtime, где точечная политика и реальный `command/exec` проходят при включённых защитах, а сетевые контроли подтверждены. Пакет не изменяет sysctl или политики и не использует privileged, Docker socket, host networking или unconfined seccomp/AppArmor.

## Запасной путь systemd

Предпосылки: отдельная Ubuntu 24.04 amd64, пользователь и группа `craft-operator`, AppArmor, уже авторизованный владельцем `CODEX_PROFILE` (0700), и root-only `NATIVE_INPUTS` (0700). В NATIVE_INPUTS помещаются `codex` и `xray` из `./fetch.sh`, подписанные Ubuntu `InRelease`, соответствующий `main/binary-amd64/Packages.xz` и `bubblewrap.deb`. Последний вход — собственный `candidate.json` с одним локальным HTTP inbound с учётными данными и outbounds blackhole + VLESS с тегом `selected`. Передавать только локальные пути. Установщик перепроверяет пины и подписанную цепочку Ubuntu.

```sh
sudo env EXPECTED_HOST=целевой-хост NATIVE_INPUTS=/root/closed-inputs \
  CODEX_PROFILE=/absolute/owner-profile ./setup.sh install --approved-persist
```

Требуется одобрить постоянное значение `kernel.unprivileged_userns_clone=1` на выделенном хосте. Команда проверяет исходное состояние, ставит временный rollback, запускает службы, проверяет приватный Unix transport, точную модель gpt-6.2-sol и немецкий HTTPS с отрицательным контролем. Закрепляет запуск только после приёмки. Повтор подтверждает управляемую установку без перезапуска. Для чистой синтетики на уже подготовленном хосте с точечным профилем:

```sh
sudo env EXPECTED_HOST=целевой-хост BWRAP_SIGNED_INPUTS=/absolute/signed-inputs \
  ./setup.sh synthetic /path/to/official-codex.tar.gz
```

Тестовый профиль пуст, временный юнит использует отдельные mount/network namespaces, HTTPS fixture и закрытый Unix backend. Настройки хоста не изменяются.

## Источники

Пины архива и бинарника в `image/vendor.lock`. [Codex 0.172.0-alpha.2](https://github.com/openai/codex/releases/tag/rust-v0.172.0-alpha.2) сверяется с digest релиза, [Xray 25.9.11](https://github.com/XTLS/Xray-core/releases/tag/v25.9.11) с SHA‑256 в официальном .dgst. Ubuntu base закреплён OCI digest, пакеты получаются из подписанного [Ubuntu snapshot](https://snapshot.ubuntu.com/) от 2026-12-05. См. также [ограничения Docker Rootless](https://docs.docker.com/engine/security/rootless/troubleshoot/#known-limitations).
