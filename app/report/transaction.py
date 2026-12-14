"""v16: the transaction id of a case, the key the Confluence report needs.

A case without a transaction id has no proof to publish, so the report refuses
to run. The id is written by a person next to the case, never guessed from the
Slack thread. Its shape lives in `app.transaction_id`, shared by both services.
"""

DDL = """
ALTER TABLE test_cases ADD COLUMN IF NOT EXISTS transaction_id TEXT NOT NULL DEFAULT '';
"""

MIGRATION_NAME = 'case-transaction-id-v16'


def upgrade(db) -> bool:
    """Apply the v16 column once. Returns True when this run applied it."""
    db.execute(DDL)
    if db.execute(
        "SELECT 1 FROM schema_migrations WHERE name=?", (MIGRATION_NAME,)
    ).fetchone():
        return False
    db.execute(
        "INSERT INTO schema_migrations(name) VALUES(?) ON CONFLICT DO NOTHING",
        (MIGRATION_NAME,),
    )
    return True
