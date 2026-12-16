-- ClickHouse: хранилище dwh, сырые таблицы и витрины
-- Источник описаний и правил: clickhouse/01_хранилище_и_витрины.md

CREATE DATABASE IF NOT EXISTS dwh;

-- Сырые таблицы. Заполняются задачами загрузки из Kafka,
-- правятся только перезаливкой за период.
-- Дедупликация по event_id происходит при фоновых мерджах,
-- поэтому чтения обязаны дедуплицировать: GROUP BY event_id или FINAL.
-- TTL 90 дней это удаление истёкших строк при фоновых мерджах,
-- а не архивация: архив в S3 делает задача archive_events из Kafka,
-- пока жив retention топика.

CREATE TABLE dwh.orders_raw
(
    event_id    String,            -- uuid события
    order_id    UInt64,
    customer_id UInt64,
    -- переход статуса: created, paid, assembled, shipped, delivered,
    -- cancelled, returned
    event_type  String,
    -- итог заказа целиком (с доставкой и скидками); выручка витрин
    -- по нему не считается, только по позициям
    amount      Decimal(10, 2),
    -- снапшот позиций заказа на момент события: товар, размер,
    -- количество, цена на момент покупки (копия из order_items);
    -- есть у всех событий, включая cancelled — источник разбивки
    -- витрины продаж по товарам без чтения операционной базы
    items       Array(Tuple(product_id UInt32, size_id UInt64, quantity UInt16, price Decimal(10, 2))),
    occurred_at DateTime           -- время события, не время загрузки
)
ENGINE = ReplacingMergeTree
PARTITION BY toDate(occurred_at)
ORDER BY event_id
TTL toDate(occurred_at) + INTERVAL 90 DAY;

CREATE TABLE dwh.events_raw
(
    event_id     String,           -- uuid события
    user_id      UInt64,
    session_id   String,
    -- product_view, search, add_to_cart
    event_type   String,
    product_id   UInt32,
    search_query String,
    occurred_at  DateTime
)
ENGINE = ReplacingMergeTree
PARTITION BY toDate(occurred_at)
ORDER BY event_id
TTL toDate(occurred_at) + INTERVAL 90 DAY;

-- Витрины. Пересчитываются DAG-ами из сырых таблиц.

-- Продажи по дням и товарам. Продажа это событие paid по occurred_at.
-- Отмены (cancelled оплаченных заказов) и возвраты (returned) пишутся
-- в партицию дня отмены/возврата положительными значениями в
-- cancelled_*, день продажи не переписывается.
-- Нетто считается в запросе: orders_cnt - cancelled_cnt,
-- revenue - cancelled_revenue.
-- Пересчёт: REPLACE PARTITION двух последних партиций (вчера и сегодня),
-- задача load_sales_mart.
CREATE TABLE dwh.sales
(
    date                 Date,
    product_id           UInt32,
    orders_cnt           UInt32,
    items_cnt            UInt32,
    revenue              Decimal(12, 2),
    cancelled_cnt        UInt32,
    cancelled_items_cnt  UInt32,
    cancelled_revenue    Decimal(12, 2)
)
ENGINE = SummingMergeTree
PARTITION BY date
ORDER BY (date, product_id);

-- Активность по карточкам. Пересчёт: REPLACE PARTITION двух последних
-- партиций, задача load_product_views_mart.
CREATE TABLE dwh.product_views
(
    date           Date,
    product_id     UInt32,
    views          UInt64,
    add_to_cart_cnt UInt64
)
ENGINE = SummingMergeTree
PARTITION BY date
ORDER BY (date, product_id);

-- Снимок остатков на каждый день. Заполняется load_stock_snapshot
-- из PostgreSQL (product_sizes), копия уходит в S3 как csv.
CREATE TABLE dwh.stock_daily
(
    date       Date,
    product_id UInt32,
    size       Decimal(4, 1),      -- 35.0-47.0 с шагом 0.5
    stock      Int32
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(date)
ORDER BY (date, product_id, size);
