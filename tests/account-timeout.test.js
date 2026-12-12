const {test}=require('node:test'),assert=require('node:assert/strict');
const {webcrypto:crypto}=require('node:crypto');
const Sync=require('../account-sync');

test('account login waits 30 seconds and reports a Chinese timeout without binding or replacing local progress',async t=>{
  t.mock.timers.enable({apis:['setTimeout']});
  const records=new Map(),bundle={state:{history:[{id:'local-progress'}]}};
  let signal,applied=false;
  const client=Sync.create({
    storage:{getItem:key=>records.get(key)||null,setItem:(key,value)=>records.set(key,value)},
    crypto,enabled:true,getBundle:()=>bundle,applyBundle:async()=>{applied=true;},
    fetch:async(url,options)=>{
      signal=options.signal;
      return new Promise((resolve,reject)=>{
        signal.addEventListener('abort',()=>reject(Object.assign(new Error('Fetch is aborted'),{name:'AbortError'})),{once:true});
      });
    }
  });
  const pending=client.login('ella','fixture-password');
  const rejected=assert.rejects(pending,{name:'AbortError',message:'连接超时，请稍后重试'});
  await new Promise(resolve=>setImmediate(resolve));
  t.mock.timers.tick(7000);
  assert.equal(signal.aborted,false);
  t.mock.timers.tick(22999);
  assert.equal(signal.aborted,false);
  t.mock.timers.tick(1);
  await rejected;
  assert.equal(client.view().error,'连接超时，请稍后重试');
  assert.equal(client.view().busy,false);
  assert.equal(client.view().account,null);
  assert.equal(applied,false);
  assert.deepEqual(bundle.state.history,[{id:'local-progress'}]);
});
test('user actions interrupt only automatic synchronization and leave local work available for retry',async()=>{
  const E=require('../engine'),bank=require('../question-bank.json');
  const state=E.emptyState();E.syncBatches(bank,state);state.accountId='ella';
  const bundle={bank,state,baseline:JSON.stringify(bank)};
  const records=new Map([[Sync.KEY,JSON.stringify({id:'ella',name:'Ella',token:'test'})]]);
  let signal,started,active=true,calls=0;
  const ready=()=>new Promise(resolve=>{started=resolve;});
  const client=Sync.create({
    storage:{getItem:key=>records.get(key)||null,setItem:(key,value)=>records.set(key,value)},
    crypto,enabled:true,isActive:()=>active,getBundle:()=>bundle,applyBundle:async()=>assert.fail('cancelled request must not replace local work'),
    fetch:async(url,options)=>{
      calls++;signal=options.signal;started();
      return new Promise((resolve,reject)=>signal.addEventListener('abort',()=>reject(Object.assign(new Error('aborted'),{name:'AbortError'})),{once:true}));
    }
  });
  client.markDirty();
  active=false;assert.equal(await client.sync({background:true}),false);assert.equal(calls,0);
  assert.equal(await client.sync(),false);assert.equal(calls,0,'a closing page cannot start a later request from an explicit sync either');
  active=true;
  let began=ready(),pending=client.sync({background:true});await began;
  client.interruptBackground();
  assert.equal(await pending,false);assert.equal(signal.aborted,true);
  assert.equal(client.view().error,'');assert.equal(client.view().busy,false);assert.equal(client.view().dirty,true);
  began=ready();pending=client.sync();await began;
  client.interruptBackground();assert.equal(signal.aborted,false,'explicit sync remains explicit');
  // Abort via the captured fetch callback rather than waiting for the real timeout.
  signal.dispatchEvent(new Event('abort'));
  assert.equal(await pending,false);
  assert.match(client.view().error,/连接超时/);
});
