"""Base PostgreSQL schema (v13), upgraded to v14 by thread_migration.

The database is created from this snapshot: one set of statements that create
the tables, rules and the schema version row.
"""

from __future__ import annotations


def user_version(db) -> int:
    return db.execute("SELECT version FROM schema_version").fetchone()["version"]


def _safe(sql: str) -> str:
    return sql


# --- In-place upgrades for databases created before a schema change -----------
# `initialize()` runs these on every start; each block is idempotent and only
# touches the column it names, so live data survives a type change.

UPGRADE_ACCOUNT_IDS = """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_name = 'test_accounts'
                 AND column_name = 'id' AND data_type <> 'integer') THEN
        -- The owner-scope trigger compares ids as text; drop it and the link
        -- trigger plus the foreign key, then restore everything below.
        DROP TRIGGER IF EXISTS case_account_region_insert ON test_cases;
        DROP TRIGGER IF EXISTS case_account_region_update ON test_cases;
        ALTER TABLE test_cases DROP CONSTRAINT IF EXISTS test_cases_test_account_id_fkey;
        -- Older rows carry browser-generated UUIDs. They are renumbered in
        -- creation order and every case reference follows the same mapping.
        CREATE TEMPORARY TABLE account_id_map ON COMMIT DROP AS
            SELECT id AS old_id, row_number() OVER (ORDER BY region, name, id)::integer AS new_id
            FROM test_accounts;
        UPDATE test_cases c SET test_account_id = m.new_id::text
            FROM account_id_map m WHERE c.test_account_id = m.old_id;
        UPDATE test_accounts a SET id = m.new_id::text
            FROM account_id_map m WHERE a.id = m.old_id;
        ALTER TABLE test_accounts ALTER COLUMN id TYPE integer USING id::integer;
        ALTER TABLE test_cases ALTER COLUMN test_account_id TYPE integer
            USING nullif(test_account_id, '')::integer;
        -- A SERIAL column keeps an owned sequence; a converted TEXT column does
        -- not, so create it explicitly and let the column draw its numbers.
        IF pg_get_serial_sequence('test_accounts', 'id') IS NULL THEN
            CREATE SEQUENCE test_accounts_id_seq OWNED BY test_accounts.id;
            PERFORM setval('test_accounts_id_seq',
                           coalesce((SELECT max(id) FROM test_accounts), 1));
        END IF;
        ALTER TABLE test_accounts ALTER COLUMN id
            SET DEFAULT nextval(pg_get_serial_sequence('test_accounts', 'id'));
        ALTER TABLE test_cases
            ADD CONSTRAINT test_cases_test_account_id_fkey
            FOREIGN KEY (test_account_id) REFERENCES test_accounts(id) ON DELETE SET NULL;
    END IF;
END $$;
"""

UPGRADE_DROP_PEOPLE_TEAM_ID = """
-- `slack_people.team_id` was copied from `users.info` but never read: the
-- directory only needs the member id, its display name and the region.
-- Databases created before this change still carry the column.
ALTER TABLE slack_people DROP COLUMN IF EXISTS team_id;
"""

# Replies arrive through the Events API (`POST /slack/events`), so no app-level
# token and no outbound socket are needed. A database created while Socket Mode
# existed still carries those columns; they are dropped here and never read.
UPGRADE_DROP_SOCKET_MODE = """
ALTER TABLE users DROP COLUMN IF EXISTS slack_app_token;
ALTER TABLE users DROP COLUMN IF EXISTS slack_app_token_at;
"""

UPGRADE_REPLY_OWNERSHIP = """
ALTER TABLE slack_sends ADD COLUMN IF NOT EXISTS team_id TEXT;
UPDATE slack_sends s SET team_id=u.slack_team_id FROM users u
WHERE s.owner_user_id=u.id AND s.team_id IS NULL AND u.slack_team_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS sends_team_thread ON slack_sends(team_id,channel,thread_ts);
ALTER TABLE slack_stream_events ADD COLUMN IF NOT EXISTS owner_user_id INTEGER REFERENCES users(id);
UPDATE slack_stream_events e SET owner_user_id=s.owner_user_id FROM slack_sends s
WHERE e.owner_user_id IS NULL AND s.id::text=(e.payload::jsonb->>'send_id');
CREATE INDEX IF NOT EXISTS stream_events_owner_id ON slack_stream_events(owner_user_id,id);
"""

UPGRADE_REPLY_ATTACHMENTS = """
-- A reply may carry pictures or video shared from Slack. The kind of file is
-- kept on the reply so the UI can show "изображение"/"видео" without holding
-- the file itself. Databases created before this change lack the column.
ALTER TABLE slack_replies ADD COLUMN IF NOT EXISTS attachments TEXT NOT NULL DEFAULT '[]';
"""

POSTGRES_UPGRADES = (UPGRADE_REPLY_OWNERSHIP, UPGRADE_ACCOUNT_IDS, UPGRADE_DROP_PEOPLE_TEAM_ID, UPGRADE_DROP_SOCKET_MODE, UPGRADE_REPLY_ATTACHMENTS)

CREATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    version INTEGER NOT NULL
);
INSERT INTO schema_version(id, version) VALUES (1, 13) ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    auth_provider TEXT NOT NULL,
    auth_subject TEXT NOT NULL,
    display_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    slack_token TEXT,
    slack_user_id TEXT,
    slack_team_id TEXT,
    slack_scopes TEXT,
    slack_token_issued_at TEXT,
    UNIQUE (auth_provider, auth_subject)
);

-- Reserved local identity used when no SSO proxy identifies the person.
INSERT INTO users(id, auth_provider, auth_subject, display_name, created_at, updated_at)
VALUES (1, 'local', 'local-qa', 'Local QA', '', '')
ON CONFLICT (id) DO NOTHING;
SELECT setval(pg_get_serial_sequence('users', 'id'), GREATEST(1, (SELECT max(id) FROM users)), true);

CREATE TABLE IF NOT EXISTS tasks (
    id SERIAL PRIMARY KEY,
    owner_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    jira_id TEXT,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    settings TEXT NOT NULL DEFAULT '{}',
    region TEXT,
    client_key TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    UNIQUE (owner_user_id, jira_id),
    UNIQUE (owner_user_id, client_key)
);
CREATE INDEX IF NOT EXISTS tasks_owner_updated ON tasks(owner_user_id, updated_at DESC);
-- A Jira ID is compared case-insensitively, as the SQLite build did.
CREATE UNIQUE INDEX IF NOT EXISTS tasks_owner_jira_ci
    ON tasks(owner_user_id, lower(jira_id));
CREATE INDEX IF NOT EXISTS tasks_owner_status ON tasks(owner_user_id, status, updated_at DESC);

CREATE TABLE IF NOT EXISTS case_sets (
    id SERIAL PRIMARY KEY,
    task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    settings TEXT NOT NULL,
    region TEXT NOT NULL,
    operation TEXT NOT NULL,
    mention_users TEXT,
    generation_key TEXT
);
CREATE INDEX IF NOT EXISTS sets_task ON case_sets(task_id);
CREATE UNIQUE INDEX IF NOT EXISTS one_set_per_task ON case_sets(task_id);
CREATE UNIQUE INDEX IF NOT EXISTS set_generation ON case_sets(task_id, generation_key);

CREATE TABLE IF NOT EXISTS test_accounts (
    id SERIAL PRIMARY KEY,
    owner_user_id INTEGER NOT NULL REFERENCES users(id),
    region TEXT NOT NULL,
    name TEXT NOT NULL,
    account_id TEXT NOT NULL,
    login TEXT NOT NULL,
    password TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('main','usd'))
);
CREATE INDEX IF NOT EXISTS accounts_owner_region ON test_accounts(owner_user_id, region);

CREATE TABLE IF NOT EXISTS case_images (
    id SERIAL PRIMARY KEY,
    owner_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    set_id INTEGER REFERENCES case_sets(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    media_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    content BYTEA NOT NULL,
    is_default INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS case_images_default ON case_images(set_id) WHERE is_default = 1;
CREATE INDEX IF NOT EXISTS case_images_owner ON case_images(owner_user_id);

CREATE TABLE IF NOT EXISTS test_cases (
    id SERIAL PRIMARY KEY,
    set_id INTEGER NOT NULL REFERENCES case_sets(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    comment TEXT NOT NULL DEFAULT '',
    request_text TEXT,
    status TEXT NOT NULL DEFAULT 'Not tested'
        CHECK (status IN ('Not tested','Passed','Failed','Blocked','Skipped')),
    qa_comment TEXT NOT NULL DEFAULT '',
    bug_links TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL,
    test_account_id INTEGER REFERENCES test_accounts(id) ON DELETE SET NULL,
    client_key TEXT,
    image_id INTEGER REFERENCES case_images(id) ON DELETE RESTRICT,
    UNIQUE (set_id, position)
);
CREATE INDEX IF NOT EXISTS cases_set ON test_cases(set_id);
CREATE UNIQUE INDEX IF NOT EXISTS case_client_key ON test_cases(set_id, client_key);

CREATE TABLE IF NOT EXISTS slack_sends (
    id SERIAL PRIMARY KEY,
    owner_user_id INTEGER NOT NULL DEFAULT 1 REFERENCES users(id) ON DELETE RESTRICT,
    channel TEXT NOT NULL,
    ts TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    permalink TEXT,
    permalink_error TEXT,
    permalink_checked_at TEXT,
    thread_ts TEXT,
    own_ts TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS slack_sends_owner ON slack_sends(owner_user_id);
CREATE INDEX IF NOT EXISTS sends_thread ON slack_sends(channel, thread_ts);

CREATE TABLE IF NOT EXISTS slack_send_cases (
    send_id INTEGER NOT NULL REFERENCES slack_sends(id) ON DELETE CASCADE,
    case_id INTEGER NOT NULL REFERENCES test_cases(id) ON DELETE CASCADE,
    PRIMARY KEY (send_id, case_id)
);
CREATE INDEX IF NOT EXISTS slack_send_cases_case ON slack_send_cases(case_id);

CREATE TABLE IF NOT EXISTS slack_replies (
    id SERIAL PRIMARY KEY,
    send_id INTEGER NOT NULL REFERENCES slack_sends(id) ON DELETE CASCADE,
    event_id TEXT,
    channel TEXT NOT NULL,
    thread_ts TEXT NOT NULL,
    ts TEXT NOT NULL,
    author_id TEXT,
    author_name TEXT,
    text TEXT NOT NULL DEFAULT '',
    attachments TEXT NOT NULL DEFAULT '[]',
    received_at TEXT NOT NULL,
    UNIQUE (send_id, ts)
);
CREATE INDEX IF NOT EXISTS replies_send ON slack_replies(send_id);
CREATE INDEX IF NOT EXISTS replies_thread ON slack_replies(channel, thread_ts);

CREATE TABLE IF NOT EXISTS slack_reply_reads (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    reply_id INTEGER NOT NULL REFERENCES slack_replies(id) ON DELETE CASCADE,
    read_at TEXT NOT NULL,
    PRIMARY KEY (user_id, reply_id)
);

CREATE TABLE IF NOT EXISTS slack_events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    received_at TEXT NOT NULL,
    outcome TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS slack_stream_events (
    id SERIAL PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS stream_events_created ON slack_stream_events(created_at);

CREATE TABLE IF NOT EXISTS slack_oauth_states (
    state TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS oauth_states_expiry ON slack_oauth_states(expires_at);

CREATE TABLE IF NOT EXISTS slack_people (
    slack_user_id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    region TEXT NOT NULL DEFAULT '',
    fetched_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS people_region ON slack_people(region);
CREATE INDEX IF NOT EXISTS people_name ON slack_people(lower(name));

CREATE TABLE IF NOT EXISTS webview_apks (
    licence TEXT PRIMARY KEY,
    filename TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    content BYTEA NOT NULL,
    uploaded_at TEXT NOT NULL,
    uploaded_by INTEGER REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS channel_people (
    channel TEXT NOT NULL,
    slack_user_id TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (channel, slack_user_id)
);
"""

# Owner and scope rules that SQLite expressed as triggers. Postgres spells the
# same intent with a function plus triggers, so the invariants survive the move.
CREATE_RULES = """
CREATE OR REPLACE FUNCTION qahelper_account_scope() RETURNS trigger AS $$
BEGIN
    IF NEW.test_account_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM test_accounts a
        JOIN case_sets s ON s.id = NEW.set_id
        JOIN tasks t ON t.id = s.task_id
        WHERE a.id = NEW.test_account_id
          AND a.owner_user_id = t.owner_user_id
          AND a.region = s.region
    ) THEN
        RAISE EXCEPTION 'Account belongs to a different owner or region';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS case_account_region_insert ON test_cases;
CREATE TRIGGER case_account_region_insert BEFORE INSERT ON test_cases
FOR EACH ROW EXECUTE FUNCTION qahelper_account_scope();

DROP TRIGGER IF EXISTS case_account_region_update ON test_cases;
CREATE TRIGGER case_account_region_update BEFORE UPDATE ON test_cases
FOR EACH ROW EXECUTE FUNCTION qahelper_account_scope();

CREATE OR REPLACE FUNCTION qahelper_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Scope cannot be changed';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS accounts_scope_immutable ON test_accounts;
CREATE TRIGGER accounts_scope_immutable BEFORE UPDATE OF owner_user_id, region ON test_accounts
FOR EACH ROW WHEN (NEW.owner_user_id IS DISTINCT FROM OLD.owner_user_id
               OR NEW.region IS DISTINCT FROM OLD.region)
EXECUTE FUNCTION qahelper_immutable();

DROP TRIGGER IF EXISTS tasks_owner_immutable ON tasks;
CREATE TRIGGER tasks_owner_immutable BEFORE UPDATE OF owner_user_id ON tasks
FOR EACH ROW WHEN (NEW.owner_user_id IS DISTINCT FROM OLD.owner_user_id)
EXECUTE FUNCTION qahelper_immutable();

DROP TRIGGER IF EXISTS slack_sends_owner_immutable ON slack_sends;
CREATE TRIGGER slack_sends_owner_immutable BEFORE UPDATE OF owner_user_id ON slack_sends
FOR EACH ROW WHEN (NEW.owner_user_id IS DISTINCT FROM OLD.owner_user_id)
EXECUTE FUNCTION qahelper_immutable();

DROP TRIGGER IF EXISTS case_sets_task_immutable ON case_sets;
CREATE TRIGGER case_sets_task_immutable BEFORE UPDATE OF task_id ON case_sets
FOR EACH ROW WHEN (NEW.task_id IS DISTINCT FROM OLD.task_id)
EXECUTE FUNCTION qahelper_immutable();

DROP TRIGGER IF EXISTS test_cases_set_immutable ON test_cases;
CREATE TRIGGER test_cases_set_immutable BEFORE UPDATE OF set_id ON test_cases
FOR EACH ROW WHEN (NEW.set_id IS DISTINCT FROM OLD.set_id)
EXECUTE FUNCTION qahelper_immutable();

CREATE OR REPLACE FUNCTION qahelper_slack_link_owner() RETURNS trigger AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM slack_sends send
        JOIN test_cases c ON c.id = NEW.case_id
        JOIN case_sets s ON s.id = c.set_id
        JOIN tasks t ON t.id = s.task_id
        WHERE send.id = NEW.send_id AND send.owner_user_id = t.owner_user_id
    ) THEN
        RAISE EXCEPTION 'Slack send and case owners differ';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS slack_link_owner_insert ON slack_send_cases;
CREATE TRIGGER slack_link_owner_insert BEFORE INSERT ON slack_send_cases
FOR EACH ROW EXECUTE FUNCTION qahelper_slack_link_owner();

-- A send with no case left (the whole task was deleted) must not linger: the
-- SQLite build did this with an AFTER DELETE trigger.
CREATE OR REPLACE FUNCTION qahelper_drop_unlinked_send() RETURNS trigger AS $$
BEGIN
    DELETE FROM slack_sends s
    WHERE s.id = OLD.send_id
      AND NOT EXISTS (SELECT 1 FROM slack_send_cases l WHERE l.send_id = OLD.send_id);
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS delete_unlinked_slack_send ON slack_send_cases;
CREATE TRIGGER delete_unlinked_slack_send AFTER DELETE ON slack_send_cases
FOR EACH ROW EXECUTE FUNCTION qahelper_drop_unlinked_send();

DROP TRIGGER IF EXISTS slack_link_owner_update ON slack_send_cases;
CREATE TRIGGER slack_link_owner_update BEFORE UPDATE ON slack_send_cases
FOR EACH ROW EXECUTE FUNCTION qahelper_slack_link_owner();
"""
