# Docker Compose TEST receiver

С доверенного GitHub checkout, из этого каталога:

```sh
TEST_BOOTSTRAP_BUNDLE=/absolute/path/test.json docker compose --profile live-test up -d --build
```

Compose собирает инфраструктурный образ на основе Ubuntu с закреплённым
digest. OpenSSH, Python и Docker CLI находятся внутри образа. Требуются Docker
Engine, Compose и доступ к источникам зависимостей. Сборки приложений Base и
Visual поступают только из штатных релизов.

По умолчанию TEST-порт опубликован как `127.0.0.1:22222`. Для прямого
маршрута установите `TEST_BIND_ADDRESS` в проверенный IPv4 интерфейса ВМ и
убедитесь, что VPC разрешает только выделенный TCP 22222. OpenSSH ограничивает
неаутентифицированные соединения через `MaxStartups` и
`PerSourceMaxStartups`. Административный 22 здесь не публикуется.

Закрытый файл принадлежит root, имеет права 0600 и хранится вне checkout:

```json
{
  "github_app": {"client_id":"APP_CLIENT_ID","installation_id":"INSTALLATION_ID","private_key_pem":"APP_PEM"},
  "receiver_host_key":"RECEIVER_OPENSSH_PRIVATE_KEY",
  "environments":{
    "configured-release-base-test":{"vm_id":"TEST_VM_ID","ssh_host":"TEST_PUBLIC_IPV4","ssh_port":"22222","ssh_host_pin":"ED25519_PUBLIC_PIN","ssh_key":"BASE_TEST_OPENSSH_PRIVATE_KEY"},
    "configured-release-visual-test":{"vm_id":"TEST_VM_ID","ssh_host":"TEST_PUBLIC_IPV4","ssh_port":"22222","ssh_host_pin":"ED25519_PUBLIC_PIN","ssh_key":"VISUAL_TEST_OPENSSH_PRIVATE_KEY"}
  },
  "broker":{
    "environment_node_id":"BASE_TEST_ENVIRONMENT_NODE_ID",
    "visual_signing_public_key":"ssh-ed25519 VISUAL_TEST_SIGNING_PUBLIC_KEY",
    "public_origin":"https://test.example",
    "owner_password":"TEST_OWNER_PASSWORD",
    "visual_read_token":"TEST_VISUAL_READ_TOKEN"
  }
}
```

Bootstrap регистрирует только кандидатные `RELEASE_DIRECT_TEST_*` в двух
TEST Environments. Перед включением рабочего релиза требуется согласованное
переключение активных TEST-параметров. На старте проверяются соответствие host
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
