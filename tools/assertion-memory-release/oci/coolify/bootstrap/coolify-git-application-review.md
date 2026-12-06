# Coolify Application с Compose из Git

Для чтения Compose из Git нужен ресурс Application с build pack
`dockercompose`. Service использует сохранённый Compose.
В Coolify 4.7.10 создание Application принимает `git_commit_sha`,
а штатная очередь deployment использует сохранённый SHA, если вызов
не передаёт иной commit. HEAD используется как fallback при отсутствии
закреплённой ревизии.
[API Application](https://github.com/coollabsio/coolify/blob/v4.7.10/app/Http/Controllers/Api/ApplicationsController.php#L391)
[Постановка в очередь](https://github.com/coollabsio/coolify/blob/v4.7.10/bootstrap/helpers/applications.php#L27)
[Compose в Application и Service](https://coolify.io/docs/applications/builds/docker-compose).

В синтетике HTTPS remote доступен без credentials. Файл на закреплённом
commit содержит два разных digest Docker Hub, а HEAD временной ветки
содержит контрольный Compose с другим набором сервисов. Runner
проверяет HEAD до и после запуска. Приёмка требует recorded commit
и статус finished из очереди Coolify, отсутствие контрольного контейнера,
точный digest и image ID обоих запущенных контейнеров, два приватных HTTP
200 и отсутствие опубликованных портов.

Для перехода от release tag доверенный шаг должен разрешить tag в точный
commit Compose, сверить оба digest с манифестом выпуска и подать webhook
ресурсу, заранее закреплённому на этом SHA. Один UUID webhook не меняет
git pin. Для общего ресурса обновление pin нужно сериализовать с выкладкой
и подтверждением фактической ревизии, либо создать отдельный заранее
закреплённый ресурс. Одного заранее прочитанного HEAD недостаточно,
если другой writer может изменить ветку до Git checkout.

## Граница доступа к будущим private GHCR-пакетам

GitHub предупреждает, что доступ публичного репозитория к private package
может распространяться на его forks. Анонимный отказ не проверяет
поведение токена fork workflow. Предпочтительный вариант — отдельный
изолированный приватный release-репозиторий с явным доступом к пакетам,
без наследования прав от публичного репозитория. До подключения
продуктовых пакетов отдельный тест на безвредном private fixture должен
подтвердить успешный pull по digest под разрешённым приватным workflow
и отказ анонимному клиенту, постороннему workflow и синтетическому
fork-контексту. Результат одного fork-теста относится к проверенной
конфигурации и не заменяет ограничение package grants.
[Предупреждение GitHub о forks](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility#ensuring-workflow-access-to-your-package).

## Hosted результат

[Успешный run 47668961174](https://github.com/Bonzar/craft/actions/runs/47668961174/job/146143352987)
исполнял fixture из `9eb09ac88b09a8eac8e15858d9deedd1d4f3d38c`.
Git Application завершился на закреплённом
`ecc65abd2568c90acf0fec16d28ce42bd12c2afe`. У HEAD в том же remote
оставался контрольный Compose, и его контейнер не запустился.
Соседняя Application вернула HTTP 404. Оба закреплённых
изображения проверены независимо через Docker и дали приватный HTTP 200.
Тестовые Compose проекты удалены. Для этой ветки проверки на одноразовом
SSH-sidecar нужны Git и исходящий HTTPS. Ранний прогон упал с
`git: command not found`, потому что Git Compose читается по SSH
на target в дополнение к clone внутри helper.
