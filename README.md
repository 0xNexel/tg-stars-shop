# StarForge — Telegram Stars & Premium Shop (Mini App + Bot)

Готовый open-source магазин **Telegram Stars** и **Telegram Premium** с интерфейсом Telegram Mini App, ботом на **aiogram 3**, бэкендом на **FastAPI**, приёмом **CryptoBot (USDT)**, нативных **Telegram Stars**, реферальной системой, промокодами и админ-панелью.

## Возможности

- **Каталог Telegram Stars**: пресеты (50 / 100 / 250 / 500 / 1 000 / 2 500 / 5 000 / 10 000) и любое количество от `50` до `50 000` на любой `@username`
- **Telegram Premium**: подписки на 3, 6 и 12 месяцев с мгновенным расчётом цены в USDT и ориентировочной суммы в RUB
- **Три способа оплаты**: внутренний баланс, счёт **CryptoBot USDT** (mainnet / testnet) и нативные **Telegram Stars** в боте
- **Реферальная система**: deep-link `t.me/<bot>?start=ref_<id>`, защита от самореферала, автоматическое начисление процента с оплаченных заказов, атомарный вывод бонусов на основной баланс
- **Промокоды**: лимит использований, однократное применение на пользователя, атомарное резервирование при покупке
- **Админ-панель прямо в Mini App**:
  - сводка выручки, заказов и пользователей
  - выдача (`fulfill`) и отмена с автоматическим возвратом (`cancel & refund`) без двойных списаний/возвратов
  - редактирование цен за Star, Premium 3/6/12 мес, реферального процента и курса RUB
  - создание промокодов и корректировка баланса по `tg_id` или `@username`
- **Инлайн-уведомления в боте** с кнопками выдачи и возврата для админов

## Безопасность

- Проверка подписи Telegram WebApp `initData` через HMAC-SHA256 (`WebAppData`) с `hmac.compare_digest` и проверкой `auth_date`
- Проверка подписи входящих вебхуков **CryptoBot** по сырым байтам запроса (`HMAC_SHA256(SHA256(token), raw_body)`) в constant-time режиме
- Хранение денег строго в целых **micro-USDT** (`1 USDT = 1_000_000 micro-USDT`), никаких ошибок `float`
- Атомарные транзакции SQLite (`BEGIN IMMEDIATE`) и идемпотентные обновления статусов инвойсов/заказов/промокодов (защита от двойных продаж, повторных вебхуков и двойных возвратов)
- Owner-scoped чтение заказов (`404` при попытке доступа к чужому заказу), жёсткий RBAC на `/api/admin/*` (`403`)
- Чистый DOM-рендеринг (`createElement` + `textContent`), строгий CSP без `'unsafe-inline'`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`, `Cache-Control: no-store` на `/api/*`
- `ALLOW_DEMO_MODE=0` по умолчанию (включайте только локально для предпросмотра UI без Telegram)

## Быстрый запуск (Docker)

```bash
git clone https://github.com/0xNexel/tg-stars-shop.git
cd tg-stars-shop
cp .env.example .env
# заполните BOT_TOKEN, ADMIN_IDS, CRYPTO_PAY_TOKEN и WEBAPP_URL
docker compose up --build -d
```

## Локальный запуск и тесты

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# Запуск тестов (15+ проверок безопасности, гонок и бизнес-логики)
pytest -v

# Предпросмотр интерфейса в демо-режиме (только локально)
ALLOW_DEMO_MODE=1 DB_PATH=demo.db python -m app.main
# Откройте http://127.0.0.1:8088
```

## Структура проекта

```text
app/
├── api.py             # FastAPI маршруты, auth, RBAC, webhook, security headers
├── bot.py             # aiogram 3 бот, deep-link рефералы, Stars payment, админ-кнопки
├── config.py          # Конфигурация из окружения (fail-closed)
├── database.py        # Схема SQLite (WAL, foreign keys, micro-USDT)
├── main.py            # Запуск FastAPI + aiogram polling в одном event loop
├── schemas.py         # Pydantic v2 схемы (extra="forbid")
├── security.py        # Проверка initData и подписи CryptoBot
└── services/
    ├── cryptobot.py   # Асинхронный клиент Crypto Pay API
    └── shop.py        # Атомарная бизнес-логика заказов, промо, рефералки и админки
frontend/
├── index.html
├── styles.css
└── app.js             # Чистый JS без фреймворков и innerHTML
tests/
└── test_shop.py       # Тесты безопасности, идемпотентности и API
```

## Разработка на заказ

Нужен Telegram-бот, Mini App, магазин с крипто-/Stars-оплатой, парсер или FastAPI-бэкенд под ключ? Пишите в ЛС на форуме (**Cerber**).
