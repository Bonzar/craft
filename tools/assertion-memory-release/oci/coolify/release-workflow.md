# Контракт GitHub Actions → Coolify TEST

Этот контракт проверен на уровне маршрутов с Nginx, временным CA и mock API
в Docker network none. Клиент и mock использовали loopback общего сетевого
пространства. Никакого опубликованного порта. Без сертификата Nginx вернул
400, без bearer mock вернул 401, пять разрешённых сочетаний дали 200.
Неверный метод дал 405, form body — 415. UI, SSH-пути, чужой Service,
чужой путь env и глобальный deploy дали 404 без запроса к mock.

## Входы защищённого GitHub TEST Environment

| Тип | Предлагаемое имя | Источник |
| --- | --- | --- |
| Variable | `COOLIFY_TEST_API_ORIGIN` | HTTPS-имя выделенного vhost |
| Variable | `COOLIFY_TEST_SERVICE_UUID` | UUID из ответа создания TEST Service |
| Variables | `COOLIFY_TEST_BASE_ENV_UUID`, `COOLIFY_TEST_VISUAL_ENV_UUID` | Метаданные двух переменных Service |
| Secret | `COOLIFY_TEST_API_TOKEN` | Coolify, полномочия управления этим TEST ресурсом; без root/read:sensitive |
| Secrets | `COOLIFY_TEST_CLIENT_CERT_PEM`, `COOLIFY_TEST_CLIENT_KEY_PEM` | Выделенный клиентский сертификат и ключ защищённого TEST job |
| Variable, если нужен свой CA | `COOLIFY_TEST_SERVER_CA_PEM` | Публичная цепочка доверия server TLS |

Файлы клиента создавать с umask 077 и удалять при выходе job. Для pull
GHCR отдельно нужен packages:read на Docker target. Ключ CA остаётся у
владельца CA и не попадает в GitHub. Секреты Base/Visual остаются файлами
на Docker target. Их не передают через API релиза.

## Однократная регистрация и обычный релиз

1. Приватно зарегистрировать Service через
   `POST /api/v1/services` с `name`, `project_uuid`,
   `environment_uuid` (или `environment_name`), `server_uuid`,
   `destination_uuid`, `instant_deploy:false` и
   `docker_compose_raw` (base64 шаблона). Оставить `urls` незаданным.
   Указать пути и создать `BASE_IMAGE` и `VISUAL_IMAGE` приватно.
2. Из producer получить для каждого продукта `release_tag`, `source_sha`,
   `image` и `image_digest`. Проверить release binding и GitHub attestation
   для этих immutable refs. Сериализовать операции для Service одним
   concurrency group. При частичной записи не посылать start/restart.
3. `PATCH /api/v1/services/{service_uuid}/envs/{env_uuid}` с JSON
   `{"key":"BASE_IMAGE","value":"ghcr.io/bonzar/assertion-memory@sha256:…"}`,
   затем то же для `VISUAL_IMAGE` и `assertion-memory-visual`.
   В 4.7.10 успешный PATCH возвращает 201. Приватный наблюдатель сверяет
   оба сохранённых refs перед запуском. Не расширять токен до
   `read:sensitive` ради этого.
4. Для остановленного Service `POST .../{service_uuid}/start` с JSON
   `{}`. Для работающего `POST .../{service_uuid}/restart` с JSON
   `{"latest":true}`. Ответ 200 означает постановку в очередь.
   `GET /api/v1/services/{service_uuid}` позволяет наблюдать статус,
   но не подтверждает новый digest или health.

**Граница ingress.** В Coolify 4.7.10 метод `update_env_by_uuid`
выбирает переменную по полю `key` внутри Service. UUID в URL не связывает
тело с этим ключом. Сам Nginx обеспечивает точные HTTP-методы и один
Service, но не разграничивает права на отдельные переменные внутри него.
Держите внешний ingress закрытым до отдельного решения по этой границе.
Loopback-проба не проверяла авторизацию живого Coolify с этих маршрутов.

## Независимое подтверждение после запуска

Доверенный наблюдатель на Docker target находит ровно один запущенный
контейнер для каждого из сервисов `base` и `visual` по Compose project и
service labels. Сверяет `docker inspect --format '{{.Image}}' <container>`
с `docker image inspect --format '{{.Id}}' <exact-image@sha256>` для
того же локального платформенного образа. Это связывает запущенный
image ID с ожидаемым digest, включая multi-platform index. Убедиться,
что ни у одного из четырёх контейнеров нет опубликованных портов.

Из приватной среды выполнить Base /api/v1/health (200), защищённое
чтение без owner session (401), и Visual POST /memory-visual-test-read
без bearer (401) и с bearer (200, валидный manifest). Подтвердить, что
sidecar не публикует MCP. Для рабочего TEST отдельно нужен штатный Visual
smoke. Receipt содержит Service UUID, release identity, два проверенных
digest и результаты health. Доступ наблюдателя остаётся отдельным
условием интеграции. Сетевой API Coolify не заменяет наблюдение Docker.

## Первый внешний preflight

Используйте отдельный [GET-only шаблон](actions-preflight.nginx.conf.example).
Единственный путь — `GET /api/v1/services/{service_uuid}`. POST, PATCH,
status других Service и панель к upstream не передаются. Для этого
прогона выпустите отдельный `COOLIFY_TEST_PREFLIGHT_READ_TOKEN`
через Keys & Tokens → API Tokens, только `read`, scope ровно один
синтетический Service, с коротким сроком.

При собственном CA опубликовать можно только PEM публичного server CA и
SHA256 fingerprint. Сертификат сервера должен содержать SAN для выбранного
имени или IP. Секретный ключ клиента и токен передаются напрямую в
защищённый TEST Environment через авторизованный секрет-хранилище/API
по stdin или временный файл 0600. PEM сертификата клиента отдельно от
ключа. Ротация: выпустить нового клиента, подтвердить GET, отозвать старый.

Для PATCH текущий шаблон проверяет путь, метод и Content-Type, но
стандартный ingress в этой проверке не обеспечивал строгую JSON-схему.
Переменная Nginx request body доступна после чтения тела, а проверки
`if` rewrite выполняются раньше. Не считать проверку Content-Type
валидацией ключей. Для публикации PATCH нужен отдельно доказанный
штатный механизм, принимающий только конкретный key и допустимый
immutable ref и отклоняющий дубли и лишние поля до Coolify.
