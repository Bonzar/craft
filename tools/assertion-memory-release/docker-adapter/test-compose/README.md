# Compose-приёмник TEST

Один запуск для изолированной приёмки:

```sh
TEST_BOOTSTRAP_BUNDLE=/absolute/path/to/test.json docker compose --profile synthetic up -d
```

Результат приёмки записывает сервис `verify`. Успех соответствует его exit 0.

Синтетический JSON содержит только локальные имена окружений:

```json
{"mode":"synthetic-test-only","environments":["configured-release-base-test","configured-release-visual-test"]}
```

Файл принадлежит root и имеет права 0600. На проверенной Ubuntu нужен локальный образ
`craft-base-clean-stage:f78d517` (ID начинается с `9d87573e6dce`), штатный OpenSSH
и Docker Compose. В синтетическом режиме ключи создаются в новых томах проекта,
штатные команды Base и Visual распознаются и отклоняются на границе загрузки архива.
Посторонняя команда отклоняется отдельно. Контейнер не публикует порт, не имеет
Docker socket, GitHub и рабочие окружения не используются.

Для кандидата регистрации уберите профиль `synthetic`. Во входном файле нужны
`github_app` (client_id, installation_id и private_key_pem),
`receiver_host_key` (закрытый Ed25519 ключ приёмника), а также `environments`
с двумя объектами из примера ниже. Bootstrap проверяет соответствие host pin
собственному ключу и размещает в томе приёмника только его собственный host key
и публичные половины deploy keys. Оба объекта должны указывать на тот же
порт 22222 и тот же host pin. Файл должен храниться вне репозитория.

```json
{
  "github_app": {"client_id":"APP_CLIENT_ID","installation_id":"INSTALLATION_ID","private_key_pem":"APP_PEM"},
  "receiver_host_key":"RECEIVER_OPENSSH_PRIVATE_KEY",
  "environments":{
    "configured-release-base-test":{"vm_id":"TEST_VM_ID","ssh_host":"TEST_PUBLIC_IPV4","ssh_port":"22222","ssh_host_pin":"ED25519_PUBLIC_PIN","ssh_key":"BASE_TEST_OPENSSH_PRIVATE_KEY"},
    "configured-release-visual-test":{"vm_id":"TEST_VM_ID","ssh_host":"TEST_PUBLIC_IPV4","ssh_port":"22222","ssh_host_pin":"ED25519_PUBLIC_PIN","ssh_key":"VISUAL_TEST_OPENSSH_PRIVATE_KEY"}
  }
}
```

Регистрация ограничена именами `RELEASE_DIRECT_TEST_*` двух TEST Environments.
Это изолированный кандидат: внешний listener, полноценная активация сборки
через Docker broker и переключение активных GitHub параметров вне этого запуска.
Для работы обычного Base wrapper отдельно потребуется pin проверенной ревизии
reusable workflow. PROD не участвует в приёмке.

Контейнер использует штатный `receiver_forward.py`, только когда доступен
соответствующий Unix socket в томе `broker`: `base-test.sock` (UID 10000)
или `visual-test.sock` (UID 10001). Без сокета команда останавливается до
передачи тела. Docker socket остаётся у доверенного локального контроллера.
Создавать Unix endpoints должен штатный брокер с отдельной политикой TEST.
Для Base его `reusable_sha` должен совпасть с pin в wrapper, сейчас это
`3f9fc8dab79a61f105b0f7746bacca4925a852e5`. Сначала этот точный коммит
нужно опубликовать и сделать доступным GitHub, затем применять wrapper и
политику согласованно. Текущие рабочие параметры менять до этого нельзя.

Пример полей root-owned политики штатного Base TEST receiver:

```json
{
  "mode": "pinned_wrapper",
  "reusable_sha": "3f9fc8dab79a61f105b0f7746bacca4925a852e5",
  "repository_id": "1260097465",
  "environment_node_id": "<configured-release-base-test environment node ID>",
  "vm_id": "<TEST VM ID>"
}
```

Pin указывает на коммит с прямым reusable workflow в этой же ветке. При
объединении PR сохраните этот коммит в истории (обычный merge commit).
Настоящий GitHub OIDC проверяется настроенной политикой штатного receiver.
Изолированные испытания инициировали только синтетическую подпись и данные.

На craft-access-test по SSH Compose → Unix broker → Docker проверены две
синтетические активации Base TEST и две Visual TEST с readiness и receipts.
Отдельный запуск того же Compose проверил регистрацию кандидатных
`RELEASE_DIRECT_TEST_*` в GitHub без переключения действующей конфигурации.
