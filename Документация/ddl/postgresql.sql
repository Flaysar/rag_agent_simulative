-- PostgreSQL: операционная база онлайн-магазина обуви
-- Источник описаний и комментариев: postgresql/01_описание_базы.md

CREATE TABLE users (
    user_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email       VARCHAR(255) NOT NULL UNIQUE,
    phone       VARCHAR(20),
    full_name   VARCHAR(200),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE addresses (
    address_id  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id     BIGINT NOT NULL REFERENCES users (user_id),
    city        VARCHAR(100),
    street      VARCHAR(200),
    building    VARCHAR(20),
    apartment   VARCHAR(20),
    is_default  BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE products (
    product_id  BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sku         VARCHAR(50) NOT NULL UNIQUE,
    name        VARCHAR(255) NOT NULL,
    brand       VARCHAR(100),
    category    VARCHAR(50),
    -- текущая цена; историческая цена продажи хранится в order_items
    price       NUMERIC(10,2) NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE product_sizes (
    size_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    product_id  BIGINT NOT NULL REFERENCES products (product_id),
    -- размерный ряд 35.0-47.0 с шагом 0.5
    size        NUMERIC(4,1) NOT NULL,
    -- остаток списывается при оформлении заказа (created) — резерв
    -- на 5 минут оплаты; возвращается при отмене из created, paid
    -- или assembled и при приёмке годного возврата (returned)
    stock       INT NOT NULL DEFAULT 0,
    UNIQUE (product_id, size)
);

CREATE TABLE orders (
    order_id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id   BIGINT NOT NULL REFERENCES users (user_id),
    address_id    BIGINT NOT NULL REFERENCES addresses (address_id),
    -- created -> paid -> assembled -> shipped -> delivered
    -- cancelled: из created, paid или assembled (из assembled только
    --   оператор после разборки коробки); из shipped отмены нет
    -- returned: из shipped (невыкуп) или delivered (возврат клиентом),
    --   по факту приёмки товара на складе
    -- при отмене и приёмке годного возврата остатки возвращаются
    -- в product_sizes в той же транзакции
    status        VARCHAR(20) NOT NULL DEFAULT 'created',
    total_amount  NUMERIC(10,2) NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE order_items (
    order_item_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id      BIGINT NOT NULL REFERENCES orders (order_id),
    size_id       BIGINT NOT NULL REFERENCES product_sizes (size_id),
    quantity      INT NOT NULL,
    -- цена на момент покупки, копируется из products при оформлении
    price         NUMERIC(10,2) NOT NULL
);

CREATE TABLE payments (
    payment_id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id            BIGINT NOT NULL REFERENCES orders (order_id),
    provider_payment_id VARCHAR(100),
    -- pending, succeeded, failed, refunded
    status              VARCHAR(20) NOT NULL DEFAULT 'pending',
    amount              NUMERIC(10,2) NOT NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    paid_at             TIMESTAMPTZ
);

-- коллбэк ищет платёж по provider_payment_id: уникальность гарантирует
-- однозначную выборку; NULL допускается (до ответа провайдера id нет)
CREATE UNIQUE INDEX payments_provider_payment_id_idx
    ON payments (provider_payment_id);

-- один активный платёж на заказ: двойная оплата одного заказа исключена;
-- failed-платежей может быть несколько — это штатная история попыток
CREATE UNIQUE INDEX payments_active_order_idx
    ON payments (order_id) WHERE status IN ('pending', 'succeeded');

-- горячие выборки воркеров: warehouse-worker опрашивает paid каждые
-- 10 секунд, order-expirer ищет created старше 5 минут;
-- частичный индекс покрывает обоих, не раздуваясь на историю заказов
CREATE INDEX orders_active_status_idx ON orders (status, created_at)
    WHERE status IN ('created', 'paid');

-- события заказов к публикации: пишется в одной транзакции со сменой
-- статуса заказа, поэтому база и orders_topic не могут разъехаться
CREATE TABLE outbox (
    event_id      UUID PRIMARY KEY,
    order_id      BIGINT NOT NULL REFERENCES orders (order_id),
    -- переход статуса: created, paid, assembled, shipped, delivered,
    -- cancelled, returned
    event_type    VARCHAR(20) NOT NULL,
    -- тело события для Kafka, включая снапшот позиций заказа
    -- (product_id, size_id, quantity, price из order_items) — витрина
    -- продаж по товарам в ClickHouse строится из событий, без чтения
    -- операционной базы
    payload       JSONB NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- NULL, пока событие не опубликовано outbox-ретранслятором;
    -- опубликованные строки хранятся 30 дней, потом удаляет задача очистки
    published_at  TIMESTAMPTZ
);

-- ретранслятор читает неопубликованные события в порядке создания
CREATE INDEX outbox_unpublished_idx ON outbox (created_at) WHERE published_at IS NULL;
