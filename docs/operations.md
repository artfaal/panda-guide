# Эксплуатация Panda

Код сервиса — [backend/server.py](../backend/server.py), начальные рецепты — [backend/seed.json](../backend/seed.json). Сервис создаёт новую БД SQLite и загружает seed один раз. Существующая БД переживает перезапуск и повторный деплой. Ранее сохранённые семейные правки и история хранятся в ней; Git хранит исходники и историю кода.

## Конфигурация

| Переменная | Назначение |
| --- | --- |
| `PANDA_DB` | Файл SQLite в непубличном доступном для записи каталоге; в контейнере `/data/panda.sqlite3`. |
| `PANDA_SITE` | Каталог HTML-шаблона и ресурсов; в контейнере `/app/site`. |
| `PANDA_HOST`, `PANDA_PORT` | Адрес прослушивания: локально `127.0.0.1:8791`, в контейнере `0.0.0.0:8080`. |

Локальный запуск и зависимости описаны в [README](../README.md#локальный-запуск). Команды ниже выполняются из корня проекта тем же Python:

```sh
PANDA_PY=/tmp/panda-guide-venv/bin/python
PANDA_DATA=/tmp/panda-guide-data
```

При работе с сервером указывайте его каталог данных и Python внутри контейнера. Значения примеров относятся к локальной БД и не переключают опубликованный сервис.

## Контракт публикации

Канонические файлы настройки — [Compose](../deploy/compose.yaml) и [маршруты nginx](../deploy/nginx-panda.conf). Локально Compose использует `../backend` и `../site`, а свой `./data` подключает на запись. Путь сайта переопределяется через `PANDA_SITE_HOST`. Каталог данных должен быть доступен UID/GID `1001:1001`; код и сайт подключены только для чтения.

На Ukko (`ssh ukko.artfaal.ru`) код и Compose находятся в `/var/docker/compose/panda-guide/backend/` и `/var/docker/compose/panda-guide/deploy/compose.yaml`. Файл `deploy/.env` задаёт `PANDA_SITE_HOST=/var/docker/compose/pub/data/panda`: контейнер читает существующий публичный каталог сайта без второй копии или симлинка. SQLite и резервные копии находятся в `/var/docker/compose/panda-guide/deploy/data/`, вне публикуемого каталога.

Проект Compose называется `panda-guide`, чтобы не пересекаться с другими каталогами `deploy/` на хосте. Контейнер `panda-api` работает в существующей Docker-сети `caddy` без опубликованного порта. nginx передаёт ему только `/panda/`, `/panda/index.html` и `/panda/api/`; прочие ресурсы Panda остаются в статическом каталоге. Docker DNS повторно разрешает адрес upstream после перезапуска. Ошибка API возвращается читателю, без подмены страницы старым статическим HTML.

При изменении кода сервиса выполняйте из каталога `deploy/` команду `docker compose up -d --build --force-recreate panda-api`: код подключён как bind mount, поэтому одной пересборки образа недостаточно для перезапуска Python.

Перед заменой кода или маршрутов сохраните прежний сайт, nginx-конфиг и согласованный снимок БД. Проверяйте новую конфигурацию nginx до reload. При single-file bind mount сохраняйте существующий inode или пересоздавайте контейнер, если файл заменён. Откат кода и маршрутов не должен удалять данные.

## Резервная копия БД

Административная команда использует SQLite Backup API и создаёт согласованный снимок без остановки сервиса. Целевой файл должен быть новым: команда откажется перезаписать существующую копию. Родительский каталог создайте заранее.

```sh
mkdir -p "$PANDA_DATA/backups"
"$PANDA_PY" backend/server.py --db "$PANDA_DATA/panda.sqlite3" \
  backup "$PANDA_DATA/backups/panda-before-change.sqlite3"
```

Для опубликованного контейнера та же команда выполняется из `/var/docker/compose/panda-guide/deploy/`:

```sh
docker compose exec -T panda-api mkdir -p /data/backups
docker compose exec -T panda-api python server.py --db /data/panda.sqlite3 \
  backup /data/backups/panda-before-change.sqlite3
```

Каталог `data/backups` должен сохранять права записи для UID/GID `1001:1001`.

Не копируйте только файл открытой БД обычной файловой командой: такой способ не заменяет согласованный backup, особенно при наличии WAL. Резервные копии не публикуются и не коммитятся.

## Восстановление всей БД

Сначала создайте отдельную восстановленную БД:

```sh
"$PANDA_PY" backend/server.py restore-backup \
  "$PANDA_DATA/backups/panda-before-change.sqlite3" \
  "$PANDA_DATA/panda-restored.sqlite3"
```

Команда не меняет рабочую БД и не перезаписывает целевой файл. Она проверяет целостность SQLite и девять фиксированных ID, затем назначает новый `store_epoch`. Рецепты, версии, время изменения и история сохраняются; смена поколения БД остаётся частью контракта восстановления.

Проверьте отдельную БД до переключения, например через `sqlite3`:

```sh
sqlite3 -readonly "$PANDA_DATA/panda-restored.sqlite3" \
  'PRAGMA integrity_check; SELECT id, title, version FROM recipes ORDER BY id;'
```

Для переключения остановите сервис, сохраните прежний каталог данных и укажите восстановленный файл в `PANDA_DB`. Затем запустите сервис и проверьте `/panda/`, GET одного рецепта и чтение из второго браузера. В Compose переменная задана явно: изменение окружения вызывающей оболочки её не заменяет. Возврат к прежнему файлу также выполняйте при остановленном сервисе; для восстановления из backup повторно используйте `restore-backup`, чтобы сменить поколение БД.

## Сохранённая история

Таблица `revisions` с ранее сохранёнными состояниями остаётся в БД и резервных копиях. Просмотреть её можно без изменения данных:

```sh
sqlite3 -readonly "$PANDA_DATA/panda.sqlite3" \
  "SELECT version, title, updated_at FROM revisions WHERE id='congee' ORDER BY version DESC;"
```

Команда восстановления одного рецепта удалена вместе с редактором. Для изучения прежнего состояния используйте отдельную БД, созданную через `restore-backup`.

## API только для чтения

Доступны девять ID: `congee`, `oatmeal`, `sushi`, `rice-pudding`, `brownie`, `druzhba`, `millet-porridge`, `buckwheat`, `pea-puree`. `other-grains` — справочный раздел.

GET `/panda/api/recipes/<id>` возвращает `title`, `body_markdown`, `body_html`, `version`, `store_epoch`, `updated_at` и `id`. PUT, POST, PATCH и DELETE на этот путь отвечают 405 с `Allow: GET` и не изменяют БД. Неизвестный ID возвращает 404; при недоступности сервиса — 503. Страница и API отвечают с `Cache-Control: no-store`. Настройка origin для запуска не требуется.

Markdown обрабатывается одинаково для SSR и API через `MarkdownIt('js-default', {'html': False})` с отключёнными изображениями; заголовки текста рецепта начинаются с уровня h4. HTML из сохранённых рецептов не исполняется, опасные схемы ссылок не активны. Название рецепта экранируется, ID остаётся неизменным.
