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
и синтетические таблицы. Полный запуск получателя с настоящим дампом
Coolify и проверкой API ещё не подтвердили.

[Проверенные условия регистрации локальной Docker-цели](target-commissioning.md).
