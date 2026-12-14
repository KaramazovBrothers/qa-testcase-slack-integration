"""Owner-scoped local QA workspace API; the generator remains browser-owned."""
import json
import re
import psycopg
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, field_validator, model_validator
from app import storage, slack_history
from app.current_user import CurrentUserId

router = APIRouter(prefix='/api/tasks', tags=['Local QA workspace'])
Status = Literal['Not tested', 'Passed', 'Failed', 'Blocked', 'Skipped']
REGIONS = {'TR','AZ','CL','CA','GT','KZ','BO','UZ','IN','KG','BD','MX','EC','HN','TJ','NG','KE','CG','RU'}
SELECTS = {'integration': {'HPP','H2H','payout'}, 'license': {'pinco','com','zazino'},
           'region': REGIONS, 'wallet': {'standard','apple','google'}, 'amountChange': {'yes','no'},
           'cardNetwork': {'visa','mastercard','both'}, 'googleMethodMode': {'separate','shared'},
           'qrScanner': {'camera','app','both'}, 'qrMobile': {'button','download'}}
CHECKS = {'returnToCashier','receipt','oneClick','qr','timer','cancel'}
AMOUNTS = {'amount','payoutAmount','payoutFeeAmount','overRequest','overPaid','underRequest','underPaid',
           'underRequest15','underPaid15',
           'usdAmount','usdUnderRequest','usdUnderPaid','usdOverRequest','usdOverPaid'}
TEXTS = {'site','method','nativeMethod','account','login','password','usdAccount','usdLogin','usdPassword'}


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=False)


class TaskInput(Model):
    jira_id: str | None = Field(default=None, max_length=80)
    title: str = Field(default='', max_length=300)
    status: Literal['active', 'done'] = 'active'

    @field_validator('jira_id')
    @classmethod
    def jira(cls, value):
        # Task IDs are user-provided labels; Slack delivery must not require Jira syntax.
        return (value or '').strip() or None

    @field_validator('title')
    @classmethod
    def title_value(cls, value):
        return value.strip()


def task_identity(db, payload, user_id, existing=None):
    # Preserve each user-entered field independently. An unnamed task keeps an
    # empty title instead of an invented one: the UI shows a placeholder, so
    # there is nothing to number and no counter to keep.
    return payload.jira_id, payload.title


class Settings(Model):
    fields: dict[str, StrictStr | StrictBool] = Field(default_factory=dict, max_length=100)
    language: Literal['ru','en','uk'] = 'ru'
    payout_fee_manual: bool = False
    mention_edits: dict[str, list[str]] = Field(default_factory=dict, max_length=19)

    @model_validator(mode='after')
    def one_region(self):
        region=self.fields.get('region','TR')
        self.mention_edits={region:self.mention_edits[region]} if region in self.mention_edits else {}
        return self

    @field_validator('fields')
    @classmethod
    def validate_fields(cls, values):
        for key, value in values.items():
            if key in CHECKS:
                if not isinstance(value, bool):
                    raise ValueError(f'{key} must be boolean')
            elif key in SELECTS or key in AMOUNTS or key in TEXTS:
                if not isinstance(value, str) or len(value) > 4000:
                    raise ValueError(f'Invalid {key}')
                if key in SELECTS and value not in SELECTS[key]:
                    raise ValueError(f'Invalid option for {key}')
                if key in AMOUNTS and not re.fullmatch(r'[0-9]{0,6}', value):
                    raise ValueError(f'Invalid amount for {key}')
            else:
                raise ValueError(f'Unknown generator field: {key}')
        return values

    @field_validator('mention_edits')
    @classmethod
    def mentions(cls, values):
        from app.mentions import normalize_mentions
        for region, names in values.items():
            if region not in REGIONS or len(names) > 100:
                raise ValueError('Invalid region mentions')
            normalize_mentions([name for name in names if name.strip()])
        return values


class CaseInput(Model):
    title: str = Field(min_length=1, max_length=4000)
    text: str = Field(min_length=1, max_length=100000)
    comment: str = Field(default='', max_length=20000)
    request_text: str | None = Field(default=None, max_length=2000)
    transaction_id: str = Field(default='', max_length=80)

    @field_validator('title', 'text')
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError('Case title and text cannot be blank')
        return value

    @field_validator('transaction_id')
    @classmethod
    def transaction(cls, value):
        """`D…`/`W…` only; an empty value means "not filled yet"."""
        from app import transaction_id
        try:
            return transaction_id.normalize(value)
        except ValueError as error:
            raise ValueError(str(error)) from error


class SetInput(Model):
    name: str = Field(min_length=1, max_length=200)
    settings: Settings
    region: str
    operation: Literal['deposit','payout'] = 'deposit'
    mention_users: list[str] | None = Field(default=None, max_length=100)
    cases: list[CaseInput] = Field(min_length=1, max_length=500)

    @model_validator(mode='after')
    def validate_context(self):
        from app.mentions import normalize_mentions
        if self.region not in REGIONS:
            raise ValueError('Invalid region')
        if not self.name.strip():
            raise ValueError('Set name cannot be blank')
        if self.mention_users is not None:
            self.mention_users = normalize_mentions(self.mention_users)
        fields = self.settings.fields
        if fields.get('region', self.region) != self.region:
            raise ValueError('Region must match generator settings')
        if 'integration' in fields and self.operation != ('payout' if fields['integration'] == 'payout' else 'deposit'):
            raise ValueError('Operation must match generator settings')
        return self


class CaseUpdate(CaseInput):
    test_account_id: int | None = Field(default=None, gt=0)
    title: str = Field(default='', min_length=1, max_length=4000)
    text: str = Field(default='', min_length=1, max_length=100000)
    status: Status = 'Not tested'
    qa_comment: str = Field(default='', max_length=20000)
    bug_links: list[str] = Field(default_factory=list, max_length=50)
    transaction_id: str = Field(default='', max_length=80)

    @field_validator('bug_links')
    @classmethod
    def links(cls, values):
        for value in values:
            url = urlsplit(value)
            if len(value) > 2048 or url.scheme not in ('https','http') or not url.hostname or url.username or url.password:
                raise ValueError('Bug links must be HTTP(S) URLs without credentials')
        return list(dict.fromkeys(values))


def now():
    return datetime.now(timezone.utc).isoformat()


def require(db, table, record_id, clause='', params=()):
    row = db.execute(f'SELECT * FROM {table} WHERE id=? {clause}', (record_id, *params)).fetchone()
    if row is None:
        raise HTTPException(404, 'Not found')
    return row


def bind_region(db, task_id, region):
    current=db.execute('SELECT region FROM tasks WHERE id=?',(task_id,)).fetchone()[0]
    if current and current!=region:
        raise HTTPException(409,'A task has one region. Create a new task for another region.')
    db.execute('UPDATE tasks SET region=? WHERE id=?',(region,task_id))


def touch(db, task_id):
    db.execute('UPDATE tasks SET updated_at=? WHERE id=?', (now(), task_id))


def require_task(db, task_id, user_id):
    return require(db, 'tasks', task_id, 'AND owner_user_id=?', (user_id,))


def attach_replies(db, cases):
    """Every case carries its thread replies in the set payload.

    The workspace needs them at load time: a case that already has answers must
    not look like it received one just now. Read markers come from PostgreSQL.
    """
    from app.slack_events import replies_for_case

    from app.slack_threads import attach_threads
    attach_threads(db, cases)
    for case in cases:
        case['slack_replies'] = replies_for_case(db, case['id'])
    attach_reply_authors(db, [r for case in cases for r in case['slack_replies']])


def attach_reply_authors(db, replies, user_id=storage.LOCAL_USER_ID):
    """Name the author of each reply, like the Slack panel does.

    A reply only records the member id. The shared directory already holds the
    display names that the "people for tags" panel uses, so the reply borrows
    the same name instead of showing `U07M5PF0VCN`. A member who never joined
    that directory is asked of Slack once, so a tester writing in the thread is
    named too. A name Slack reported with the message itself wins over both.
    """
    if not replies:
        return
    from app import slack_people
    names = {}
    for reply in replies:
        override = (reply.get('author_name') or '').strip()
        if override:
            reply['author_name'] = override
            continue
        member_id = reply.get('author_id')
        if not member_id:
            reply['author_name'] = ''
            continue
        if member_id not in names:
            names[member_id] = slack_people.name_for(member_id, user_id)
        reply['author_name'] = names[member_id]


def get_set(db, task_id, set_id, user_id=storage.LOCAL_USER_ID):
    require_task(db, task_id, user_id)
    row = require(db, 'case_sets', set_id, 'AND task_id=?', (task_id,))
    result = storage.decode(row, 'settings', 'mention_users')
    result['cases'] = [storage.decode(r, 'bug_links') for r in db.execute(
        'SELECT * FROM test_cases WHERE set_id=? ORDER BY position', (set_id,))]
    slack_history.attach_history(db, result['cases'])
    attach_replies(db, result['cases'])
    from app import case_images
    case_images.attach_images(db, result['cases'])
    result['default_image'] = case_images.meta_for(db, case_images.default_image_id(db, set_id))
    result['counts'] = {s: sum(c['status'] == s for c in result['cases']) for s in ('Not tested','Passed','Failed','Blocked','Skipped')}
    return result


@router.get('/reply-stream')
async def user_reply_stream(user_id: CurrentUserId = storage.LOCAL_USER_ID):
    from app.slack_stream import user_stream
    return StreamingResponse(user_stream(user_id), media_type='text/event-stream',
                             headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})


class ReplyReadInput(Model):
    reply_ids: list[int] = Field(min_length=1, max_length=5000)
    read: StrictBool = True


class TaskReplyReadInput(Model):
    """Read state for a whole ticket: no id list, every reply is in scope."""
    read: StrictBool = True


@router.post('/{task_id}/sets/{set_id}/cases/{case_id}/reply-read')
def update_reply_read(task_id: int, set_id: int, case_id: int, payload: ReplyReadInput,
                      user_id: CurrentUserId = storage.LOCAL_USER_ID):
    from app import slack_events, slack_stream
    from uuid import uuid4
    with storage.connection() as db:
        require_task(db, task_id, user_id)
        require(db, 'case_sets', set_id, 'AND task_id=?', (task_id,))
        require(db, 'test_cases', case_id, 'AND set_id=?', (set_id,))
        db.execute('SELECT id FROM users WHERE id=? FOR UPDATE', (user_id,)).fetchone()
        replies = slack_events.replies_for_case(db, case_id)
        requested = set(payload.reply_ids)
        selected = [r for r in replies if r['id'] in requested]
        if len(selected) != len(requested):
            raise HTTPException(404, 'Reply not found for this case')
        for reply in selected:
            if payload.read:
                db.execute("""INSERT INTO slack_reply_reads(user_id,reply_id,read_at)
                              VALUES(?,?,?) ON CONFLICT DO NOTHING""",
                           (user_id, reply['id'], now()))
            else:
                db.execute('DELETE FROM slack_reply_reads WHERE user_id=? AND reply_id=?',
                           (user_id, reply['id']))
        for thread_id in {r['thread_id'] for r in selected}:
            slack_stream.file_event({'type': 'read-state', 'thread_id': thread_id,
                                     'event_id': str(uuid4())}, db=db)
        replies = slack_events.replies_for_case(db, case_id)
        attach_reply_authors(db, replies, user_id)
        return replies


@router.post('/{task_id}/replies/read-state')
def update_task_reply_read(task_id: int, payload: TaskReplyReadInput,
                           user_id: CurrentUserId = storage.LOCAL_USER_ID):
    """Mark every reply of one ticket read or unread in a single action.

    A tester who finishes a ticket wants one button, not a button per thread.
    Only the replies of this owner's tasks change: another workspace member
    keeps their own unread marks.
    """
    from app import slack_events, slack_stream
    from uuid import uuid4
    with storage.connection() as db:
        require_task(db, task_id, user_id)
        db.execute('SELECT id FROM users WHERE id=? FOR UPDATE', (user_id,)).fetchone()
        rows = db.execute(
            """SELECT r.id AS reply_id, r.thread_id AS thread_id
               FROM slack_replies r
               JOIN slack_threads thread ON thread.id=r.thread_id
               JOIN test_cases c ON c.id=thread.case_id
               JOIN case_sets s ON s.id=c.set_id
               WHERE s.task_id=? ORDER BY r.id""",
            (task_id,),
        ).fetchall()
        timestamp = now()
        for reply in rows:
            if payload.read:
                db.execute("""INSERT INTO slack_reply_reads(user_id,reply_id,read_at)
                              VALUES(?,?,?) ON CONFLICT DO NOTHING""",
                           (user_id, reply['reply_id'], timestamp))
            else:
                db.execute('DELETE FROM slack_reply_reads WHERE user_id=? AND reply_id=?',
                           (user_id, reply['reply_id']))
        for thread_id in {reply['thread_id'] for reply in rows}:
            slack_stream.file_event({'type': 'read-state', 'thread_id': thread_id,
                                     'event_id': str(uuid4())}, db=db)
        return {'read': payload.read, 'replies': len(rows)}


@router.get('/slack-sends')
def read_slack_sends(user_id: CurrentUserId = storage.LOCAL_USER_ID):
    """Which task each Slack message belongs to, for the open browser tab.

    Legacy send-history mapping. Reply routing uses case-owned slack_threads;
    current streams invalidate server state and do not depend on this map.
    """
    with storage.connection() as db:
        rows = db.execute(
            """SELECT send.id AS send_id, MIN(send_case.case_id) AS case_id,
                      set_table.task_id AS task_id
               FROM slack_sends send
               JOIN slack_send_cases send_case ON send_case.send_id = send.id
               JOIN test_cases test_case ON test_case.id = send_case.case_id
               JOIN case_sets set_table ON set_table.id = test_case.set_id
               JOIN tasks task ON task.id = set_table.task_id
               WHERE task.owner_user_id = ?
               GROUP BY send.id, set_table.task_id""",
            (user_id,),
        ).fetchall()
    return [{'send_id': row['send_id'], 'case_id': row['case_id'], 'task_id': row['task_id']} for row in rows]


@router.get('')
def list_tasks(q: str = Query(default='', max_length=80),
               active: bool = Query(default=False),
               user_id: CurrentUserId = storage.LOCAL_USER_ID):
    # `active=true` is the sidebar checkbox: finished tasks stay out of the way.
    with storage.connection() as db:
        return [dict(r) for r in db.execute(
            "SELECT id,jira_id,title,status,created_at,updated_at, "
            "(SELECT count(DISTINCT r.id) FROM case_sets cs "
            "JOIN test_cases c ON c.set_id=cs.id "
            "JOIN slack_threads th ON th.case_id=c.id "
            "JOIN slack_replies r ON r.thread_id=th.id "
            "LEFT JOIN slack_reply_reads rr ON rr.reply_id=r.id AND rr.user_id=tasks.owner_user_id "
            "WHERE cs.task_id=tasks.id AND rr.reply_id IS NULL) AS unread_count FROM tasks "
            # Case-insensitive search without instr()/strpos(): LIKE with lower()
            # behaves the same in PostgreSQL.
            "WHERE owner_user_id=? AND ("
            "? = '' OR lower(coalesce(jira_id,'')) LIKE lower(?) "
            "OR lower(title) LIKE lower(?)) "
            "AND (?=0 OR status='active') "
            # Active work first; done tasks sink below it. Inside each group the
            # most recently touched task leads, so a task that was just closed
            # appears at the top of the done block.
            "ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, updated_at DESC, id DESC",
            (user_id, q.strip(), f'%{q.strip()}%', f'%{q.strip()}%', 1 if active else 0))]


def _conflict(exc):
    """True for the unique violations the API turns into 409.

    A Jira ID is unique per owner and compared case-insensitively
    (`tasks_owner_jira_ci`). Every other unique violation keeps its own
    meaning (client_key, positions, ...), so only this index maps to 409.
    """
    diag = getattr(exc, 'diag', None)
    return bool(diag) and diag.constraint_name in {
        'tasks_owner_jira_ci', 'tasks_owner_user_id_jira_id_key',
    }



@router.post('', status_code=201)
def create_task(payload: TaskInput, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    try:
        with storage.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            stamp = now()
            jira_id,title=task_identity(db,payload,user_id)
            cursor = db.execute('INSERT INTO tasks(owner_user_id,jira_id,title,status,created_at,updated_at) VALUES(?,?,?,?,?,?)', (user_id,jira_id,title,payload.status,stamp,stamp))
            return storage.decode(require_task(db,cursor.lastrowid,user_id),'settings')
    except psycopg.errors.UniqueViolation as exc:
        if not _conflict(exc):
            raise
        raise HTTPException(409, 'Jira ID already exists') from exc


@router.get('/{task_id}')
def read_task(task_id: int, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    with storage.connection() as db:
        result=storage.decode(require_task(db,task_id,user_id),'settings')
        result['test_accounts']=[dict(r) for r in db.execute('SELECT * FROM test_accounts WHERE owner_user_id=? AND region=? ORDER BY id',(user_id,result.get('region') or result['settings'].get('fields',{}).get('region','TR')))]
        return result


@router.put('/{task_id}')
def update_task(task_id: int, payload: TaskInput, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    try:
        with storage.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            existing=require_task(db,task_id,user_id)
            jira_id,title=task_identity(db,payload,user_id,existing)
            # The editor renames a task; only an explicit status change moves it.
            status = payload.status if 'status' in payload.model_fields_set else existing['status']
            db.execute('UPDATE tasks SET jira_id=?,title=?,status=?,updated_at=? WHERE id=?', (jira_id,title,status,now(),task_id))
            return storage.decode(require_task(db,task_id,user_id),'settings')
    except psycopg.errors.UniqueViolation as exc:
        if not _conflict(exc):
            raise
        raise HTTPException(409, 'Jira ID already exists') from exc


@router.delete('/{task_id}', status_code=204)
def delete_task(task_id: int, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    with storage.connection() as db:
        require_task(db,task_id,user_id)
        db.execute('DELETE FROM tasks WHERE id=?',(task_id,))
    return Response(status_code=204)


@router.post('/{task_id}/status')
def toggle_task_status(task_id: int, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    """Flip a task between active and done and return the new state."""
    with storage.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        current = require_task(db,task_id,user_id)['status']
        status = 'done' if current == 'active' else 'active'
        db.execute('UPDATE tasks SET status=?,updated_at=? WHERE id=?',(status,now(),task_id))
        return {'id': task_id, 'status': status}


@router.get('/{task_id}/settings')
def read_settings(task_id: int, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    with storage.connection() as db:
        return json.loads(require_task(db,task_id,user_id)['settings'])


@router.put('/{task_id}/settings')
def save_settings(task_id: int, payload: Settings, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    with storage.connection() as db:
        require_task(db,task_id,user_id)
        if 'region' in payload.fields:bind_region(db,task_id,payload.fields['region'])
        db.execute('UPDATE tasks SET settings=?,updated_at=? WHERE id=?', (payload.model_dump_json(),now(),task_id))
    return payload


@router.get('/{task_id}/sets')
def list_sets(task_id: int, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    with storage.connection() as db:
        require_task(db,task_id,user_id)
        return [dict(r) for r in db.execute('SELECT id,name,created_at,(SELECT count(*) FROM test_cases WHERE set_id=case_sets.id) AS case_count FROM case_sets WHERE task_id=? ORDER BY id DESC',(task_id,))]


@router.post('/{task_id}/sets', status_code=201)
def save_set(task_id: int, payload: SetInput, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    with storage.connection() as db:
        require_task(db,task_id,user_id)
        bind_region(db,task_id,payload.region)
        stamp = now()
        existing=db.execute('SELECT id FROM case_sets WHERE task_id=?',(task_id,)).fetchone()
        if existing:
            set_id=existing['id']
            db.execute('DELETE FROM test_cases WHERE set_id=?',(set_id,))
            db.execute('UPDATE case_sets SET name=?,settings=?,region=?,operation=?,mention_users=? WHERE id=?',
                (payload.name.strip(),payload.settings.model_dump_json(),payload.region,payload.operation,json.dumps(payload.mention_users),set_id))
        else:
            cursor = db.execute('INSERT INTO case_sets(task_id,name,created_at,settings,region,operation,mention_users) VALUES(?,?,?,?,?,?,?)',
                (task_id,payload.name.strip(),stamp,payload.settings.model_dump_json(),payload.region,payload.operation,json.dumps(payload.mention_users)))
            set_id=cursor.lastrowid
        db.executemany('INSERT INTO test_cases(set_id,position,title,text,comment,request_text,transaction_id,updated_at) VALUES(?,?,?,?,?,?,?,?)',
                       [(set_id,i,c.title,c.text,c.comment,c.request_text,c.transaction_id,stamp) for i,c in enumerate(payload.cases)])
        db.execute('UPDATE tasks SET settings=?,updated_at=? WHERE id=?', (payload.settings.model_dump_json(),stamp,task_id))
        return get_set(db,task_id,set_id,user_id)


@router.get('/{task_id}/sets/{set_id}')
def read_set(task_id: int, set_id: int, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    with storage.connection() as db:
        return get_set(db,task_id,set_id,user_id)


@router.patch('/{task_id}/sets/{set_id}/cases/{case_id}')
def update_case(task_id: int, set_id: int, case_id: int, payload: CaseUpdate, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    # Only explicitly provided fields are updated; defaults are never written.
    with storage.connection() as db:
        require_task(db,task_id,user_id)
        require(db,'case_sets',set_id,'AND task_id=?',(task_id,))
        original=require(db,'test_cases',case_id,'AND set_id=?',(set_id,))
        data = payload.model_dump(exclude_unset=True)
        if 'test_account_id' in data:
            from app.case_accounts import apply_account
            data['text']=apply_account(db,task_id,data['test_account_id'],data.get('text',original['text']))
        for key, value in data.items():
            db.execute(f'UPDATE test_cases SET {key}=? WHERE id=?', (json.dumps(value) if key=='bug_links' else value, case_id))
        db.execute('UPDATE test_cases SET updated_at=? WHERE id=?', (now(),case_id))
        touch(db,task_id)
        return storage.decode(require(db,'test_cases',case_id),'bug_links')


@router.post('/{task_id}/sets/{set_id}/cases/{case_id}/slack-sends/{send_id}/permalink')
async def retry_slack_permalink(task_id: int, set_id: int, case_id: int, send_id: int, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    # Local import avoids a router/main import cycle; the existing User OAuth
    # session remains the sole source of credentials.
    from app.main import require_slack_token

    with storage.connection() as db:
        require_task(db,task_id,user_id)
        require(db, 'case_sets', set_id, 'AND task_id=?', (task_id,))
        require(db, 'test_cases', case_id, 'AND set_id=?', (set_id,))
        if not db.execute('SELECT 1 FROM slack_send_cases WHERE send_id=? AND case_id=?', (send_id, case_id)).fetchone():
            raise HTTPException(404, 'Slack send not found for this case')
    return await slack_history.resolve_permalink(require_slack_token(user_id), send_id, user_id)


@router.delete('/{task_id}/sets/{set_id}/cases/{case_id}/slack-sends/{send_id}')
async def delete_slack_send(task_id: int, set_id: int, case_id: int, send_id: int, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    """Delete the Slack thread behind a history entry, then the entry itself.

    Refuses with 409 when a person answered in the thread: Slack cannot delete
    someone else's message, and a half-deleted thread would not match history.
    """
    from app.main import require_slack_token

    with storage.connection() as db:
        require_task(db,task_id,user_id)
        require(db,'case_sets',set_id,'AND task_id=?',(task_id,))
        require(db,'test_cases',case_id,'AND set_id=?',(set_id,))
        if not db.execute('SELECT 1 FROM slack_send_cases WHERE send_id=? AND case_id=?', (send_id, case_id)).fetchone():
            raise HTTPException(404, 'Slack send not found for this case')
    return await slack_history.delete_send(require_slack_token(user_id), send_id, user_id)


@router.get('/{task_id}/sets/{set_id}/cases/{case_id}/slack-replies')
def read_slack_replies(task_id: int, set_id: int, case_id: int, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    """Replies imported from the Slack thread of this case.

    The workspace polls this endpoint; an empty list is a valid answer both for
    "no replies yet" and for "this case was never sent".
    """
    from app.slack_events import replies_for_case

    with storage.connection() as db:
        require_task(db,task_id,user_id)
        require(db,'case_sets',set_id,'AND task_id=?',(task_id,))
        require(db,'test_cases',case_id,'AND set_id=?',(set_id,))
        replies = replies_for_case(db, case_id)
        attach_reply_authors(db, replies, user_id)
        return replies


@router.get('/{task_id}/sets/{set_id}/stream')
async def workspace_stream(task_id: int, set_id: int, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    """Server-Sent Events: a frame the moment a Slack reply is stored.

    The browser opens one connection per open set, so a reply that Slack must
    respect as instant (a tester waiting on it) does not wait for a poll tick.
    """
    from app import slack_stream

    with storage.connection() as db:
        require_task(db,task_id,user_id)
        require(db,'case_sets',set_id,'AND task_id=?',(task_id,))

    return StreamingResponse(
        slack_stream.user_stream(user_id), media_type='text/event-stream',
        headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'},
    )


@router.delete('/{task_id}/sets/{set_id}/cases/{case_id}', status_code=204)
def delete_case(task_id: int, set_id: int, case_id: int, user_id: CurrentUserId = storage.LOCAL_USER_ID):
    with storage.connection() as db:
        require_task(db,task_id,user_id)
        require(db,'case_sets',set_id,'AND task_id=?',(task_id,))
        require(db,'test_cases',case_id,'AND set_id=?',(set_id,))
        db.execute('DELETE FROM test_cases WHERE id=?',(case_id,))
        touch(db,task_id)
    return Response(status_code=204)
