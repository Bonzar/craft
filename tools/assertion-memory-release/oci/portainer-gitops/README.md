# Portainer: GitOps для TEST

GitHub публикует и проверяет образ штатной цепочкой Release Please, затем
продвигает **только** Git-источник соответствующего TEST:
`refs/heads/delivery/portainer/base-test` или
`refs/heads/delivery/portainer/visual-test`. Источник содержит единственный
обычный файл `compose.json`; меняются только `services.<product>.image`
(exact GHCR digest) и две метки `io.bonzar.craft.release` и
`io.bonzar.craft.source`. Источник не содержит секретов, `latest`,
локальный реестр, publish port для панели или отдельный receiver.
Существующий менеджер сам опрашивает Git исходящим HTTPS каждые пять минут.
PROD не подключается, не обновляется и не должен подписываться на эти refs.

## Подключение существующего boot-комплекта

Постоянный runtime Compose не предоставлен веткой `main`; fixture
Portainer является временным стендом с другим способом создания stack.
До включения доставки из **реально принятого** boot-комплекта
спроектировать две отдельные, публично безопасные копии работающего
Compose, одна служба под ключом `base` или `visual` соответственно.
Сохранить фактические тома, сети, healthcheck, mounts и restart policy;
секреты/частные значения передаются через переменные из одного приватного
файла или существующие защищённые mounts, но никогда через Git. Начальные
digest/тег/SHA берутся из принятых immutable GitHub receipts, не из `latest`.
Две стартовые refs готовит доверенная bootstrap-операция; workflow не
создаёт refs и останавливается при отсутствующем/дрейфующем источнике.
До первой активации защитить обе ветки от force push, удаления и записи
любыми внешними субъектами; разрешить записи только действующему
доверенному релизному механизму. Если установленное правило GitHub не
пропускает штатный `github.token`, не отключать защиту и не добавлять
произвольный PAT; использовать уже согласованную минимальную релизную
идентичность отдельно. Base TEST допускается только для заранее созданного
защищённого `delivery/portainer/base-test` с запретом удаления и force push
и для последнего неизменяемого релиза Base с точными подписями исходного коммита.
Отдельного флага готовности для Base нет. Допуск Visual TEST
`PORTAINER_VISUAL_TEST_GITOPS_READY` остаётся без изменений.

Для новых запусков Visual задача `deliver_test_git` запускается после успешных
публикации и подписи. Если доставка не удалась, в исходном запуске выберите
**Re-run jobs** только для `deliver_test_git`. Сборка и публикация не повторяются:
задача сверяет неизменяемый релиз и его образ с исходным запуском. Пока допуск
выключен, задача показывает явную ошибку до обращения к ветке доставки.
Старые запуски используют исходный workflow и эту возможность не получают.

При bootstrap после приватной установки менеджера и получения
уже доверенного Portainer API key:

    python3 -B tools/assertion-memory-release/oci/portainer-gitops/bootstrap.py /scheme/private-config.json

Файл предназначен для того же boot runner, владелец процесса,
без доступа группы/остальных, ни одной копии в Git:

    {
      "portainer_origin": "https://127.0.0.1:9443",
      "portainer_ca": "/host/trust/existing-portainer-public-ca.pem",
      "portainer_api_key": "<existing approved key>",
      "test": {"base": {}, "visual": {}}
    }

TLS CA должна проверять **фактический** сертификат loopback endpoint,
включая его IP SAN; скрипт не отключает проверку, не открывает ingress,
не выпускает ключ и не создаёт новый endpoint. Boot-комплект может
передать реальные переменные через `test.base` и `test.visual` (данные
остаются между boot runner и тем же менеджером). CLI сначала сопоставляет
единственный штатный Docker endpoint и обе роли. Для CE 2.45.4 он создаёт один административный GitOps Source через
`POST /api/gitops/sources/git` (интервал задаётся именно на Source),
затем два отсутствующих Git-стэка со своим ref и выбранным SourceID.
Он проверяет их настройки и
при повторе не дублирует. Существующий несовпадающий stack не заменяет,
не останавливает и не мигрирует. Если реально работают string-backed
стэки с другими именами, нельзя запускать второй экземпляр с их state
volume; сначала отдельная согласованная процедура переноса с полной
сверкой actual mounts, маршрута и возможности возврата. Успех Git или
Portainer settings API не является квитанцией фактической выкладки.

### Приёмка

Локально: `cd tools/assertion-memory-release/oci/portainer-gitops && python3 -B -m unittest -v`.
Проверяются реальное обновление одного ref в двухветочном bare Git fixture,
неизменность второго и повтор без дубликата; Git API Portainer тестируется
моком в unit suite. Источник CE 2.45.4 определяет схему GitOps. Реальный smoke на существующем менеджере
должен подтвердить выбранный Docker endpoint, совместимость API
(`POST /api/stacks/create/standalone/repository` и GET stack),
changed Git hash, **фактически** запущенный digest/healthy для нужного TEST,
работающий Base API и Visual, отсутствие эффектов в другом TEST и PROD.
Никогда не открывать management/Docker API ради этого smoke.

[Официальный Portainer Git stack](https://docs.portainer.io/user/docker/stacks/add)
· [Portainer CE create handler](https://github.com/portainer/portainer/blob/develop/api/http/handler/stacks/create_compose_stack.go).

### Base: повтор TEST и штатное подтверждение PROD

Обычный Release Please собирает и публикует Base отдельно от Visual. Если
доставка уже опубликованного образа на TEST не прошла, откройте исходный
run Release Please и выберите **Re-run job** у `deliver_test_git` сервиса
Base. Сборка и публикация не повторяются. И на первом запуске, и на повторе
job сверяет исходные ID релиза, commit и digest с неизменяемой подписанной
квитанцией и OCI provenance, проверяет защиту целевой ветки и обновляет
только Base TEST. Старый, чужой или неоднозначный релиз не доставляется.

Для уже подписанного выпуска, чей исходный run не дошёл до доставки,
в защищённом `main` используйте `replay_base_test_tag` в **Release Please**:
это только доставка последнего неизменяемого Base на TEST. Такой повтор
не подписывает образ, не меняет Visual и не запускает шаг подтверждения PROD.

Успешная обычная доставка Base TEST (в том числе повтор того же job)
запускает **Base PROD promotion** на защищённом `main`. Тег берётся не из
ручного ввода, а из проверенной цепочки исходного релизного run, merged
PR, GitOps TEST pin и immutable подписи. До ожидания штатного reviewer
job публикует в GitHub Summary точные release/source/image, digest
конфигурации Linux amd64 и обе Git-вершины. Только после полного применимого приёмочного прогона reviewer через существующий
доступ к Manager проверяет только фактически работающий Base TEST
(immutable image pin, config ID, running, healthy) и оставляет указанный
в Summary комментарий при штатном approval. Не подтверждайте по общему
health или Git-вершине.

После approval проверяются та же подпись, точные живые Git-вершины и
неизменившаяся политика PROD, включая запрет обхода администраторами.
Проверяется автор и точность комментария из GitHub review history.
Workflow не делает независимый запрос к ВМ: комментарий фиксирует
наблюдение reviewer, а не машинную аттестацию live. Если любой pin
изменился, нужен новый запуск. Штатные Base writers сериализованы;
PROD получает только уже проверенный digest, без force push, и без
изменений TEST/Visual. После применения отдельно проверьте фактически
работающие PROD digest и health.
