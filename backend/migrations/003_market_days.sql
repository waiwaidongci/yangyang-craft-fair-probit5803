CREATE TABLE market_days (
    id uuid PRIMARY KEY,
    name text NOT NULL UNIQUE,
    config jsonb NOT NULL,
    config_sha256 char(64) NOT NULL,
    state jsonb NOT NULL,
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (jsonb_typeof(config) = 'object'),
    CHECK (jsonb_typeof(state) = 'object')
);

CREATE TABLE market_events (
    market_day_id uuid NOT NULL REFERENCES market_days(id),
    seq integer NOT NULL CHECK (seq >= 1),
    kind text NOT NULL CHECK (kind IN ('confirmation', 'shift_start')),
    payload jsonb NOT NULL,
    idempotency_key text,
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (market_day_id, seq),
    UNIQUE (market_day_id, idempotency_key)
);

CREATE INDEX market_days_recent ON market_days (created_at DESC, id DESC);
