# QAHelper

Генератор QA-тест-кейсов с отправкой в Slack.

Веб-приложение из двух экранов: генератор кейсов (`/`) и рабочее место
(`/app`), где сохранённые наборы уходят в каналы Slack по регионам.
Screenshot'ы кейсов прикрепляются к сообщению, ответы из тредов подтягиваются
обратно (SSE).

- Backend: FastAPI + uvicorn, PostgreSQL 16 (единственная поддерживаемая БД).
- Frontend: ES-модули в `static-src/`, собранный бандл лежит в `app/static/`.
- Схема БД: создаётся и обновляется автоматически при старте (версия 13).

---

## Требования

| Компонент | Версия | Зачем |
|---|---|---|
| Python | 3.11+ (разработано на 3.11) | backend |
| PostgreSQL | 16 | единственная поддерживаемая БД |
| Node.js | 22 (только для разработки фронтенда) | сборка `app/static/generator.js`, тесты |
| Docker | опционально | запуск через `docker compose` |

`QAHELPER_DATABASE_URL` **обязателен**: без него приложение отказывается стартовать.

---

## Быстрый старт (локально)

```sh
git clone https://github.com/KaramazovBrothers/qa-testcase-slack-integration.git
cd qa-testcase-slack-integration

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# База данных
createdb qahelper
export QAHELPER_DATABASE_URL=postgresql:///qahelper

# Конфигурация Slack (необязательно, если Slack не нужен)
cp .env.example .env
$EDITOR .env

# Запуск
uvicorn app.main:app --workers 1 --host 127.0.0.1 --port 8000
```

Открыть <http://127.0.0.1:8000>.

> **`--workers 1` обязателен.** Поток ответов Slack (SSE) держит подписчиков в
> памяти процесса; второй worker молча потеряет живые ответы для половины
> вкладок. Это же ограничение записано в `docker-compose.yml`.

Схема БД создаётся при первом старте, ничего применять вручную не нужно.

Проверка готовности: `GET /` отвечает `200` только когда схема готова.

---

## Переменные окружения

Все значения — в `.env` (файл в `.gitignore`). Образец: `.env.example`.

| Переменная | Обязательна | Назначение |
|---|---|---|
| `QAHELPER_DATABASE_URL` | **да** | строка подключения PostgreSQL |
| `QAHELPER_TEST_DATABASE_URL` | для тестов | отдельная БД; каждый тест получает свою схему |
| `SLACK_CLIENT_ID` | для Slack | OAuth-приложение Slack |
| `SLACK_CLIENT_SECRET` | для Slack | секрет приложения |
| `SLACK_REDIRECT_URI` | для Slack | `<хост>/slack/oauth/callback` |
| `SLACK_SIGNING_SECRET` | для `/slack/events` | проверка подписи; без него все события → 401 |
| `QAHELPER_ACCESS_MODE` | нет | `proxy` — за корпоративным SSO-прокси |
| `QAHELPER_IDENTITY_HEADER` | при `proxy` | заголовок с email пользователя |
| `QAHELPER_WEBVIEW_CHANNEL` | нет | канал для запросов сборки WebView |

Slack-каналы и упоминания здесь **не** настраиваются — они в `config/slack_routes.json`
(см. `config/README.md`).

---

## Slack

1. Создать приложение на <https://api.slack.com/apps>.
2. Basic Information → App Credentials → скопировать `Client ID`, `Client Secret`,
   `Signing Secret` в `.env`.
3. OAuth & Permissions → Redirect URL: `<публичный адрес>/slack/oauth/callback`.
4. Scope'ы пользовательского токена: отправка сообщений, загрузка файлов,
   чтение истории тредов, `users:read`.
5. Заполнить `config/slack_routes.json` — по региону `channel_id` и `user_ids`.
   Файл уже в репозитории; значения правятся на месте.
6. Открыть `/slack/oauth/start` и авторизоваться.
7. Events API (если нужны ответы из тредов): Request URL `<адрес>/slack/events`,
   подписка на `message.channels`.

### Кого тегать в регионе

Справочник людей региона (таблица `slack_people`) — это подсказка, кого обычно
просят провести тест. Панель «Люди для тегов в Slack» показывает его как список
кнопок под полями ввода:

- клик по имени добавляет человека в **текущую задачу**;
- «Взять всех из региона» заполняет список всеми людьми региона сразу;
- «Добавить человека» — ручной ввод по ссылке на профиль, member ID или логину;
  введённое имя предлагается сохранить в справочник региона.

Сама отправка по-прежнему использует только явно добавленных людей: справочник
ничего не тегает автоматически.

Кроме пользователей (`U…`) в справочник можно положить группу Slack
(`<!subteam^S…>`) — тогда тег выделит всю группу, как `@group-name`. Формат
`format_mentions` пропускает такие значения без изменений.

---

## Docker

Демо/pilot (приложение + локальная PostgreSQL):

```sh
cp .env.example .env
docker compose up -d          # app + db
```

Production (внешняя управляемая PostgreSQL):

```sh
docker compose --profile app up -d app
```

В обоих случаях `QAHELPER_DATABASE_URL` берётся из `.env`. Порт публикуется
только на `127.0.0.1:8000` — снаружи ожидается reverse proxy.

---

## Проверки

```sh
sh scripts/check.sh
```

Скрипт повторяет то же, что CI:

1. валидация графа модулей фронтенда;
2. собранный бандл совпадает с исходниками;
3. Python-тесты на PostgreSQL;
4. unit-тесты фронтенда (`node --test`);
5. импорт каждого исходного модуля.

Отдельно:

```sh
npm test                                         # только фронтенд
QAHELPER_TEST_DATABASE_URL=postgresql:///qahelper_test \
  .venv/bin/python -m unittest discover -s tests  # только Python
```

### Тесты и БД

Тесты работают на настоящем PostgreSQL. Каждый тест создаёт собственную схему
и удаляет её после себя, поэтому базу `qahelper_test` нужно создать один раз:

```sh
createdb qahelper_test
```

---

## Структура

```
app/          backend: FastAPI, storage (psycopg), Slack, генерация
  static/     собранный фронтенд (коммитится)
static-src/   исходники фронтенда (ES-модули)
config/       slack_routes.json — регион → канал; README с описанием
scripts/      check.sh, сборка статики, git-hooks
tests/        unittest + node --test
```

Фронтенд после правок в `static-src/` пересобирается:

```sh
python3 scripts/build_static.py          # собрать
python3 scripts/build_static.py --check  # проверить, что бандл актуален
```

`app/static/workspace.js` собирается **вручную** и `build_static.py` его не
перезаписывает.

---

## Git-hooks

В репозитории лежат локальные хуки (`.githooks/`):

- `pre-commit` — `gitleaks` по индексированным изменениям;
- `pre-push` — запрет удаления ветки и force-push (non-fast-forward). Адресат
  push не ограничивается: и личный, и корпоративный репозиторий выбирает владелец.

Включить один раз после клонирования:

```sh
git config --local core.hooksPath .githooks
```

Нужен `gitleaks` (`brew install gitleaks`).

---

## Лицензия

Внутренний проект.
