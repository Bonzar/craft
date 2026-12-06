# Coolify 4.7.10 из одного Compose

Пакет запускает изолированный control plane. Нужны Linux, Docker Engine,
Compose v2, доступ к реестрам для скачивания образов и свободный loopback-порт.
Для проверки запуска не нужны облачные метаданные, публичный IP или SSH.

Рядом с `compose.yaml` положите закрытый файл `platform.env` (0600) по
[примеру](platform.env.example). `APP_KEY` — 32 случайных байта в Base64 с
префиксом `base64:`. Задайте отдельные случайные значения для PostgreSQL,
Redis и Pusher и учётные данные первого администратора. Coolify требует
для пароля верхний и нижний регистр, цифру и символ. Порт в
`APP_URL` должен совпадать с `COOLIFY_LOCAL_PORT`.
Оператор Docker имеет доступ к окружению контейнеров.

```sh
docker compose --env-file platform.env up -d --wait --wait-timeout 140
```

Используются закреплённые digest и тома Compose. Панель доступна через
loopback. У контейнеров нет Docker socket. Запуск не регистрирует Docker
target, не включает прокси и не разворачивает приложения.

## Первичная авторизация

В production на чистом Coolify 4.7.10 API выключен. Штатный путь проходит
через приватную панель Settings → Advanced → API access, затем Keys &
Tokens → API Tokens. Для проверки статуса выберите только `read` и один
Service. Установите срок и перенесите значение непосредственно в secret
store. Штатный запуск из одного `platform.env` не включает API и не выдаёт
токен. Artisan `install:api` устанавливает маршруты Laravel, а seeder
токенов пропускает production.
[Управление API](https://coolify.io/docs/api/ip-allowlist)
[Токены](https://coolify.io/docs/core/security/credentials/api-tokens)
[Seeder настроек](https://github.com/coollabsio/coolify/blob/v4.7.10/database/seeders/InstanceSettingsSeeder.php)
[Seeder токенов](https://github.com/coollabsio/coolify/blob/v4.7.10/database/seeders/PersonalAccessTokenSeeder.php)

Штатное восстановление может перенести готовую конфигурацию экземпляра.
Для него нужны отдельный дамп Coolify и исходный `APP_KEY`, а для сохранения
привязок серверов — соответствующие SSH-материалы. Это путь восстановления
предварительно настроенного экземпляра. Данные приложений в этот дамп
не входят. [Восстановление Coolify](https://coolify.io/docs/core/backup-and-recovery/instance-restore)

[Санитизированный журнал синтетического прогона](verification.txt).

## Необязательный импорт конфигурации

Используйте `compose.import.yaml` только для нового выделенного Compose
проекта. Единственный конфиденциальный вход на получателе — файл
`restore.tar` с правами 0600 рядом с Compose. YAML и скрипты из репозитория
не содержат секретов. Отдельный `platform.env` рядом с Compose нужен
только для другого режима, чистой установки. Для импорта он находится
внутри архива вместе с дампом. В корне tar должны быть ровно два файла:

- `instance.dmp` — полный доверенный custom-format дамп базы control
  plane Coolify 4.7.10, созданный `pg_dump -Fc`. Приложения, пользовательские
  базы и их тома сюда не входят.
- `platform.env` — те же `APP_KEY` и настройки экземпляра, которые нужны
  для восстановления, плюс отдельные credentials получателя. Перечислите
  ровно `APP_KEY`, `APP_ID`, `APP_URL`, `DB_PASSWORD`, `REDIS_PASSWORD`,
  `PUSHER_APP_ID`, `PUSHER_APP_KEY`, `PUSHER_APP_SECRET`. Одно значение на
  строку в формате `KEY=value`, без пробелов и кавычек. Используйте новые
  случайные символьные значения DB/Redis длиной не менее 24. Для
  loopback укажите `http://127.0.0.1:18080` либо согласуйте
  `COOLIFY_LOCAL_PORT` и `APP_URL`. Пароли первоначальной регистрации
  в режиме restore не задаются.

```sh
docker compose -p coolify-import -f compose.import.yaml up -d --wait
```

Для отдельной приёмки без публикации каких-либо портов используйте
несекретный override. HTTP-проверки выполняются внутри Docker-сети
проекта.

```sh
docker compose -p coolify-import -f compose.import.yaml \
  -f compose.import.no-ports.yaml up -d --wait
```

Собирайте архив в закрытом каталоге подготовки (`umask 077`,
`tar -cf restore.tar instance.dmp platform.env`). Из него на получателя
переносится только `restore.tar`.

Получатель использует отдельный том и PostgreSQL без опубликованного
порта. После healthcheck PostgreSQL init читает архив штатным
`pg_restore`, затем выполняет полученный SQL в одной транзакции psql.
Транзакционная блокировка PostgreSQL сериализует импорт. Перед SQL
проверяется пустота БД, поэтому режим `--clean` не используется.
Отдельная схема `craft_coolify_import` хранит digest пакета в той же
транзакции. Повтор точного пакета пропускает запись, а другой пакет
отклоняется. Coolify ждёт успешного выхода из init. Обычный
`compose.yaml` для чистого старта остаётся отдельным входом.

Восстанавливайте только архив, созданный доверенным администратором.
PostgreSQL выполняет SQL из архива. Проверка ожидаемых таблиц ловит
ошибку выбора формата, но не заменяет проверку происхождения.
Пакет и его промежуточный том содержат закрытые данные.
Скрипты печатают только этап или категорию результата, не SQL и не
значения секретов. После переноса нужно проверить область API-токенов,
доступ к Docker target и доверенные адреса новой ВМ.
[Предупреждение PostgreSQL о восстановлении](https://www.postgresql.org/docs/15/app-pgrestore.html)
[Восстановление Coolify](https://coolify.io/docs/core/backup-and-recovery/instance-restore)

Локальная регрессия `bash test-import.sh` использует реальный PostgreSQL
и синтетические таблицы. [Проверки отдельной регистрации Docker-цели](target-commissioning.md).

## Один запуск с готовой Docker-целью

Этот вариант проверен на одноразовом GitHub-hosted runner с Coolify 4.7.10.
Положите доверенный `restore.tar` с правами 0600 рядом с файлами Compose.
При использовании этого override архив содержит ровно четыре файла:

- `instance.dmp` и `platform.env` из подготовленного Coolify с уже зарегистрированной целью и исходным `APP_KEY`.
- `target-host` — приватный ключ SSH-сервера sidecar. Дамп содержит закреплённый публичный ключ сервера и зашифрованный приватный клиентский ключ Coolify.
- `target-client.pub` — публичный клиентский ключ Coolify для входа в sidecar.

Используйте отдельную пару SSH identities для каждого комплекта. Не запускайте
один архив одновременно на двух настоящих ВМ. Архив даёт возможность
представиться обеими сторонами SSH. Храните его вне Git.

```sh
docker compose -p coolify-import -f compose.import.yaml \
  -f compose.import.no-ports.yaml -f compose.hosted-sidecar.yaml \
  up -d --wait --wait-timeout 180
```

Compose восстанавливает цель по внутреннему DNS-имени `ssh-target` без
регистрации через API и без bootstrap-токена у получателя. Тестовый
валидатор запускал один восстановленный Service отдельным scoped
`read+deploy` токеном. Этот токен не был входом Compose. Широкий токен
отозвали на источнике до создания архива и получили HTTP 401.
Команда Compose готовит Coolify и Docker-цель. Выкладка образа остаётся
операцией Coolify.

Порты не публикуются. Только приватный SSH sidecar получает Unix socket
Docker. Этот socket даёт административные полномочия над всем Docker
Engine хоста. Внутренняя сеть и SSH pin ограничивают доступ к sidecar,
а доступ самого sidecar к Engine остаётся полным. Профиль проверен
только на одноразовом runner.

Hosted smoke проверил восстановление на другом внутреннем IP при
сохранении DNS и SSH pin, запуск публичного Nginx по точному digest,
фактический образ и HTTP 200, отказ scoped токену вне Service и
сохранение UUID цели, Service и ID контейнера после повторного Compose.
[Hosted smoke 47664555264 на cfe11378340b85af19a843ea8bee27098a2f3e78](https://github.com/Bonzar/craft/actions/runs/47664555264).

## План проверки private GHCR

1. Использовать отдельный уже существующий приватный синтетический пакет
   с известным `ghcr.io/<owner>/<fixture>@sha256:<digest>`. Если такого
   пакета нет, его подготовка требует отдельного разрешения.
2. На чистом одноразовом runner подтвердить отказ чтения этого digest
   без авторизации. Дать тестовому job только `packages: read` и явно
   разрешить репозиторию читать этот пакет. Передать токен через stdin
   во временный закрытый Docker config именно того клиента sidecar,
   который выполняет pull. Проверить, что Coolify использует этот config.
   [Аутентификация и pull по digest в GHCR](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry).
3. Запустить один синтетический Service через scoped API, сверить точный
   digest и ID реально запущенного образа независимо от статуса Coolify,
   получить HTTP 200 по приватной сети. Повтор Compose должен сохранить
   идентичность цели и Service. Удалить временный Docker config и
   фикстуры. Проверка пока не проводилась.

## Проверка приватности перед публикацией Base и Visual

Кандидат `.github/workflows/prepare-craft-release-image.yml` проверяет
существующие пакеты `assertion-memory` и `assertion-memory-visual`
непосредственно перед соответствующим `docker push`. Ответ GitHub API с
тем же токеном job должен подтвердить точное имя, тип `container`,
`visibility=private` и `repository.full_name=Bonzar/craft`. HTTP 404,
403, недоступный API, отсутствие ссылки в ответе и несовпадение цели
блокируют публикацию. Наличие связи и успешное чтение метаданных не
заменяют разрешение на запись, которое GHCR проверяет при push.

В review job публикации явно выключен. Штатный caller сохранён с прежним
pin и выключенными задачами публикации. После отдельного одобрения
для подключения потребуется новый immutable pin и согласование
соответствующего signer SHA. Синтетические проверки локально запускаются
командой `python3 tools/assertion-memory-release/oci/coolify/bootstrap/test-publish-preflight.py`
с установленными PyYAML и jq. Они исполняют YAML shell с заглушками
GitHub и Docker и проверяют число вызовов push.

На GitHub-hosted runner `GITHUB_TOKEN` живёт в пределах job. Пакет
должен разрешать доступ репозиторию Actions. Для повторных pull на ВМ
нужна отдельная учётная запись с доступом только на чтение нужных
пакетов и отдельный ротируемый credential. Для Docker login вне Actions
GitHub документирует PAT classic с `read:packages`. Его хранит
защищённый secret store и получает только Docker-клиент, выполняющий
pull. [Аутентификация GHCR](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry#authenticating-to-the-container-registry).

Следующая проверка по отдельному разрешению: сначала read-only ответ
метаданных обоих существующих пакетов с точной привязкой и
`visibility=private` под идентичностью release job, затем проверка
неизменяемого digest каждого одобренного артефакта. При изолированной
выкладке проверить через Docker фактические image ID обоих запущенных
контейнеров, их соответствие запрошенным digest и приватный health.
Документация API для user-scoped GET описывает публичные пакеты, поэтому
подтверждение полей именно для двух private пакетов остаётся обязательной
живой проверкой. При неполном ответе job остановится.
[GitHub REST Packages](https://docs.github.com/en/rest/packages/packages#get-a-package-for-a-user).

## Импорт отдельного Craft TEST

Этот overlay ожидает один заранее подготовленный доверенный
`restore.tar` (0600) с одним проектом и одним Compose Service
`craft-base-visual-test` в окружении `test`. У сервиса должна быть
заранее подготовленная штатная Docker-цель. Версии и digest образов
подаёт штатный релиз. Ресурсы PROD, базы приложения и существующие тома
Base в архив не входят.

```sh
docker compose -p craft-coolify-test-isolated -f compose.import.yaml \
  -f compose.import.no-ports.yaml -f compose.import.craft-test.yaml \
  up -d --wait --wait-timeout 180
```

В выделенном проекте штатный импорт восстанавливает метаданные
ресурса в пустой PostgreSQL. Перед запуском Coolify дополнительная
read-only проверка требует ровно один проект и один Service,
отсутствие Application и принадлежность Service окружению TEST.
Это предпроверка метаданных, а не проверка
структуры Compose или работающих контейнеров. Остальные Compose
проекты и GitHub в команду не входят.

Bootstrap импортирует уже настроенный ресурс из архива. Он не
выпускает новый Coolify token, не меняет Docker target и не
запускает публикацию или деплой приложений. Подготовленный архив
этого TEST и штатный автоматический запуск его приложений ещё
должны быть подтверждены отдельно.

## Проверка чистой настройки из одного файла

`bash test-clean-commissioning.sh` создаёт отдельный Compose-проект и
синтетический закрытый `platform.env`, запускает Coolify 4.7.10 без
публикации портов и удаляет только этот проект. Скрипт проверяет health,
ответ API без credential и количество токенов в базе. Он не регистрирует
Docker target и не изменяет существующий Coolify.

Первый запуск Coolify поддерживает автоматическое создание администратора
через `ROOT_USER_EMAIL` и `ROOT_USER_PASSWORD`. В закреплённом production
образе [InstanceSettingsSeeder](https://github.com/coollabsio/coolify/blob/v4.7.10/database/seeders/InstanceSettingsSeeder.php)
оставляет API выключенным, а
[PersonalAccessTokenSeeder](https://github.com/coollabsio/coolify/blob/v4.7.10/database/seeders/PersonalAccessTokenSeeder.php)
не создаёт токенов. Документированный
[способ включения API и выдачи токена](https://coolify.io/docs/core/security/credentials/api-tokens)
использует панель. Для штатных API-вызовов создания проекта, окружения и
сервиса нужен действующий bearer этого экземпляра Coolify с правом записи
в выделенной TEST team. Для нового экземпляра пароль администратора
не является таким bearer. Документированного bootstrap-параметра для
выдачи первого API-токена в этой версии не найдено.

Импорт остаётся штатным способом переноса уже подготовленной конфигурации,
но на чистом экземпляре без исходного дампа он не может сформировать
TEST ресурс. Комплект не меняет рабочую БД для обхода этой границы.
