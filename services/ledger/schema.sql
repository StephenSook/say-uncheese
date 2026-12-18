CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY,
    card TEXT NOT NULL,
    replaces INTEGER UNIQUE REFERENCES versions(id),
    withdrawal_revision INTEGER,
    state TEXT NOT NULL CHECK(state IN
        ('render','collect','deliver','sent','superseded')),
    candidate BLOB,
    digest TEXT,
    release_check INTEGER,
    release_protocol TEXT CHECK (
        release_protocol IS NULL OR (release_check IS 1 AND state='sent')
    ),
    CHECK ((replaces IS NULL) = (withdrawal_revision IS NULL)),
    CHECK (release_check IS NULL OR (state='sent' AND release_check IN (0,1)))
);
-- The replacement row itself holds the pair. Do not keep a second copy.
CREATE INDEX IF NOT EXISTS withdrawal_batch ON versions(withdrawal_revision, replaces);
CREATE VIEW IF NOT EXISTS withdrawal_versions AS
    SELECT withdrawal_revision, replaces AS old_version_id, id AS replacement_version_id
    FROM versions WHERE replaces IS NOT NULL;

CREATE TABLE IF NOT EXISTS withdrawal_snapshots (
    withdrawal_revision INTEGER NOT NULL,
    version_id INTEGER NOT NULL REFERENCES versions(id),
    digest TEXT,
    PRIMARY KEY (withdrawal_revision, version_id)
);

CREATE TABLE IF NOT EXISTS failed_builds (
    version_id INTEGER PRIMARY KEY REFERENCES versions(id)
);

CREATE TABLE IF NOT EXISTS clean_recipes (
    card TEXT NOT NULL,
    asset TEXT NOT NULL,
    recipe TEXT NOT NULL,
    PRIMARY KEY(card, asset)
);

-- A live version is its own durable job. Advancing the stage replaces the
-- pending task atomically. A terminal version cannot have a pending task.
CREATE VIEW IF NOT EXISTS jobs AS
    SELECT id AS version, card, state AS stage, replaces
    FROM versions WHERE state IN ('render','collect','deliver');

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY,
    revision INTEGER NOT NULL,
    kind TEXT NOT NULL,
    asset TEXT,
    version INTEGER REFERENCES versions(id),
    CHECK ((asset IS NOT NULL AND version IS NULL AND kind IN ('grant','withdraw'))
        OR (asset IS NULL AND version IS NOT NULL AND kind IN
            ('queue','render','collect','authorize','supersede','send'))),
    UNIQUE(version, revision, kind)
);
CREATE UNIQUE INDEX IF NOT EXISTS consent_revision
    ON events(revision) WHERE asset IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS single_send ON events(version) WHERE kind='send';
CREATE TABLE IF NOT EXISTS releases (
    seq INTEGER PRIMARY KEY REFERENCES events(seq),
    released_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS asset_history ON events(asset, revision DESC);
CREATE VIEW IF NOT EXISTS current_consent AS
    SELECT asset, revision, kind FROM events AS e
    WHERE asset IS NOT NULL AND revision = (
        SELECT MAX(revision) FROM events WHERE asset = e.asset
    );

CREATE TABLE IF NOT EXISTS dependencies (
    version INTEGER NOT NULL REFERENCES versions(id),
    asset TEXT NOT NULL,
    grant_revision INTEGER NOT NULL,
    PRIMARY KEY(version, asset)
);
CREATE INDEX IF NOT EXISTS dependents ON dependencies(asset, version);

CREATE TABLE IF NOT EXISTS withdrawn_rules (
    asset_id TEXT NOT NULL,
    host TEXT NOT NULL,
    port INTEGER NOT NULL CHECK(port BETWEEN 1 AND 65535),
    method TEXT NOT NULL,
    path TEXT NOT NULL,
    binary TEXT NOT NULL,
    withdrawal_revision INTEGER NOT NULL,
    PRIMARY KEY (asset_id, host, port, method, path, binary)
);
