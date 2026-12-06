"""Transactional v14 migration; retain original reply IDs and read markers.

Shared legacy sends become one discussion per case. Extra case copies keep all
read markers. Ambiguous duplicate legacy replies abort the entire migration;
we never silently discard existing replies to satisfy a unique constraint.
"""
from app.slack_threads import bind_send

DDL = '''
CREATE TABLE IF NOT EXISTS schema_migrations (
    name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS slack_threads (
    id SERIAL PRIMARY KEY,
    case_id INTEGER NOT NULL REFERENCES test_cases(id) ON DELETE CASCADE,
    owner_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
    team_id TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL,
    thread_ts TEXT NOT NULL,
    own_ts TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    UNIQUE(case_id,team_id,channel,thread_ts)
);
CREATE INDEX IF NOT EXISTS slack_threads_route ON slack_threads(team_id,channel,thread_ts);
CREATE INDEX IF NOT EXISTS slack_threads_owner ON slack_threads(owner_user_id);
CREATE TABLE IF NOT EXISTS slack_send_threads (
    send_id INTEGER NOT NULL REFERENCES slack_sends(id) ON DELETE CASCADE,
    thread_id INTEGER NOT NULL REFERENCES slack_threads(id) ON DELETE CASCADE,
    PRIMARY KEY(send_id,thread_id)
);
CREATE INDEX IF NOT EXISTS slack_send_threads_thread ON slack_send_threads(thread_id);
'''

RULES = '''
CREATE OR REPLACE FUNCTION check_slack_thread_owner() RETURNS trigger AS $$
BEGIN
    IF TG_OP='UPDATE' AND (OLD.case_id<>NEW.case_id OR OLD.owner_user_id<>NEW.owner_user_id) THEN
        RAISE EXCEPTION 'Thread ownership is immutable';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM test_cases c JOIN case_sets s ON s.id=c.set_id
                   JOIN tasks t ON t.id=s.task_id
                   WHERE c.id=NEW.case_id AND t.owner_user_id=NEW.owner_user_id) THEN
        RAISE EXCEPTION 'Thread and case owners differ';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS slack_thread_owner ON slack_threads;
CREATE TRIGGER slack_thread_owner BEFORE INSERT OR UPDATE ON slack_threads
FOR EACH ROW EXECUTE FUNCTION check_slack_thread_owner();
'''


def upgrade(db):
    db.execute(DDL)
    if db.execute("SELECT 1 FROM schema_migrations WHERE name='case-owned-slack-threads-v14'").fetchone():
        return
    # Prevent writes from an older process during backfill and constraint changes.
    db.execute('LOCK TABLE slack_sends,slack_send_cases,slack_replies,slack_reply_reads IN ACCESS EXCLUSIVE MODE')
    if db.execute('''SELECT 1 FROM slack_replies r WHERE NOT EXISTS
                     (SELECT 1 FROM slack_send_cases c WHERE c.send_id=r.send_id) LIMIT 1''').fetchone():
        raise RuntimeError('Thread migration: replies without a case; repair legacy links before retrying')
    db.execute(RULES)
    db.execute('ALTER TABLE slack_replies ADD COLUMN IF NOT EXISTS thread_id INTEGER REFERENCES slack_threads(id) ON DELETE CASCADE')
    db.execute('ALTER TABLE slack_replies DROP CONSTRAINT IF EXISTS slack_replies_send_id_ts_key')
    db.execute('ALTER TABLE slack_replies DROP CONSTRAINT IF EXISTS slack_replies_send_id_fkey')
    db.execute('ALTER TABLE slack_replies ALTER COLUMN send_id DROP NOT NULL')
    db.execute('ALTER TABLE slack_replies ADD CONSTRAINT slack_replies_send_id_fkey FOREIGN KEY(send_id) REFERENCES slack_sends(id) ON DELETE SET NULL')
    # Set the sequence before cloning: imports can contain explicit IDs.
    db.execute("SELECT setval(pg_get_serial_sequence('slack_replies','id'),coalesce(max(id),1),max(id) IS NOT NULL) FROM slack_replies")
    for send in db.execute('SELECT id FROM slack_sends ORDER BY id').fetchall():
        threads = bind_send(db, send['id'])
        originals = db.execute('SELECT id FROM slack_replies WHERE send_id=? ORDER BY id', (send['id'],)).fetchall()
        for reply in originals:
            for i, thread_id in enumerate(threads):
                if i == 0:
                    db.execute('UPDATE slack_replies SET thread_id=? WHERE id=?', (thread_id, reply['id']))
                else:
                    clone = db.execute('''INSERT INTO slack_replies
                        (thread_id,send_id,event_id,channel,thread_ts,ts,author_id,author_name,text,attachments,received_at)
                        SELECT ?,send_id,event_id,channel,thread_ts,ts,author_id,author_name,text,attachments,received_at
                        FROM slack_replies WHERE id=? RETURNING id''', (thread_id, reply['id'])).fetchone()
                    db.execute('''INSERT INTO slack_reply_reads(user_id,reply_id,read_at)
                                  SELECT user_id,?,read_at FROM slack_reply_reads WHERE reply_id=?''',
                               (clone['id'], reply['id']))
    if db.execute('SELECT 1 FROM slack_replies GROUP BY thread_id,ts HAVING count(*)>1 LIMIT 1').fetchone():
        raise RuntimeError('Thread migration: conflicting legacy replies for the same case/thread/timestamp; no changes committed')
    db.execute('ALTER TABLE slack_replies ALTER COLUMN thread_id SET NOT NULL')
    db.execute('CREATE UNIQUE INDEX IF NOT EXISTS slack_replies_thread_ts_unique ON slack_replies(thread_id,ts)')
    db.execute("INSERT INTO schema_migrations(name) VALUES('case-owned-slack-threads-v14')")
    db.execute('UPDATE schema_version SET version=14')


def main():
    """Run before deployment; --check exercises the migration then rolls it back."""
    import argparse
    from dotenv import load_dotenv
    from app import pg_schema, storage
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Validate migration in a rolled-back transaction')
    args = parser.parse_args()
    load_dotenv()
    with storage.connection() as db:
        db.execute('SELECT pg_advisory_xact_lock(713042614)')
        db.execute(pg_schema.CREATE_SCHEMA)
        for statement in pg_schema.POSTGRES_UPGRADES:
            db.execute(statement)
        upgrade(db)
        db.execute(pg_schema.CREATE_RULES)
        counts = {table: db.execute('SELECT count(*) FROM ' + table).fetchone()[0]
                  for table in ('slack_threads', 'slack_replies', 'slack_reply_reads')}
        if args.check:
            db.rollback()
    print(('Validated (rolled back)' if args.check else 'Migration committed') + ': ' + str(counts))


if __name__ == '__main__':
    main()
