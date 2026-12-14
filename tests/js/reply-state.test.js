import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {JSDOM} from 'jsdom';
const src=fs.readFileSync(new URL('../../app/static/workspace.js',import.meta.url),'utf8');
const replyCode=src.slice(src.indexOf('function replyPlain('),src.indexOf('/**\n * Header of a manually added case'));
const adoptCode=src.slice(src.indexOf('function adoptSet('),src.indexOf('async function listSets('));
const listCode=src.slice(src.indexOf('async function listTasks('),src.indexOf('function adoptSet('));
function fixture(){
  const dom=new JSDOM('<div id="tasks"></div><input id="search"><input id="onlyActive" type="checkbox"><div id="cases"></div>');
  const ctx=vm.createContext({document:dom.window.document,console,structuredClone,
    notices:[],apiCalls:[],taskRows:[{id:7,title:'Current',unread_count:1},{id:8,title:'Other',unread_count:2}],
    async api(path,method,body){ctx.apiCalls.push({path,method,body});return ctx.taskRows;}});
  vm.runInContext(`let task={id:7},currentSet=null,cases=[],searchRevision=0,setImage,generationKey,removedSends;
    const $=id=>document.getElementById(id),date=v=>v,uuid=()=>"key";
    const notice=m=>notices.push(m),action=fn=>fn(),setPath=()=>'/api/tasks/7/sets/2';
    function el(tag,text,cls){const n=document.createElement(tag);if(text)n.textContent=text;if(cls)n.className=cls;return n;}
    function button(text,fn,cls){const n=el('button',text,cls);n.onclick=fn;return n;}
    function linkAccounts(){} function renderMentions(){} function renderCaseShots(){} async function loadMentions(){}
    function renderHistory(record,host){host.replaceChildren();renderReplies(record,host);}
    function renderCases(){document.getElementById('cases').replaceChildren();for(const c of cases||[]){
      const card=el('div');card.dataset.caseId=c.id;card.append(el('h3',c.title),el('div','','slack-history'));document.getElementById('cases').append(card);}}
  `+replyCode+adoptCode+listCode,ctx);
  return {ctx,doc:dom.window.document,run:code=>vm.runInContext(code,ctx)};
}
const snapshot={id:2,task_id:7,cases:[{id:36,title:'Case',slack_replies:[
  {id:1,channel:'C',thread_ts:'1',ts:'2',text:'Unread',unread:true},
  {id:2,channel:'C',thread_ts:'3',ts:'4',text:'Read',unread:false}]}]};
test('unread reply, thread and case survive save/adopt and a fresh page',()=>{
  for(let page=0;page<2;page++){
    const f=fixture();f.ctx.saved=structuredClone(snapshot);
    for(let save=0;save<2;save++){
      f.run('adoptSet(structuredClone(saved))');
      assert.equal(f.doc.querySelectorAll('.replies-badge').length,1);
      assert.equal(f.doc.querySelectorAll('.slack-replies[data-replies="new"]').length,1);
      assert.equal(f.doc.querySelectorAll('p[data-replies="new"]').length,1);
      assert.equal(f.ctx.apiCalls.length,0); // Rendering never acknowledges anything.
    }
  }
});
test('sidebar highlights other tasks from server counts',async()=>{
  const f=fixture();await f.run('listTasks()');
  assert.equal(f.doc.querySelectorAll('#tasks [data-replies="new"]').length,2);
});
test('explicit read captures the reply IDs displayed in the case block',async()=>{
  const f=fixture();f.ctx.saved=structuredClone(snapshot);f.run('adoptSet(saved)');
  f.run('setRepliesRead=async(record,ids,read)=>{apiCalls.push({ids,read});}');
  await f.doc.querySelector('.replies-toggle').onclick();
  assert.deepEqual(Array.from(f.ctx.apiCalls[0].ids),[1,2]);
  assert.equal(f.ctx.apiCalls[0].read,true);
});
test('read server state removes all highlights on redraw',()=>{
  const f=fixture();f.ctx.saved=structuredClone(snapshot);f.run('adoptSet(saved)');
  f.run('saved.cases[0].slack_replies.forEach(r=>r.unread=false);adoptSet(saved)');
  assert.equal(f.doc.querySelectorAll('[data-replies="new"]').length,0);
});
test('a reply that only shared a picture is labelled as an image',()=>{
  const f=fixture();
  f.ctx.saved={id:2,task_id:7,cases:[{id:36,title:'Case',slack_replies:[
    {id:1,channel:'C',thread_ts:'1',ts:'2',text:'',unread:false,
     attachments:[{kind:'image',name:'shot.png'}]}]}]};
  f.run('adoptSet(saved)');
  assert.equal(f.doc.querySelector('.slack-replies p span').textContent,'изображение');
});
test('a reply that only shared a clip is labelled as video',()=>{
  const f=fixture();
  f.ctx.saved={id:2,task_id:7,cases:[{id:36,title:'Case',slack_replies:[
    {id:1,channel:'C',thread_ts:'1',ts:'2',text:'',unread:false,
     attachments:'[{"kind":"video","name":"flow.mp4"}]'}]}]};
  f.run('adoptSet(saved)');
  assert.equal(f.doc.querySelector('.slack-replies p span').textContent,'видео');
});
test('a reply with text keeps the text and names the attachment after it',()=>{
  const f=fixture();
  f.ctx.saved={id:2,task_id:7,cases:[{id:36,title:'Case',slack_replies:[
    {id:1,channel:'C',thread_ts:'1',ts:'2',text:'Смотри скрин',unread:false,
     attachments:[{kind:'image'},{kind:'video'}]}]}]};
  f.run('adoptSet(saved)');
  assert.equal(f.doc.querySelector('.slack-replies p span').textContent,'Смотри скрин изображение, видео');
});
test('a reply without files keeps the previous placeholder',()=>{
  const f=fixture();
  f.ctx.saved={id:2,task_id:7,cases:[{id:36,title:'Case',slack_replies:[
    {id:1,channel:'C',thread_ts:'1',ts:'2',text:'',unread:false}]}]};
  f.run('adoptSet(saved)');
  assert.equal(f.doc.querySelector('.slack-replies p span').textContent,'(без текста)');
});
test('replies from several threads of one case render as a single block',async()=>{
  const f=fixture();f.ctx.saved=structuredClone(snapshot);
  f.ctx.saved.cases[0].slack_replies.forEach((r,i)=>{r.thread_id=100+i;r.channel='C';r.thread_ts='1';});
  f.run('adoptSet(saved)');
  assert.equal(f.doc.querySelectorAll('.slack-replies').length,1);
  assert.equal(f.doc.querySelector('.slack-replies-head strong').textContent,'Ответы в треде · 2');
  f.run('setRepliesRead=async(record,ids,read)=>{apiCalls.push({ids,read});}');
  await f.doc.querySelector('.replies-toggle').onclick();
  assert.deepEqual(Array.from(f.ctx.apiCalls[0].ids),[1,2]);
});
test('a reply marked as evidence is highlighted green in the block', async () => {
  const f = fixture();
  f.ctx.saved = { id: 2, task_id: 7, cases: [{ id: 36, title: 'Case', slack_replies: [
    { id: 1, channel: 'C', thread_ts: '1', ts: '2', text: 'proof', unread: true, evidence_at: '2026-12-09T10:00:00' },
    { id: 2, channel: 'C', thread_ts: '1', ts: '3', text: 'chat', unread: true }] }] };
  f.run('adoptSet(saved)');
  const rows = [...f.doc.querySelectorAll('.slack-replies p')];
  assert.equal(rows.length, 2);
  // Green is the evidence marker; the unread marker stays on both rows as data.
  assert.equal(rows[0].dataset.evidence, 'yes');
  assert.equal(rows[1].dataset.evidence, undefined);
  assert.deepEqual(rows.map(r => r.dataset.replies), ['new', 'new']);
});
