# Граница запуска Coolify с локальной Docker-целью

[Успешный GitHub-hosted smoke](https://github.com/Bonzar/craft/actions/runs/47662512953)
на `1f5cdb13a3e848891081d498e96ebc0a7c059eb2` проверил две стадии.
Compose восстановил Coolify из одного `restore.tar`. Затем отдельный
runner-шаг подготовил Docker-цель, зарегистрировал её и проверил выкладку
по закреплённому digest. Повторный Compose-запуск в этом smoke проверял
состояние после импорта до регистрации новой цели. Он не проверял
идемпотентность регистрации цели после выкладки.

## Что делал runner вне Compose

1. На одноразовом хосте runner создал новые SSH host key и client key.
   Запустил отдельный `sshd` через `sudo`, привязанный к gateway приватного
   Docker bridge. Разрешил установленный client key только от IP контейнера
   Coolify и только для синтетического runner. Клиентом SSH был Coolify,
   учётной записью — root runner. После теста слушатель был остановлен.
2. Через приватную панель получателя выпустил синтетический токен для
   регистрации. Он отличался от восстановленного read-only токена одного
   Service. Через официальный API добавил SSH private key и создал
   запись о сервере с явным `ssh_host_key`, `proxy_type=none` и
   `instant_validate=false`.
3. Выполнил `POST /servers/{uuid}/validate` с `{"install":false}`. Этот
   вызов проверяет уже доступный SSH и Docker. Он не настраивает SSH
   на хосте и не добавляет новый ключ в его `authorized_keys`.

[OpenSSH Coolify](https://coolify.io/docs/core/infrastructure/servers/openssh)
[Создание сервера через API](https://coolify.io/docs/api/endpoints/servers/create-server)
[Права сервера Coolify](https://coolify.io/docs/core/infrastructure/servers/non-root-user)

## Что нужно для автоматической регистрации

- До запуска регистрации целевой хост должен принимать выделенный SSH
  ключ Coolify через приватный маршрут. Штатная схема Coolify требует
  root или выделенного пользователя с passwordless sudo. Подготовка этого
  пути требует прав администратора хоста. Передача контейнеру доступа к
  rootful Docker socket также выдаёт полномочия администратора Docker
  хоста, даже если порт сокета остаётся закрытым.
- Read-only токен одного Service не может регистрировать серверы и SSH
  ключи. Требуется отдельный API bearer с правами управления серверами.
  У Coolify 4.7.10 выпуск и отзыв personal API token документированы через
  приватную панель. Удаление файла или остановка init-контейнера не
  отзывает выданный bearer. Маршруты integration tokens управляют другим
  типом учётных данных.
- SSH-ключ рабочего управления целью должен оставаться действительным
  после завершения bootstrap, пока Coolify продолжает выкладывать на неё
  образы. Временным должен быть повышенный API bearer регистрации.

[Токены и область доступа](https://coolify.io/docs/core/security/credentials/api-tokens)
[Маршруты Coolify 4.7.10](https://github.com/coollabsio/coolify/blob/v4.7.10/routes/api.php)
[Допуск к Docker daemon](https://docs.docker.com/engine/security/)

Если предоставлены уже авторизованная приватная цель и штатный короткий
цикл доступа регистрации, проверка повтора должна сравнивать сохранённый
UUID и фактические host pin, адрес, порт и пользователя. При совпадении
запись переиспользуется, при конфликте регистрация останавливается.
Следующий smoke должен сверять UUID цели и Service после повторного
Compose-запуска. Этот сценарий не входит в успешный запуск выше.
