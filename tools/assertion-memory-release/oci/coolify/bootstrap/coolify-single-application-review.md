# Повторная выкладка в один Coolify Application

Одноразовый hosted fixture использует один UUID Application для A → B → A.
Соседний Application нужен только для отрицательной проверки.
Setup-токен отзывается до запуска получателя. Два оставшихся токена
ограничены одним Application: read/deploy для webhook и read/write для
приватного PATCH Git pin. Read/write — минимальная доступная гранулярность
штатного API для этой операции; она шире права на одно поле.

Контроллер проверяет старый pin под локальным flock перед записью.
Lock удерживается через PATCH, read-back pin, webhook, finished и
наблюдение Docker/HTTP. После наблюдения pin перечитывается.
Отдельный stale expected pin отклоняется до PATCH. Это compare-before-write
под общим lock контроллера, а не серверный атомарный CAS API Coolify.
Запись pin вне этого контроллера в fixture отсутствует.

Для штатных jobs, меняющих одну пару Base/Visual, нужна одна concurrency
group на общий target/lane, например `coolify-base-visual-test`, с
`cancel-in-progress: false`. Её имя должно совпадать для всех путей,
которые меняют эту цель. Сериализация на GitHub не блокирует ручной PATCH
или writer из другого репозитория. При двух dispatch по одной группе
runner имеют отдельные Coolify, поэтому проверяется только очередь Actions.
Публичный ingress и доступ к существующим средам в эксперимент не входят.

Receipts и аттестации GitHub синтетические. Оба image ID, HTTP и
закреплённая Git revision наблюдаются в реальном Docker/Coolify.

По умолчанию группа хранит только один pending run. Если нужно сохранить
все ожидающие заявки, отдельно оценить `queue: max`; этот режим в fixture
не проверялся. [Документация GitHub Actions](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency).

Оба запуска на `6fc8826d1283a456cf24a73e341d80fa662135c5` прошли.
[Первый job](https://github.com/Bonzar/craft/actions/runs/47669942447/job/146146477145)
показал один UUID во всех трёх фазах, scoped PATCH 200 на своём ресурсе,
404 на GET/PATCH соседнего ресурса, 403 на PATCH с deploy credential.
Обе пары получили ожидаемые image IDs и по два HTTP 200, а replay A
подтвердил исходные image IDs. Синтетические проекты очищены.
[Второй job](https://github.com/Bonzar/craft/actions/runs/47669945406/job/146147547233)
был pending, пока первый работал, затем прошёл тот же smoke на своём
одноразовом экземпляре.
