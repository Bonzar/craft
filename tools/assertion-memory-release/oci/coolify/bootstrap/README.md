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
