"""Case-owned Slack discussions. Sends are an audit trail, never their owner."""
import json


def bind_send(db, send_id):
    """Record each case's discussion once, including legacy shared sends."""
    send = db.execute('SELECT * FROM slack_sends WHERE id=?', (send_id,)).fetchone()
    result = []
    for link in db.execute('SELECT case_id FROM slack_send_cases WHERE send_id=? ORDER BY case_id', (send_id,)).fetchall():
        thread = db.execute('''INSERT INTO slack_threads
            (case_id,owner_user_id,team_id,channel,thread_ts,own_ts,created_at)
            VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(case_id,team_id,channel,thread_ts) DO UPDATE
            SET own_ts=(SELECT jsonb_agg(DISTINCT value)::text
                FROM jsonb_array_elements(slack_threads.own_ts::jsonb || excluded.own_ts::jsonb))
            RETURNING id''',
            (link['case_id'], send['owner_user_id'], send['team_id'] or '', send['channel'],
             send['thread_ts'] or send['ts'], json.dumps(list(dict.fromkeys(
                 [*json.loads(send['own_ts'] or '[]'), send['ts']]))), send['sent_at'])).fetchone()
        db.execute('INSERT INTO slack_send_threads(send_id,thread_id) VALUES(?,?) ON CONFLICT DO NOTHING',
                   (send_id, thread['id']))
        result.append(thread['id'])
    return result


def attach_threads(db, cases):
    by_id = {c['id']: c for c in cases}
    for case in cases:
        case['slack_threads'] = []
    if by_id:
        placeholders = ','.join('?' for _ in by_id)
        for row in db.execute(f'''SELECT id,case_id,team_id,channel,thread_ts,created_at
                                 FROM slack_threads WHERE case_id IN ({placeholders}) ORDER BY id''', tuple(by_id)):
            by_id[row['case_id']]['slack_threads'].append(dict(row))
