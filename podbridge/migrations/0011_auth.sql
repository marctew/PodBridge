-- The login (Design Uniformity APP-STANDARD 4): the password as a hash, and a generation that every
-- signed-in session carries, so changing the password signs the other sessions out. sso_subs is the
-- Pocket ID subjects linked to PodBridge's one owner (APP-STANDARD 14), a JSON list. One row.
-- APP_PASSWORD from the env file seeds the hash on the first start after this (auth.bootstrap).

CREATE TABLE auth (
    id             INTEGER PRIMARY KEY CHECK (id = 1),
    password_hash  TEXT,
    gen            INTEGER NOT NULL DEFAULT 0,
    sso_subs       TEXT NOT NULL DEFAULT '[]',
    changed_at     TEXT
);
INSERT INTO auth (id) VALUES (1);
