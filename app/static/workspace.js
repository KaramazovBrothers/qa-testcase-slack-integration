'use strict';
const $=id=>document.getElementById(id), statuses=['Not tested','Passed','Failed','Blocked','Skipped'];
const uuid=()=>crypto.randomUUID();
let task=null,currentSet=null,cases=null,accounts=[],draftKey=uuid(),generationKey=null,baseline='',gen,busy=false,searchRevision=0,deletedAccountIds=[],removedSends={},foldedCases={};
// Cases ticked in the workspace for a selective Slack send. Keyed by
// client_key, so a redraw or a save keeps the marks of the current set.
let selectedCases=new Set();
// Unsaved work is kept per task for this session only. Saving stays an
// explicit act: switching tasks parks the draft, it does not write to the DB.
const drafts=new Map();const DRAFT_LIMIT=20;
function stash(){if(!dirty()){drafts.delete(draftKey);return;}
drafts.set(draftKey,{task,settings:gen.snapshot(),mentionEdits:JSON.parse(JSON.stringify(mentionEdits)),cases:JSON.parse(JSON.stringify(cases||[])),accounts:JSON.parse(JSON.stringify(accounts)),deletedAccountIds:[...deletedAccountIds],removedSends:JSON.parse(JSON.stringify(removedSends)),currentSet,generationKey,baseline,savedAt:Date.now()});
while(drafts.size>DRAFT_LIMIT)drafts.delete(drafts.keys().next().value);}
function unstash(key){return drafts.get(key)||null;}
const frame=$('generator');
// Keep the sticky sidebar below the notice, including wrapped messages.
const noticeObserver=new ResizeObserver(()=>document.documentElement.style.setProperty('--notice-height',`${$('notice').getBoundingClientRect().height}px`));
noticeObserver.observe($('notice'));
const generatorReady=new Promise(resolve=>{const ready=()=>{if(frame.contentWindow.qaGenerator)resolve(frame.contentWindow.qaGenerator);};frame.addEventListener('load',ready);ready();});
function notice(message,error=false){$('notice').textContent=message;$('notice').classList.toggle('error',error);}
function el(tag,text,className){const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(className)node.className=className;return node;}
function button(text,handler,style='secondary'){const b=el('button',text,style);b.type='button';b.onclick=handler;return b;}
function field(label,value,type='text'){const l=el('label',label),i=el(type==='textarea'?'textarea':'input');if(type!=='textarea')i.type=type;i.value=value??'';l.append(i);return [l,i];}
const date=value=>new Date(value).toLocaleString('ru-RU');
// A 500 from Starlette is plain text, not JSON: parse defensively so the user
// sees the HTTP status instead of "Unexpected token 'I', Internal S...".
async function api(path,method='GET',body){const r=await fetch(path,{method,headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify(body):undefined});if(r.status===204)return null;const raw=await r.text();let data=null;try{data=raw?JSON.parse(raw):null;}catch{data=null;}if(!r.ok){const detail=data&&data.detail;const error=Error(typeof detail==='string'?detail:(detail?JSON.stringify(detail):`Ошибка ${r.status} ${r.statusText}`.trim()));if(data&&data.reconnect)error.reconnect=true;throw error;}return data;}
const setPath=()=>`/api/tasks/${currentSet?.task_id??task?.id}/sets/${currentSet.id}`;
function payload(){const mentions=mentionValues();return {task_id:task?.id,client_key:draftKey,jira_id:$('jiraId').value,title:$('taskTitle').value,settings:{...gen.snapshot(),mention_edits:{[mentionRegion()]:mentions}},deleted_account_ids:deletedAccountIds,set_id:currentSet?.id,generation_key:generationKey,test_accounts:accounts.map(({id,name,account_id,login,password,kind})=>({id,name,account_id,login,password,kind})),cases:cases?.map(({id,client_key,title,text,comment,request_text,status,qa_comment,bug_links,transaction_id,test_account_id})=>({id,client_key,title,text,comment,request_text,status,qa_comment,bug_links,transaction_id,test_account_id,removed_slack_sends:removedSends[client_key]||[]}))??null};}
const signature=()=>gen?JSON.stringify(payload()):'';
const dirty=()=>signature()!==baseline;
let markedSignature='';function mark(){const current=signature();if(current===baseline){notice('Изменения совпадают с сохранёнными.');return;}if(current===markedSignature)return;markedSignature=current;notice('Есть несохранённые изменения · нажмите «Сохранить».');}
async function action(fn){if(busy)return;busy=true;$('workspace').inert=true;try{await fn();}catch(e){if(e.reconnect){await slackStatus().catch(()=>{});notice('Slack больше не авторизует отправку. Нажмите «Подключить Slack ↗» и повторите действие.',true);}else notice(e.message,true);}finally{busy=false;$('workspace').inert=false;}}
// Wall clock of the last POST to Slack: a double click must not post twice.
let lastSlackSend=0;
async function listTasks(){const revision=++searchRevision,items=await api('/api/tasks?q='+encodeURIComponent($('search').value)+($('onlyActive').checked?'&active=true':''));if(revision!==searchRevision)return;$('tasks').replaceChildren();for(const item of items){const b=button('',()=>action(()=>selectTask(item.id)),'task');b.dataset.id=item.id;b.dataset.status=item.status||'active';b.setAttribute('aria-current',String(task?.id===item.id));if(item.jira_id)b.append(el('strong',item.jira_id));b.append(el('span',item.title||'Без названия'));if(item.status==='done')b.append(el('em','done'));
// Drawn from state, not patched afterwards: the list is rebuilt after every save.
// Counts come from owner-scoped persistent state, including closed tasks.
const count=Number(item.unread_count)||0;if(count){b.dataset.replies='new';b.append(el('span',count>1?`+${count}`:'новый ответ','replies-dot'));}
$('tasks').append(b);}}function adoptSet(value){
currentSet=value;setImage=value?.default_image||null;generationKey=value?.generation_key||null;removedSends={};
// Marked cases belong to the set that was on screen; another set starts clean.
selectedCases=new Set();
cases=value?value.cases.map(c=>({...c,client_key:c.client_key||uuid()})):null;
linkAccounts();renderMentions();renderCaseShots();renderCases();restoreCaseReplies();startReplyStream();
loadMentions().catch(()=>{});}
async function listSets(){return task?await api(`/api/tasks/${task.id}/sets`):[];}
// A duplicate is a new ticket, not a clipboard entry: the server copies the
// settings, the set and every case, and the title gets a COPY mark. Slack
// history is not inherited, so the copy never points at another task's threads.
async function copyTask(){
if(!task){notice('Сначала сохраните задачу: копия создаётся только для сохранённого тикета.',true);return;}
// Unsaved edits belong to the copy as well, so they are written first.
if(dirty())await saveWork();
const result=await api(`/api/tasks/${task.id}/copy`,'POST',{title_suffix:' COPY'});
await listTasks();
await selectTask(result.task.id);
notice(`Создана копия тикета: «${result.task.title||'Без названия'}».`);}
function showTask(){ $('jiraId').value=task?.jira_id||'';$('taskTitle').value=task?.title||'';$('deleteTask').hidden=!task;const toggle=$('toggleStatus');toggle.hidden=!task;const done=task?.status==='done';toggle.textContent='Статус: '+(task?.status||'active');toggle.classList.toggle('done',!!done);toggle.setAttribute('aria-pressed',String(!!done));toggle.title=done?'Вернуть в активные':'Пометить как done';$('dates').textContent=task?`Изменена ${date(task.updated_at)}`:'Черновик · ещё не сохранён';gen.lockRegion(!!task?.region);}
async function selectTask(id){stash();const key='task:'+id;const saved=unstash(key);
// Another ticket is being opened: a reply that lands now must not fetch the
// previous set against this task's id and repaint it over the new one.
task=await api(`/api/tasks/${id}`);draftKey=task.client_key||uuid();
const draft=saved||unstash(draftKey);
if(draft){// A draft snapshot has no replies (they live in the database), so its cases
// would paint every thread empty and move the mark of a live reply to history.
// The replies already fetched for this ticket are carried over.
const fetched=new Map((cases||[]).map(c=>[String(c.id),c.slack_replies]));
restoreDraft(draft);
cases=(cases||[]).map(c=>({...c,slack_replies:fetched.get(String(c.id))||c.slack_replies||[]}));

renderCases();restoreCaseReplies();await listTasks();notice(`Открыта ${name()} · восстановлены несохранённые изменения.`);return;}
accounts=task.test_accounts||[];deletedAccountIds=[];removedSends={};gen.restore(task.settings);restoreMentions(task.settings);gen.setAccountOptions(accounts);showTask();const items=await listSets();adoptSet(items.length?await api(`/api/tasks/${id}/sets/${items[0].id}`):null);renderAccounts();baseline=signature();markedSignature='';await listTasks();notice(`Открыта ${name()}`);}
// The generator stores the licence of the task; WebView cases ship that build.
function currentLicence(){const licence=gen&&gen.snapshot?gen.snapshot().fields.license:'';return ['com','pinco','zazino'].includes(licence)?licence:'';}
// Only a case that runs in the WebView shell needs the APK; the licence
// alone would attach a build to native and HPP cases too.
function isWebviewCase(record){return /^Platform:\s*WebView\s*$/im.test(String(record&&record.text||''));}
function caseLicence(record){const licence=isWebviewCase(record)?currentLicence():'';return licence||null;}
let setImage=null,applyImageToAll=true;
// The picture a case will attach: its own override, else the set picture.
function imageFor(record){return record?.image?.id?record.image:(record?.image_id?record.image:null)||setImage;}
function imageUrl(image){return image&&image.id?'/api/case-images/'+image.id+'?v='+encodeURIComponent(image.updated_at||''):'';}
function renderSetImage(){const info=$('setImageInfo');if(!info)return;info.textContent=setImage?`${setImage.filename} · ${date(setImage.updated_at)} · применяется ко всем кейсам без своей картинки.`: 'Не выбрана. Загрузите один раз — она добавится в Slack ко всем кейсам.';$('applyImageToAll').checked=applyImageToAll;}
function name(){return task?.jira_id||task?.title||'Без названия';}
function restoreDraft(draft){task=draft.task||task;draftKey=draft.task?.client_key||draftKey;accounts=draft.accounts;deletedAccountIds=draft.deletedAccountIds;removedSends=draft.removedSends;currentSet=draft.currentSet;generationKey=draft.generationKey;mentionEdits=draft.mentionEdits;gen.restore(draft.settings);restoreMentions(draft.settings);gen.setAccountOptions(accounts);showTask();cases=draft.cases;linkAccounts();renderMentions();renderCases();renderAccounts();listSets();baseline=draft.baseline;markedSignature='';
restoreCaseReplies();startReplyStream();
refreshReplies().catch(e=>notice(e.message,true));}
async function newDraft(check=true){stash();task=null;accounts=[];deletedAccountIds=[];draftKey=uuid();gen.restore();mentionEdits={};renderMentions();accounts=await gen.loadAccounts();showTask();adoptSet(null);renderAccounts();await listSets();baseline=signature();markedSignature='';await listTasks();notice('Черновик готов. Заполните параметры и сгенерируйте кейсы.');}
async function saveWork(){importAccounts();const sent=accounts.map(a=>a.id);const result=await api('/api/tasks/save','POST',payload());task=result.task;accounts=task.test_accounts;if(cases)for(const c of cases){const k=String(c.test_account_id);if(result.aliases&&result.aliases[k]!==undefined)c.test_account_id=result.aliases[k];}deletedAccountIds=[];gen.setAccountOptions(accounts);adoptSet(result.set);showTask();renderAccounts();await listSets();baseline=signature();markedSignature='';drafts.delete(draftKey);await listTasks();notice('Сохранено: настройки, аккаунты и текущие кейсы.');}
function renderCasePickers(){for(const card of $('cases').children){const id=card.dataset.caseId;const record=(cases||[]).find(c=>String(c.id||c.client_key)===id);const select=card.querySelector('select[aria-label="Тестовый аккаунт"]');if(!record||!select)continue;const current=record.test_account_id||'';select.replaceChildren();const none=el('option','Без назначения');none.value='';select.append(none);for(const a of accounts){const o=el('option',`${a.name} · ${a.account_id||a.login||'без ID'}`);o.value=a.id;select.append(o);}select.value=accounts.some(a=>a.id===current)?current:'';}}
function applyAccount(record,account){if(!account)return;
// An account with blank fields must not blank the case: only real values
// are written, the rest of the header stays as the tester left it.
const values=[[/^(AccountID|ID акаунта|ID аккаунта):/i,'AccountID',account.account_id],[/^(login|логін|Логин):/i,'login',account.login],[/^(Password|Пароль):/i,'Password',account.password]]
.filter(([, ,value])=>String(value??'').trim());
const parts=record.text.split('\n\n'),lines=parts[0].split('\n');
for(const [pattern,label,value] of values){const index=lines.findIndex(line=>pattern.test(line));
if(index>=0)lines[index]=lines[index].split(':')[0]+': '+value;else lines.push(label+': '+value);}
parts[0]=lines.join('\n');record.text=parts.join('\n\n');}
function readAccountFromText(text){const lines=String(text||'').split('\n');const pick=re=>{const line=lines.find(l=>re.test(l));return line?line.slice(line.indexOf(':')+1).trim():'';};return {account_id:pick(/^(AccountID|ID акаунта|ID аккаунта):/i),login:pick(/^(login|логін|Логин):/i),password:pick(/^(Password|Пароль):/i)};}
// Older cases stored the credentials in their text but no account link, so
// the picker opened on "Без назначения" and switching changed nothing.
// Attach the account whose credentials the header already shows.
function linkAccounts(){const link=(record)=>{if(record.test_account_id)return;const creds=readAccountFromText(record.text);if(!creds.login&&!creds.account_id)return;const hit=accounts.find(a=>a.login===creds.login&&a.account_id===creds.account_id);if(hit)record.test_account_id=hit.id;};for(const c of cases||[])link(c);}
function importAccounts(){const f=gen.snapshot().fields,result={};for(const kind of ['main','usd']){if(kind==='usd'&&f.license!=='com')continue;const values=kind==='main'?[f.account,f.login,f.password]:[f.usdAccount,f.usdLogin,f.usdPassword];if(!values.some(Boolean))continue;let account=accounts.find(a=>a.account_id===values[0]&&a.login===values[1]&&a.password===values[2]);if(!account){account={id:null,name:values[1]||values[0]||(kind==='main'?'Основной аккаунт':'USD аккаунт'),kind,account_id:values[0]||'',login:values[1]||'',password:values[2]||''};accounts.push(account);}result[kind]=account;}return result;}
// A new region, or new parameters, change the region whose people belong in
// the panel. The directory is reloaded at once; saving the task is not a
// prerequisite for seeing the right names.
const mentionRegionNow=()=>String((gen&&gen.snapshot?gen.snapshot().fields.region:'')||'').trim().toUpperCase();
// The form changes on every keystroke, so asks are coalesced into one call.
function scheduleMentions(){clearTimeout(mentionTimer);mentionTimer=setTimeout(()=>{loadMentions().catch(()=>{});},250);}
// A region that already has its people loaded needs no request; anything else
// (empty, or a different region than the one on screen) does.
function syncMentions({force=false}={}){const region=mentionRegionNow();if(!force&&region&&directory[region]){renderMentions();return Promise.resolve();}return loadMentions().catch(()=>{});}
function generated(_,values){const defaults=importAccounts();generationKey=uuid();selectedCases=new Set();cases=values.map(c=>{const a=defaults[c.account_kind];const record={...c,client_key:uuid(),status:'Not tested',qa_comment:'',bug_links:[],transaction_id:'',test_account_id:a?.id||null};applyAccount(record,a);return record;});renderAccounts();renderCases();mark();
// New cases belong to the region the generator is showing right now.
syncMentions();}
function renderAccounts(){ gen.setAccountOptions(accounts);if($('accounts').children.length||accounts.length)renderCasePickers();$('accounts').replaceChildren();for(const account of accounts){const row=el('div',undefined,'account-row');for(const [key,label,type] of [['name','Имя','text'],['account_id','ID аккаунта','text'],['login','Логин','text'],['password','Пароль','text']]){const [l,i]=field(label,account[key],type);i.maxLength=key==='name'?200:4000;i.oninput=()=>{const previous={...account};account[key]=i.value;gen.syncAccount(previous,account);gen.setAccountOptions(accounts);for(const c of cases||[])if(c.test_account_id===account.id)applyAccount(c,account);renderCases();mark();};row.append(l);}row.append(button('Удалить юзера',()=>{if(!confirm('Точно удалить пользователя из общего списка региона? Назначения во всех задачах региона будут сняты, сам текст старых кейсов останется.'))return;deletedAccountIds.push(account.id);accounts=accounts.filter(a=>a.id!==account.id);
const fields=gen.snapshot().fields;for(const kind of ['main','usd']){const ids=kind==='main'?['account','login','password']:['usdAccount','usdLogin','usdPassword'];if([account.account_id,account.login,account.password].every((v,i)=>fields[ids[i]]===v))gen.syncAccount(account,{account_id:'',login:'',password:''});}for(const c of cases||[])if(c.test_account_id===account.id)c.test_account_id=null;renderAccounts();renderCases();mark();},'danger'));$('accounts').append(row);}if(!accounts.length)$('accounts').append(el('p','Аккаунтов пока нет. Добавьте юзера или заполните данные в генераторе.','muted'));}

// Mentions live in the workspace now: they belong to the region of the open
// task, not to the generator form, and the iframe clipped them off-screen.
// `directory` holds the shared per-region list (slack_people); `mentionEdits`
// is the per-task working copy. Editing one never touches the other.
let directory={},mentionEdits={},slackPeople={},mentionTimer=null;
const mentionRegion=()=>currentSet?.region||mentionRegionNow()||task?.region||'TR';
const mentionValues=()=>(mentionEdits[mentionRegion()]||[]).map(v=>v.trim()).filter(Boolean);
function mentionId(value){const m=String(value||'').match(/(?:^|\/team\/|^@|<@)([UW][A-Z0-9]{2,})/);return m?m[1]:null;}
// A Slack user group (`<!subteam^S…>`) is one tag, not a link: it is stored and
// sent verbatim, so the label must come from the directory, not from the id.
function mentionLabel(value){const id=mentionId(value)||String(value||'').trim();return (id&&slackPeople[id])||value;}
function renderMentions(){const region=mentionRegion(),list=$('mentionList');list.replaceChildren();
// No default list: who to ping is a decision for each send. The shared
// directory only offers names, it never fills the field.
if(!Object.hasOwn(mentionEdits,region))mentionEdits[region]=[];
mentionEdits[region]=mentionEdits[region].filter(v=>typeof v==='string');
mentionEdits[region].forEach((value,index)=>{
const row=el('div',undefined,'mention-row');
const input=el('input');input.type='text';input.value=value;input.maxLength=300;
input.placeholder='Ссылка на профиль, U0123456789 или @username';
input.setAttribute('aria-label','Человек для тега '+(index+1));
input.oninput=()=>{mentionEdits[region][index]=input.value;mark();};
input.onblur=()=>resolveMention(region,index,input,label);
const label=el('span',mentionLabel(value),'mention-name');
const remove=button('Исключить',()=>{mentionEdits[region].splice(index,1);renderMentions();mark();});
row.append(input,label,remove);list.append(row);});
$('mentionStatus').textContent=mentionEdits[region].length?'':'Никто не будет отмечен.';renderDirectory(region,mentionEdits[region]);}
// The shared directory of the region: who is usually pinged here. Clicking a
// name adds it to this task only; the directory itself is not modified.
function renderDirectory(region,chosen){const box=$('mentionDirectory');if(!box)return;box.replaceChildren();const ids=(directory[region]||[]);if(!ids.length){return;}
const title=el('p',undefined,'muted');title.textContent='В регионе '+region+':';box.append(title);
const list=el('div',undefined,'mention-directory-list');
const taken=new Set(chosen.map(v=>mentionId(v)||String(v||'').trim()));
for(const id of ids){const name=(slackPeople&&slackPeople[id])||id;const chip=button(name,()=>{const r=mentionRegion();if(!Object.hasOwn(mentionEdits,r))mentionEdits[r]=[];if(!mentionEdits[r].some(v=>(mentionId(v)||String(v||'').trim())===id)){mentionEdits[r].push(id);renderMentions();mark();}});chip.className='mention-chip'+(taken.has(id)?' taken':'');chip.disabled=taken.has(id);chip.title=taken.has(id)?'Уже в списке':id;list.append(chip);}
box.append(list);}
async function resolveMention(region,index,input,label){const value=input.value.trim();if(!value)return;try{const data=await api('/api/slack/people','POST',{entries:[value]});const person=data.people&&data.people[0];if(!person)return;slackPeople={...slackPeople,...(data.names||{})};if(person.id!==value){mentionEdits[region][index]=person.id;input.value=person.id;}label.textContent=person.label;mark();
// A person who is not in the shared directory yet: offer to remember them.
if(!Object.keys(directory).length||!Object.values(directory).flat().some(v=>mentionId(v)===person.id)){
if(confirm(`Добавить «${person.label}» в общий список региона ${region}?\n\nOK — сохранить в справочнике (доступен во всех задачах региона).\nОтмена — использовать только в этой задаче.`)){
await api('/api/slack/people/directory','POST',{entry:person.id,region,name:person.name||''});
await loadMentions();}
}
}catch(e){/* keep the typed value; sending explains the problem */}}
/** Load the shared directory for the current region plus every known name. */
async function loadMentions(){const region=mentionRegion();
try{const data=await api('/api/slack/people?region='+encodeURIComponent(region));
directory={...directory,[region]:(data.people||[]).map(p=>p.id)};
slackPeople={...(data.names||{}),...slackPeople};}
catch(e){$('mentionStatus').textContent='Не удалось загрузить список людей. Обновите страницу.';}
renderMentions();}
/** Apply the per-region mentions stored with a task's settings. */
function restoreMentions(settings){mentionEdits=JSON.parse(JSON.stringify((settings&&settings.mention_edits)||{}));renderMentions();}
function renderCaseShots(){renderSetImage();const pick=$('setImageFile');
if(pick&&!pick.dataset.bound){pick.dataset.bound='1';
pick.onchange=()=>{const file=pick.files&&pick.files[0];pick.value='';if(!file)return;action(()=>uploadSetImage(file));};
$('pickSetImage').onclick=()=>pick.click();
const paste=$('pasteSetImage');if(paste)paste.onclick=()=>pasteImage($('setImageInfo'),file=>action(()=>uploadSetImage(file)));
$('applyImageToAll').onchange=e=>{applyImageToAll=e.target.checked;mark();};}}
function renderCounts(){$('counts').replaceChildren(...statuses.map(s=>el('span',`${s}: ${(cases||[]).filter(c=>c.status===s).length}`)));}
function renderCases(){ $('cases').replaceChildren();renderCounts();$('sendSet').disabled=!cases?.length;$('sendMarked').disabled=!cases?.length;$('setInfo').textContent=currentSet?`Сохранённый набор · ${date(currentSet.created_at)}. Изменения применяются кнопкой «Сохранить».`:'Изменения кейсов сохраняются кнопкой «Сохранить».';for(const record of cases||[]){const card=el('article',undefined,'case');card.dataset.status=record.status;card.dataset.caseId=record.id||record.client_key;const heading=el('h3',record.title),body=el('pre',record.text);heading.setAttribute('aria-label','Название кейса');body.setAttribute('aria-label','Текст кейса');const [rl,request]=field('Обращение в Slack',record.request_text,'textarea'),[cl,comment]=field('Дополнительные инструкции для Slack',record.comment,'textarea');request.readOnly=comment.readOnly=true;request.maxLength=2000;comment.maxLength=20000;
const edit=button('Редактировать кейс и текст для Slack',()=>{const editing=edit.getAttribute('aria-pressed')!=='true';edit.setAttribute('aria-pressed',String(editing));edit.textContent=editing?'Готово':'Редактировать кейс и текст для Slack';heading.contentEditable=body.contentEditable=editing?'plaintext-only':'false';request.readOnly=comment.readOnly=!editing;if(editing)body.focus();});edit.setAttribute('aria-pressed','false');
// Long cases push everything else off the screen; collapse the text, the Slack
// request and the extra instructions, keeping the controls at hand.
const key=String(record.id||record.client_key);
const collapse=button('Свернуть кейс',()=>{const folded=collapse.dataset.folded!=='true';collapse.dataset.folded=String(folded);collapse.textContent=folded?'Развернуть кейс':'Свернуть кейс';foldable.hidden=folded;if(folded)foldedCases[key]=true;else delete foldedCases[key];});
const statusSelect=el('select','','status-inline');statusSelect.setAttribute('aria-label','Статус кейса');statuses.forEach(s=>statusSelect.append(el('option',s)));statusSelect.value=record.status;statusSelect.onchange=()=>{record.status=statusSelect.value;card.dataset.status=record.status;renderCounts();applyFilter();mark();};
const actions=el('div',undefined,'row');actions.append(statusSelect,edit,collapse,button('Удалить кейс',()=>{if(!confirm('Точно удалить кейс? Изменение применится после «Сохранить».'))return;cases=cases.filter(c=>c!==record);selectedCases.delete(record.client_key);renderCases();mark();},'danger'),button('Отправить в Slack',()=>send([record.client_key])));
// A checkbox per card, next to «Добавить кейс» / «Отправить текущий набор»:
// marking cases lets the operator send a subset to the channel.
const markBox=el('input');markBox.type='checkbox';markBox.className='case-mark';markBox.checked=selectedCases.has(record.client_key);markBox.setAttribute('aria-label','Отметить кейс');markBox.onchange=()=>{if(markBox.checked)selectedCases.add(record.client_key);else selectedCases.delete(record.client_key);card.classList.toggle('marked',markBox.checked);renderCounts();};
const markLabel=el('label',undefined,'check case-mark-label');markLabel.append(markBox,el('span','Отметить'));actions.append(markLabel);
// The transaction id stays in the toolbar, not in the folded body: the report
// publishes only cases with it, so it must be reachable on a collapsed card.
const [tl,tid]=field('ID транзакции',record.transaction_id||'','input');tl.classList.add('case-transaction');tid.placeholder='D123456789';tid.setAttribute('aria-label','ID транзакции');tid.maxLength=80;tid.pattern='[DdWw][0-9]{4,64}';tid.autocomplete='off';
tid.oninput=()=>{record.transaction_id=tid.value.trim().toUpperCase();mark();};actions.append(tl);
const label=el('label','Тестовый аккаунт'),select=el('select');select.setAttribute('aria-label','Тестовый аккаунт');const none=el('option','Без назначения');none.value='';select.append(none);for(const a of accounts){const o=el('option',`${a.name} · ${a.account_id||a.login||'без ID'}`);o.value=a.id;select.append(o);}select.value=record.test_account_id||'';select.onchange=()=>{const chosen=accounts.find(a=>a.id===select.value)||null;if(select.value&&!chosen){notice('Аккаунт не найден в списке региона. Обновите задачу.',true);return;}record.test_account_id=chosen?chosen.id:null;if(chosen)applyAccount(record,chosen);body.textContent=record.text;mark();};label.append(select);
const statusLabel=el('label','Статус');statusLabel.hidden=true;
const [ql,qa]=field('Личный комментарий',record.qa_comment,'textarea');qa.maxLength=20000;
heading.oninput=()=>{record.title=heading.innerText;syncRequestText(record,request);mark();};body.oninput=()=>{record.text=body.innerText;mark();};request.oninput=()=>{record.request_text=request.value;mark();};comment.oninput=()=>{record.comment=comment.value;mark();};qa.oninput=()=>{record.qa_comment=qa.value;mark();};
const picture=el('div',undefined,'case-image');renderCaseImage(picture,record);const apk=el('div',undefined,'apk-note');renderApkNote(apk,record);const history=el('div',undefined,'slack-history');renderHistory(record,history);
const foldable=el('div',undefined,'case-foldable');const long=el('div',undefined,'case-long');long.append(body,rl,cl);foldable.append(long,label,ql,picture,apk);
// A card rebuilt by renderCases() must stay folded if the operator folded it.
// A card rebuilt by renderCases() must stay folded if the operator folded it;
// folding keeps the title, the new-reply chip and the toolbar visible.
if(foldedCases[key]){collapse.dataset.folded='true';collapse.textContent='Развернуть кейс';foldable.hidden=true;}
else collapse.dataset.folded='false';
card.append(actions,heading,history,foldable);$('cases').append(card);renderHistory(record,history);}applyFilter();restoreCaseReplies();}function applyFilter(){for(const card of $('cases').children)card.hidden=!!$('statusFilter').value&&card.dataset.status!==$('statusFilter').value;}
// A WebView case carries the build of its licence; say which one, and when
// it was uploaded, before the tester sends anything.
async function renderApkNote(host,record){host.replaceChildren();const licence=caseLicence(record);if(!licence){host.hidden=true;return;}host.hidden=false;try{const info=await api('/api/webview/apk-for/'+licence);if(!info.available){host.append(el('span',`WebView APK (${licence}): сборка не загружена — файл не прикрепится.`));host.classList.add('warn');return;}host.classList.remove('warn');host.append(el('span',`К сообщению будет прикреплён файл: ${info.filename} · сборка от ${date(info.uploaded_at)}`));}catch(e){host.textContent='Не удалось узнать сборку APK: '+e.message;}}
// A screenshot of the method as the tester sees it. The set picture is the
// default for every case; a case can upload its own and go back to the default.
function imageLabel(record){const image=imageFor(record);if(!image)return 'Картика метода не выбрана — в Slack она не прикрепится.';const source=record.image_source==='case'||(record.image&&record.image.id&&record.image_source!=='set')?'своя картинка кейса':'картинка набора';return `${image.filename} · ${source} · ${date(image.updated_at)}`;}
function renderCaseImage(host,record){host.replaceChildren();const image=imageFor(record);
const head=el('div',undefined,'case-image-head');
if(image){const img=el('img');img.src=imageUrl(image);img.alt='Как метод выглядит на фронте';img.loading='lazy';img.title='Нажмите, чтобы увеличить';img.onclick=()=>img.classList.toggle('zoomed');host.append(img);head.append(el('span',imageLabel(record)));}
else head.append(el('span',imageLabel(record),'muted'));
const buttons=el('div',undefined,'row');
const picker=el('input');picker.type='file';picker.accept='image/png,image/jpeg,image/gif,image/webp';
picker.hidden=true;picker.setAttribute('aria-label','Картинка кейса');
const choose=button(record.image_source==='case'?'Заменить картинку кейса':'Своя картинка для кейса',()=>picker.click());
// A picked file and a pasted picture reach the same upload, so neither path
// depends on a file input being able to accept a File programmatically (a
// DataTransfer cannot be assigned to `input.files` in Chromium).
function saveCaseImage(file){action(async()=>{if(!record.id){await saveWork();const fresh=(cases||[]).find(c=>c.client_key===record.client_key);
if(!fresh||!fresh.id)throw Error('Сначала сохраните кейс');await uploadCaseImage(fresh,file);}else{await uploadCaseImage(record,file);}renderCases();mark();
notice('Картинка кейса сохранена.');});}
picker.onchange=()=>{const file=picker.files&&picker.files[0];picker.value='';if(file)saveCaseImage(file);};
buttons.append(choose,pasteButton(picker,'Вставить картинку кейса из буфера',saveCaseImage));
if(record.image_source==='case'&&record.image_id){buttons.append(button('Вернуть картинку набора',()=>action(async()=>{if(!record.id)return;await api('/api/case-images/cases/'+record.id,'DELETE');record.image_id=null;record.image=setImage?{...setImage}:null;record.image_source=setImage?'set':null;renderCases();mark();notice('Кейс снова использует картинку набора.');}),'ghost'));}
head.append(buttons);host.append(head);}
/** Put an image from the clipboard into a file input's change handler. */
// Paste into a click handler: `clipboard.read()` needs a user gesture, and the
// handler is also the fallback when a file input cannot take a File.
function pasteButton(picker,label,onFile){return button(label,()=>pasteImage(picker,file=>{if(onFile)onFile(file);
else{picker.files=(()=>{const t=new DataTransfer();t.items.add(file);return t.files;})();picker.dispatchEvent(new Event('change'));}}),'ghost');}
async function pasteImage(host,onFile){host&&host.classList&&host.classList.add('pasting');
try{const file=await imageFromClipboard();if(file)onFile(file);else notice('В буфере нет картинки: скопируйте скриншот или файл изображения.',true);}
catch(e){notice(clipboardError(e),true);}finally{host&&host.classList&&host.classList.remove('pasting');}}
/** First image in the clipboard, as a File the uploader already understands. */
async function imageFromClipboard(){if(!navigator.clipboard||!navigator.clipboard.read)throw Error('unsupported');
const items=await navigator.clipboard.read();for(const item of items){for(const type of item.types){
if(!type.startsWith('image/'))continue;const blob=await item.getType(type);
const ext=(type.split('/')[1]||'png').replace('jpeg','jpg').replace('svg+xml','svg');
return new File([blob],'clipboard-'+Date.now()+'.'+ext,{type});}}return null;}
function clipboardError(e){const name=e&&e.name||'';if(name==='NotAllowedError'||/permission|denied|not focused|focus/i.test(String(e&&e.message)))
return 'Браузер не отдал буфер обмена: кликните по странице (окно должно быть в фокусе) и нажмите кнопку ещё раз, либо скопируйте скриншот в буфер заново.';
if(e&&e.message==='unsupported')return 'Браузер не умеет читать буфер обмена в один клик: нажмите в поле выбора файла и вставьте картинку через Ctrl+V (⌘V).';
return 'Не удалось прочитать буфер обмена: '+(e&&e.message||e);}
async function uploadCaseImage(record,file){const body=new FormData();body.append('file',file,file.name);const r=await fetch('/api/case-images/cases/'+record.id,{method:'POST',body});const data=await r.json().catch(()=>null);if(!r.ok)throw Error(data&&typeof data.detail==='string'?data.detail:'Не удалось загрузить картинку');record.image_id=data.id;record.image={id:data.id,filename:data.filename,media_type:data.media_type,size_bytes:data.size_bytes,updated_at:data.updated_at,is_default:false};record.image_source='case';}
async function uploadSetImage(file){if(!currentSet?.id){notice('Сначала сохраните набор: картинка привязывается к сохранённому набору.',true);return;}const body=new FormData();body.append('file',file,file.name);const r=await fetch('/api/case-images/sets/'+currentSet.id+'/default',{method:'POST',body});const data=await r.json().catch(()=>null);if(!r.ok)throw Error(data&&typeof data.detail==='string'?data.detail:'Не удалось загрузить картинку');setImage=data;if(applyImageToAll)for(const c of cases||[])if(c.image_source!=='case'){c.image={...data};c.image_source='set';}renderCases();mark();notice(`Картинка набора сохранена${applyImageToAll?': применена ко всем кейсам без своей картинки':''}.`);}
function renderHistory(record,host){
  host.replaceChildren();
  const gone=removedSends[record.client_key]||[];
  const sends=(record.slack_sends||[]).filter(d=>!gone.includes(d.id));
  if(!sends.length){renderReplies(record,host);return;}
  // Newest first: a case can be sent many times and the latest send is what matters.
  const list=el('div',undefined,'sends');
  list.append(el('small',sends.length===1?'1 отправка':'Отправок: '+sends.length));
  for(const delivery of sends){
    const row=el('p',date(delivery.sent_at)+' · ');
    if(delivery.permalink){
      const a=el('a','Открыть в Slack');
      a.href=delivery.permalink;a.target='_blank';a.rel='noopener noreferrer';
      row.append(a);
    }else{
      row.append(el('span','Ссылка недоступна. '));
      row.append(button('Получить ссылку',()=>action(async()=>{
        await api(`${setPath()}/cases/${record.id}/slack-sends/${delivery.id}/permalink`,'POST');
        await refreshHistory();
        notice('Обновлена история ссылок. Сообщения повторно не отправлялись.');
      })));
    }
    row.append(button('Удалить',()=>action(async()=>{
      if(!confirm('Точно удалить сообщение и весь тред из Slack? Восстановить не получится.'))return;
      try{
        const deleted=await api(`${setPath()}/cases/${record.id}/slack-sends/${delivery.id}`,'DELETE');
        notice(`Удалено из Slack сообщений: ${deleted.deleted_messages}.`);
      }catch(e){
        notice(e.message,true);
        return;
      }
      removedSends[record.client_key]=[...(removedSends[record.client_key]||[]),delivery.id];
      await refreshHistory();
      mark();
    }),'danger'));
    list.append(row);
  }
  host.append(list);
  renderReplies(record,host);
}
// Slack stores a mention as `<@U…>`; the reader must see a person, so each
// reference is replaced by the directory name, or by the bare id if unknown.
function replyPlain(text){return String(text||'').replace(/<@([UW][A-Z0-9]+)(?:\|[^>]*)?>/g,(whole,id)=>slackPeople[id]||id);}
function replyText(reply){
  // A reply that only shared a picture or a clip has no text: the attachment
  // itself is the answer, so the block names what was shared.
  const raw=reply.attachments;
  let attachments=[];
  if(Array.isArray(raw))attachments=raw;
  else if(typeof raw==='string'&&raw){try{attachments=JSON.parse(raw)||[];}catch(e){attachments=[];}}
  const labels=[];
  for(const item of attachments){
    const label=item&&item.kind==='image'?'изображение':item&&item.kind==='video'?'видео':'';
    if(label&&!labels.includes(label))labels.push(label);
  }
  if(!labels.length)return replyPlain(reply.text)||'(без текста)';
  return (reply.text?replyPlain(reply.text)+' ':'')+labels.join(', ');
}
function renderReplies(record,host){
  const groups=new Map();
  // One card shows one case, so its replies are one conversation: every thread
  // the case was sent to is merged into a single block. Splitting per message
  // made a case look like several unrelated threads after a few sends.
  const replies=(record.slack_replies||[]).slice().sort((a,b)=>
    String(a.received_at||'').localeCompare(String(b.received_at||''))||(a.id-b.id));
  if(replies.length)groups.set(record.id??'case',replies);
  for(const replies of groups.values()){
    const unread=replies.some(r=>r.unread);
    const box=el('div',undefined,'slack-replies');
    if(unread)box.dataset.replies='new';
    const head=el('div',undefined,'slack-replies-head');
    head.append(el('strong','Ответы в треде · '+replies.length));
    const ids=replies.map(r=>r.id); // Only these displayed replies are acknowledged.
    const toggle=button(unread?'Отметить как прочитанное':'Отметить как непрочитанное',
      ()=>action(()=>setRepliesRead(record,ids,unread)), 'replies-toggle');
    toggle.dataset.state=unread?'unread':'read';head.append(toggle);box.append(head);
    for(const reply of replies){
      const row=el('p',date(reply.received_at)+' · '+(reply.author_name||reply.author_id||'Slack')+': ');
      if(reply.unread)row.dataset.replies='new';
      // Evidence for the Confluence report: marked in Slack, shown green here.
      if(reply.evidence_at){row.dataset.evidence='yes';row.title='Отмечено в Slack — попадёт в отчёт';}
      row.append(el('span',replyText(reply)));box.append(row);
    }
    host.append(box);
  }
}
function hasNews(record){return (record.slack_replies||[]).some(r=>r.unread);}
function paintCaseReplies(record,card){
  if(!card)return;
  const count=(record.slack_replies||[]).filter(r=>r.unread).length;
  card.querySelector('.replies-badge')?.remove();
  if(!count){delete card.dataset.replies;return;}
  card.dataset.replies='new';
  card.querySelector('h3')?.append(el('span',(count>1?`+${count}`:'новый ответ')+' · Slack','replies-badge'));
}
function restoreCaseReplies(){
  for(const record of cases||[]){
    const card=document.querySelector(`[data-case-id="${record.id}"]`);
    paintCaseReplies(record,card);
    const host=card?.querySelector('.slack-history');if(host)renderHistory(record,host);
  }
}
function restoreTaskReplies(){listTasks().catch(e=>notice(e.message,true));}
async function setRepliesRead(record,ids,read){
  const set=currentSet;
  const replies=await api(`${setPath()}/cases/${record.id}/reply-read`,'POST',{reply_ids:ids,read});
  if(currentSet===set){record.slack_replies=replies;restoreCaseReplies();}
  await refreshReplies();
}
/**
 * Read/unread every reply of the open ticket in one request.
 *
 * The single-thread toggle acknowledges only what that thread displays. This
 * one is ticket-wide on purpose: it is the "I am done with this ticket" action,
 * and the server still scopes it to the owner's replies.
 */
async function markTaskReplies(read){
  const owner=currentSet?.task_id??task?.id;
  if(!owner){notice('Сначала откройте сохранённую задачу.',true);return;}
  const total=(cases||[]).reduce((sum,record)=>sum+(record.slack_replies||[]).length,0);
  if(!total){notice('В этой задаче нет ответов в тредах Slack.');return;}
  const result=await api(`/api/tasks/${owner}/replies/read-state`,'POST',{read});
  notice(read
    ? `Отмечено прочитанным: ответов ${result.replies}.`
    : `Отмечено непрочитанным: ответов ${result.replies}.`);
  await refreshReplies();
}
let replyTimer=null,replyStream=null,replyRefresh=null,replyRefreshAgain=false;
async function refreshReplies(){
  if(replyRefresh){replyRefreshAgain=true;return replyRefresh;}
  replyRefresh=(async()=>{
    do{
      replyRefreshAgain=false;
      const set=currentSet;
      if(set){
        const result=await api(`/api/tasks/${set.task_id}/sets/${set.id}`);
        if(currentSet===set){
          for(const record of cases||[]){
            const fresh=result.cases.find(c=>c.id===record.id);
            if(fresh)record.slack_replies=fresh.slack_replies;
          }
          restoreCaseReplies();
        }else replyRefreshAgain=true;
      }
      await listTasks();
    }while(replyRefreshAgain);
  })();
  try{await replyRefresh;}finally{replyRefresh=null;}
}
async function refreshHistory(){
  if(!currentSet)return;
  const set=currentSet,result=await api(setPath());
  if(currentSet!==set)return;
  for(const c of cases||[])c.slack_sends=result.cases.find(r=>r.id===c.id)?.slack_sends||[];
  await refreshReplies();
}
function startReplyPolling(){
  if(replyTimer)return;
  // Reconcile even when SSE appears open; also covers sleep, queue loss and other tabs.
  replyTimer=setInterval(()=>{if(!document.hidden)refreshReplies().catch(e=>notice(e.message,true));},30000);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)refreshReplies().catch(e=>notice(e.message,true));});
  startReplyStream();
}
function startReplyStream(){
  if(replyStream||typeof EventSource==='undefined')return;
  replyStream=new EventSource('/api/tasks/reply-stream');
  replyStream.onmessage=()=>refreshReplies().catch(e=>notice(e.message,true));
  replyStream.onopen=()=>refreshReplies().catch(e=>notice(e.message,true));
}
/**
 * Header of a manually added case, built by the generator from its own tables.
 * The workspace cannot compute currency or platform: they come from the region
 * and wallet data that only the generator page holds.
 */
function caseHeader(){
// Only the request header: the generator also appends the step list and the
// video request, which the tester writes by hand for a case added here.
const generated=(gen&&gen.caseText?gen.caseText():'').split('\n\n')[0].trimEnd();
return (generated||'Cashdesk payment request:')+'\n\n\n';
}
function requestTextFor(title){
// The Slack notice always carries the request line and the case name; a case
// added here started with an empty field, so the thread lost both.
const payout=(currentSet&&currentSet.operation)==='payout';
let base='Просьба провести тест '+(payout?'выплаты':'депозита')+'.';
try{const language=gen&&gen.snapshot?gen.snapshot().language:'ru';if(language==='en')base='Please perform the test '+(payout?'payout':'deposit')+'.';else if(language==='uk')base='Просимо провести тест '+(payout?'виплати':'депозиту')+'.';}catch(_){/* keep the Russian line */}
return [base,title].filter(Boolean).join('\n');}
/** Track the case name in the Slack request until the operator rewrites it. */
function syncRequestText(record,request){
const current=request.value||'';
// Only the generated two lines follow the name; anything longer was typed by a person.
if(current.split('\n').length>2)return;
record.request_text=requestTextFor(record.title||'');request.value=record.request_text;}
function addCase(){
if(!gen)return;
const title='Новый кейс';
const record={client_key:uuid(),title,text:caseHeader(),comment:'',request_text:requestTextFor(title),status:'Not tested',qa_comment:'',bug_links:[],transaction_id:'',test_account_id:null};
cases=[...(cases||[]),record];
renderCases();mark();
const cards=$('cases').children;const node=cards[cards.length-1];if(node){node.scrollIntoView({block:'center'});const heading=node.querySelector('h3');if(heading)heading.focus();}
notice('Кейс добавлен. Текст взят из генератора; шаги и остальное заполните вручную.');}
function send(keys,{marked=false}={}){action(async()=>{await saveWork();const selected=cases.filter(c=>keys.includes(c.client_key));const mentions=mentionValues();
// A second click while Slack is still posting would duplicate every case:
// the button stays disabled for the whole request, not only the fetch.
if(Date.now()-lastSlackSend<15000&&!confirm('Предыдущая отправка была меньше 15 секунд назад.\n\nОтправить ещё раз? Кейсы появятся в канале повторно.')){return;}
// The one place people for tags live is the panel above. Empty means nobody
// is notified, so ask before a case lands in the channel with no tag at all.
if(!mentions.length&&!confirm('В «Люди для тегов в Slack» никого нет.\n\nОтправить в Slack без тегов? Кейс попадёт в канал, но никто не получит уведомление.')){notice('Отправка отменена: добавьте людей для тегов и отправьте снова.');return;}
try{notice('Отправка в Slack…');const result=await api('/slack/send-cases','POST',{region:currentSet.region,operation:currentSet.operation,mention_users:mentions,cases:selected.map(c=>({case_ids:[c.id],title:c.title,text:c.text,comment:c.comment,request_text:(c.request_text&&c.request_text.trim())||requestTextFor(c.title),licence:caseLicence(c),image_id:imageFor(c)?.id||null}))});lastSlackSend=Date.now();notice(`В Slack отправлено кейсов: ${result.sent}.`);if(marked)selectedCases.clear();}catch(e){notice(e.message+' Автоматического повтора отправки не будет. Проверьте историю перед новой отправкой.',true);}finally{await refreshHistory();}});}
$('saveWork').onclick=$('saveCurrent').onclick=()=>action(saveWork);$('copyTask').onclick=()=>action(copyTask);$('newTask').onclick=()=>action(()=>newDraft());$('addAccount').onclick=event=>{event.preventDefault();event.stopPropagation();accounts.push({id:null,name:'Юзер '+(accounts.length+1),account_id:'',login:'',password:'',kind:'main'});renderAccounts();mark();};$('sendSet').onclick=()=>send((cases||[]).map(c=>c.client_key));
$('sendMarked').onclick=()=>action(async()=>{
  const keys=[...selectedCases].filter(key=>(cases||[]).some(c=>c.client_key===key));
  if(!keys.length){notice('Отметьте хотя бы один кейс галочкой «Отметить».',true);return;}
  notice(`В Slack отправляется отмеченных кейсов: ${keys.length}.`);
  await send(keys,{marked:true});
});$('addCase').onclick=()=>addCase();$('statusFilter').onchange=applyFilter;
// One button for the whole ticket: a finished ticket has no single thread to
// click, and every case is acknowledged together.
$('markAllRead').onclick=()=>action(()=>markTaskReplies(true));
$('markAllUnread').onclick=()=>action(()=>markTaskReplies(false));
$('search').oninput=()=>listTasks().catch(e=>notice(e.message,true));// The sidebar filters are a preference, not task data: the browser keeps them
// so a reload does not silently bring finished tasks back into the list.
function restoreOnlyActive(){try{const saved=localStorage.getItem('qahelper.onlyActive');if(saved!==null)$('onlyActive').checked=saved==='true';}catch(e){/* storage blocked */}}
// Collapsed panels are a reading preference as well: a panel the operator shut
// stays shut on reload, whichever section it belongs to.
function panelKey(id){return 'qahelper.panel.'+id;}
function rememberPanels(){for(const panel of document.querySelectorAll('details[id]')){
try{const saved=localStorage.getItem(panelKey(panel.id));if(saved!==null)panel.open=saved==='true';}catch(e){/* storage blocked */}
panel.addEventListener('toggle',()=>{try{localStorage.setItem(panelKey(panel.id),String(panel.open));}catch(e){}});}}
$('onlyActive').onchange=()=>{try{localStorage.setItem('qahelper.onlyActive',String($('onlyActive').checked));}catch(e){}listTasks().catch(e=>notice(e.message,true));};$('toggleStatus').onclick=()=>action(async()=>{if(!task)return;const result=await api(`/api/tasks/${task.id}/status`,'POST',{});task.status=result.status;showTask();await listTasks();notice(result.status==='done'?'Задача помечена как done.':'Задача снова активна.');});for(const id of ['jiraId','taskTitle'])$(id).oninput=mark;
$('addMention').onclick=()=>{const region=mentionRegion();if(!Object.hasOwn(mentionEdits,region))mentionEdits[region]=[];mentionEdits[region].push('');renderMentions();mark();};
$('resetMentions').onclick=()=>action(async()=>{await loadMentions();const region=mentionRegion();mentionEdits[region]=(directory[region]||[]).slice();renderMentions();mark();});
$('deleteTask').onclick=()=>action(async()=>{if(!confirm('Точно удалить задачу со всеми кейсами без возможности восстановления?'))return;await api(`/api/tasks/${task.id}`,'DELETE');await newDraft(false);});

async function slackStatus(){const status=await api('/api/slack-status');$('slackStatus').textContent=status.connected?'Slack подключён':'Slack не подключён';}
window.addEventListener('focus',()=>slackStatus().catch(()=>{}));document.addEventListener('input',()=>mark());document.addEventListener('change',()=>mark());window.addEventListener('beforeunload',e=>{if(busy||(gen&&dirty())){e.preventDefault();e.returnValue='';}});

// --- WebView APK library ---------------------------------------------------
const LICENCE_NAMES={com:'COM',pinco:'Pinco',zazino:'Zazino'};
// The panel shows the result itself; the status line is only for problems.
function apkProblem(message){const box=$('apkStatus');box.textContent=message;box.hidden=!message;}
async function loadApks(){const data=await api('/api/webview/apks');const host=$('apkList');host.replaceChildren();
for(const row of data.licences){const box=el('div',undefined,'apk-row');box.append(el('strong',LICENCE_NAMES[row.licence]||row.licence));
if(row.uploaded_at){const link=el('a','Скачать '+row.filename);link.href='/api/webview/apks/'+row.licence;
box.append(el('span',' · '+date(row.uploaded_at)+' · '+Math.round((row.size_bytes||0)/1024)+' КБ '),link);
box.append(button('Удалить',()=>action(async()=>{if(!confirm('Точно удалить сборку '+(LICENCE_NAMES[row.licence]||row.licence)+'? Тестировщики не смогут её скачать.'))return;
await api('/api/webview/apks/'+row.licence,'DELETE');await loadApks();$('apkStatus').textContent='Сборка удалена.';}),'danger'));}
else box.append(el('span',' · сборка не загружена','muted'));host.append(box);}}
async function loadApkPeople(){const data=await api('/api/webview/people');const host=$('apkPeople');host.replaceChildren();
host.append(el('p','Кого тегать в канале WebView:','muted'));
for(const person of data.people){const row=el('div',undefined,'row');row.append(el('span',(person.name||person.id)+' · '+person.id));
row.append(button('Убрать',()=>action(async()=>{if(!confirm('Точно убрать '+((person.name||'')||person.id)+' из списка для запроса сборки?'))return;await api('/api/webview/people/'+person.id,'DELETE');await loadApkPeople();}),'danger'));host.append(row);}
const [label,input]=field('Добавить человека (ссылка, ID или @username)','');const add=button('Добавить',()=>action(async()=>{
const value=input.value.trim();if(!value)return;await api('/api/webview/people','POST',{entry:value,name:''});input.value='';await loadApkPeople();}),'secondary');
host.append(label,add);}
async function uploadApk(){const file=$('apkFile').files[0];if(!file){apkProblem('Выберите файл APK.');return;}
const body=new FormData();body.append('licence',$('apkLicence').value);body.append('file',file);
const response=await fetch('/api/webview/apks',{method:'POST',body});if(!response.ok){const data=await response.json();throw Error(typeof data.detail==='string'?data.detail:'Не удалось загрузить файл');}
$('apkFile').value='';await loadApks();apkProblem('');}
async function requestBuild(){const licences=[...$('requestLicences').querySelectorAll('input[type="checkbox"]:checked')].map(box=>box.value);
if(!licences.length){apkProblem('Выберите хотя бы одну лицензию.');return;}
const result=await api('/api/webview/request','POST',{licences});
apkProblem('');}
// Two screens share one layout: the task workspace and the WebView builds.
function showScreen(which){const web=which==='webview';$('tasksBlock').hidden=web;$('mainBlock').hidden=web;$('webviewBlock').hidden=!web;$('openWebview').hidden=web;document.querySelector('.layout').classList.toggle('webview-mode',web);}
$('openWebview').onclick=()=>{showScreen('webview');loadApks().catch(e=>apkProblem(e.message));loadApkPeople().catch(()=>{});};
$('closeWebview').onclick=()=>showScreen('tasks');
$('apkUpload').onclick=()=>action(uploadApk);$('requestBuild').onclick=()=>action(requestBuild);
(async()=>{gen=await generatorReady;await gen.ready;gen.configure({beforeGenerate:()=>!cases?.length||confirm('Заменить текущие кейсы новой генерацией? Изменения будут записаны по кнопке «Сохранить».'),onGenerated:generated,onChange:()=>scheduleMentions(),beforeRegionChange:()=>!cases?.length||confirm('Сменить регион и сбросить сгенерированные кейсы?'),onRegionChange:()=>action(async()=>{accounts=await gen.loadAccounts();deletedAccountIds=[];adoptSet(null);renderAccounts();await syncMentions({force:true});notice('Загружены пользователи выбранного региона.');})});restoreOnlyActive();rememberPanels();await newDraft(false);await loadMentions();await slackStatus();startReplyPolling();})().catch(e=>notice(e.message,true));
