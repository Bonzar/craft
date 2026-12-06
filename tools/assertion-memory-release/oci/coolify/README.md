# Пробный ресурс Base + Visual для Coolify

`compose.yaml` — шаблон для штатного Docker Compose Empty (Coolify Service).
Для двух продуктов нужен один ресурс на контур и неизменяемые `BASE_IMAGE`
и `VISUAL_IMAGE`. Допустимые refs для выпуска имеют вид
`ghcr.io/bonzar/assertion-memory[-visual]@sha256:<64 hex>`.
Для локальных проверок можно подставить локальные образы. Не выдавайте
локальный image ID за digest опубликованного манифеста GHCR.

## Развёртывание

1. Поднимите Coolify по [официальной инструкции](https://coolify.io/docs/get-started/installation).
   Для отдельной установки используйте закреплённые Compose-файлы и один
   приватный env-файл. Первый API token выпускается через приватный UI.
   Для ресурса нужен уже зарегистрированный Docker target с проверенным
   SSH host pin. Оставьте панель на loopback и не включайте автопрокси.
2. На Docker target положите `base-nginx.conf`, `visual-nginx.conf` и
   root-controlled runtime inputs по абсолютным путям. Используйте
   `base.example.json` и `product.env.example` как схемы. Файл Base JSON
   должен принадлежать root или UID 10000, иметь одну ссылку и быть
   недоступным на запись группе и другим пользователям. Доступ к секретным
   входам ограничьте сервисным UID 10000. `asset-token` содержит 64
   hex-символа. MCP token — отдельный приватный файл 0600, принадлежащий UID
   10000. Owner password используется для первого запуска чистого Base.
3. Один раз зарегистрируйте TEST Service с
   `POST /api/v1/services`: `project_uuid`, `environment_uuid`,
   `server_uuid`, `destination_uuid`, `instant_deploy:false`,
   `docker_compose_raw` = base64 этого файла. Не задавайте `urls`.
   Сохраните Service UUID и UUID двух переменных образов. Credentials
   GHCR для pull выдаются отдельно с правом packages:read на этой ВМ.
4. Сохраняйте один и тот же UUID ресурса между релизами для стабильного
   имени тома. Base хранит SQLite в `base-state`, Visual читает манифест и
   assets из неизменяемого образа, с отдельным read-only mount credentials.
   Создание другого проекта или ресурса даёт отдельное состояние. Рабочие
   данные этим пакетом не переносятся.

Sidecar Base слушает внутри той же сети на 8081 и проксирует только
`/api/v1/` на loopback 8891, сохраняя Origin и Cookie. Настройте
`public_origin` на реальный TEST browser origin. MCP 8893 остаётся на
loopback и отсутствует в конфиге прокси. Sidecar Visual слушает на 8082
и пропускает только POST к bearer-auth origin на loopback 8829. Он передаёт
Authorization и не включает portable static mode. Нет Docker ports или
публичного ingress. Связь Visual → Base queue, UI/Gateway и модель — отдельные
контракты перед рабочим запуском. Схема не выдаёт их за проверенные.

## Контракт одного GitHub Action

- Вход от Release Please: `release_tag`, `source_sha`, два OCI refs и
  два `image_digest`. В protected TEST job проверить, что published tag
  привязан к SHA, а attestation каждой ссылки подтверждает digest,
  репозиторий, workflow и commit. Задать concurrency на конкретный TEST
  Service UUID. Не использовать registry tag для запуска.
- Для существующего Service выполнить
  `PATCH /api/v1/services/{service_uuid}/envs/{env_uuid}` для двух
  заранее заведённых переменных, с телом
  `{"key":"BASE_IMAGE","value":"ghcr.io/…@sha256:…"}`
  и соответствующим Visual. Сверить значения после обновления, пока сервис
  ещё не перезапущен. Если одно из обновлений не прошло, не запускать.
- Для остановленного Service используйте
  `POST /api/v1/services/{service_uuid}/start`. Для уже запущенного
  Service предусмотрен `POST /api/v1/services/{service_uuid}/restart`
  с JSON `{"latest":true}`. Положительный HTTP ответ
  означает приём операции. Для Service это не тот deployment UUID, который
  Coolify возвращает для Docker Image Application. Проверять статус через
  `GET /api/v1/services/{service_uuid}` и отдельные runtime smoke.
- Receipt для job: два ожидаемых digest, два фактических digest
  запущенных контейнеров, результаты Base health и запрета без
  owner-сессии, Visual POST без bearer 401 и с bearer 200,
  отметка отсутствия публикации MCP и точный `source_sha`.
  Фактический digest сверяется на доверенной стороне Docker через
  `docker inspect` (image ID работающего контейнера против image ID
  того же `image@digest`), а не из YAML или переменной Coolify.
  API Service не даёт проверенного независимого поля runtime digest.
  До появления доверенного доступа к этой проверке pipeline завершает
  TEST без promotion. PROD в этом пакете не настраивается.

## Вход Actions без нового порта

Используйте существующий авторизованный TLS listener на том же хосте,
который видит Coolify на loopback. В отдельном vhost
[actions-ingress.nginx.conf.example](actions-ingress.nginx.conf.example)
mTLS требует выделенный client certificate protected TEST job, а
Upstream отдельно требует Coolify bearer token с правами read/write/deploy
только на одном Service. Разрешены пять точных маршрутов: status,
две переменные образов, start и restart. Рендер Compose, произвольный PATCH шаблона,
глобальный /deploy, административная UI и server setup недоступны.
Для pre-start проверки значений нужен доверенный приватный наблюдатель
либо отдельно утверждённый read-only маршрут с подходящим scope.
Этот пример не назначен ни одному живому TLS endpoint. На новой ВМ
не обнаружен listener 443; дополнительных портов не открывали.

## Синтетическая приёмка

Для точного исходного OCI-коммита
`b3ed5706b975c11d71abf899723941ddcea0acc3` оба образа собраны локально.
В одноразовом Coolify Service 4.7.10 использованы только локальные образы
с `pull_policy: never`. Фактические Docker image ID сверены с локальными
digest каждого образа. Base health — 200, capabilities требует owner session,
в приватном MCP проверены 401/200 и запись в чистую SQLite (0 → 1).
Visual sidecar проверен с отсутствующим, неверным и верным bearer
(401/401/200). Оба sidecar возвращают 404 для MCP; порты не опубликованы.
На пробе не было GHCR push, доступа к модели или штатной TEST-выкладки.
