# Docker Compose TEST receiver

С доверенного GitHub checkout, из этого каталога:

```sh
TEST_BOOTSTRAP_BUNDLE=/absolute/path/test.json docker compose --profile live-test up -d --build
```

Compose собирает инфраструктурный образ на основе Python и Docker CLI с закреплённым
digest. OpenSSH, Python и Docker CLI находятся внутри образа. Требуются Docker
Engine, Compose и доступ к источникам зависимостей. Сборки приложений Base и
Visual поступают только из штатных релизов.

По умолчанию TEST-порт опубликован как `127.0.0.1:22222`. Для прямого
маршрута установите `TEST_BIND_ADDRESS` в проверенный IPv4 интерфейса ВМ и
убедитесь, что VPC разрешает только выделенный TCP 22222. OpenSSH ограничивает
неаутентифицированные соединения через `MaxStartups` и
`PerSourceMaxStartups`. Административный 22 здесь не публикуется.

Закрытый файл принадлежит root, имеет права 0600 и хранится вне checkout:

Пример всех полей — [test.example.json](test.example.json).


По умолчанию `registration_mode: candidate` обновляет только кандидатные
`RELEASE_DIRECT_TEST_*` в двух TEST Environments. Явный
`registration_mode: register-test-target` обновляет активные
`RELEASE_SSH_HOST`, `RELEASE_SSH_PORT`, `RELEASE_VM_ID`,
`RELEASE_SSH_HOST_PIN` и `RELEASE_SSH_KEY` тех же двух TEST Environments.
Сервис `register` ждёт локальной готовности broker и SSH.
GitHub применяет отдельные API-операции, поэтому запускать регистрацию
активной цели следует вне релизного прогона. Повтор сверяет значения
переменных и повторно шифрует Secrets, содержимое которых API не возвращает. На старте проверяются соответствие host
pin ключу приёмника и одинаковый TEST VM ID. Broker хранит nonce ledger и
раздельное состояние Base/Visual в `/var/lib/craft-docker-release-test`, путь
можно переопределить отдельным `TEST_STATE_ROOT`.

Docker socket доступен только локальному broker. Он необходим для управления
контейнерами проверенных артефактов. Сетевой контейнер видит только два
ограниченных Unix socket. Base проверяет GitHub OIDC и pin
`3f9fc8dab79a61f105b0f7746bacca4925a852e5`; Visual проверяет штатную подпись.
Сохраняйте pinned commit обычным merge commit. Этот профиль принимает
обычный Visual archive command. Упакованный совместный Visual Runtime требует
отдельной проверки совместимости; неподдерживаемая команда отклоняется.

Для синтетической проверки, без broker, архивов или GitHub API:

```sh
TEST_BOOTSTRAP_BUNDLE=/absolute/path/synthetic.json docker compose --profile synthetic up -d --build
```

Содержимое синтетического файла:

```json
{"mode":"synthetic-test-only","environments":["configured-release-base-test","configured-release-visual-test"]}
```

Сервис `verify` завершится с кодом 0 после проверки обеих TEST identities и
отказа посторонних команд. В этом профиле порт не публикуется.

## Перенос на другую ВМ

Нужны Linux x86-64, Docker/Compose, выделенный публичный адрес и HTTPS-доступ
к GitHub, Docker Hub, Debian и PyPI для первой сборки. Входящее правило TCP
22222 задаёт провайдер для TEST-приёмника. Никаких запросов к cloud metadata,
Cloud Shell или Tailscale. Адрес берётся из JSON. Минимальный сетевой override
при NAT — `TEST_BIND_ADDRESS=<IPv4 интерфейса>`; адрес в JSON остаётся
публичным. `TEST_BIND_PORT` позволяет выделить другой локальный порт при
изолированном smoke. Штатный внешний контракт использует 22222.

| Вход | Источник |
|---|---|
| `github_app` | Владелец GitHub App, установленного только на целевом репозитории, передаёт client ID, installation ID и PEM. Нужен scoped Environments write. |
| `receiver_host_key` и `ssh_host_pin` | Выделенная пара SSH приёмника. Закрытая часть остаётся в одном входном файле. Публичная часть закрепляется в TEST Environment. |
| Два `ssh_key` | Отдельные Ed25519 identities для Base и Visual TEST. Bootstrap передаёт их непосредственно в TEST Environment Secrets. |
| `visual_signing_public_key` | Публичная половина штатного TEST release signing key. Закрытая половина остаётся в TEST Environment. |
| `environment_node_id`, `vm_id`, `ssh_host`, `public_origin` | Node ID защищённого Base TEST Environment, идентификатор выбранной ВМ, внешний адрес и разрешённый browser origin TEST. |
| `owner_password` и `visual_read_token` | Новые отдельные TEST-значения для локального runtime. Не переиспользовать значения PROD. |

В synthetic профиле SSH-ключи создаются автоматически. В live-test текущая
версия принимает фиксированные ключи из входа, чтобы повторный запуск не
менял host pin и identities. Перенос авторизации Codex в эту инфраструктурную
команду не входит.


## От чистой ВМ до первого TEST-релиза

1. Подготовьте Linux x86-64, Docker Engine и Compose v2. Настройте DNS для
   исходящих HTTPS-запросов и, если используется имя приёмника, запись на
   публичный IPv4. Разрешите исходящие DNS и HTTPS к GitHub API, GitHub OIDC,
   Docker Hub, Debian и PyPI. Опубликуйте только входящий TCP 22222 к TEST
   приёмнику. Правило для административного SSH здесь не требуется.
2. Сделайте доверенный checkout ревизии из принятого PR. По примеру выше
   подготовьте один внешний JSON под root с правами `0600`. GitHub App
   должен быть заранее выпущен и установлен на репозиторий. Имена и
   источники остальных входов приведены в таблице. MCP token создаётся
   автоматически и сохраняется в состоянии Base.
3. В каталоге `tools/assertion-memory-release/docker-adapter/test-compose`
   выполните команду Compose в начале инструкции. При NAT передайте
   `TEST_BIND_ADDRESS` с IPv4 интерфейса. Проверьте `docker compose --profile
   live-test ps -a` с тем же файлом: подготовка и регистрация завершились
   с кодом 0, broker и SSH healthy. Ошибки ищите в `docker compose --profile
   live-test logs prepare broker live-receiver register`.
4. После проверки прямого TEST SSH и согласованной регистрации цели
   используйте штатные GitHub Actions **Base Release** и **Visual Release**
   с опубликованным тегом соответствующего продукта. Проверяйте точный
   SHA в квитанции, readiness Base и штатный Visual TEST. Тег и условия
   существующего релиза определяют, какие stages могут выполняться;
   для проверки этой установки реальный релиз не запускался.
5. Для рабочего Visual понадобятся отдельные application-маршруты
   Sites/Gateway → Visual TEST и Visual → Base browser API с настроенным
   origin. Этот Compose их не публикует. Если включается модель,
   отдельно нужны авторизованный Codex, его разрешённый HTTPS-маршрут и
   связь Base с провайдером. В проверяемом здесь профиле provider=none.
6. Состояние Base и Visual разделено внутри `TEST_STATE_ROOT`. Новый путь
   даёт чистую установку. Повторный запуск с тем же путём сохраняет состояние.
   Данные со старой ВМ не копировались. Инструкция и входы относятся только
   к TEST; PROD здесь не настраивается.
