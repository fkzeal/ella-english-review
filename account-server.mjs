import R from './rewards.js';
import S from './account-state.js';

export const ACCOUNTS=[
  {id:'ella',name:'Ella',kind:'learner'},{id:'dad',name:'爸爸',kind:'parent'},
  {id:'mom',name:'妈妈',kind:'parent'},{id:'test-1',name:'测试一',kind:'test'},
  {id:'test-2',name:'测试二',kind:'test'},{id:'test-3',name:'测试三',kind:'test'}
];
const encoder=new TextEncoder(),uuid=/^[0-9a-f-]{36}$/;
const hex=bytes=>[...new Uint8Array(bytes)].map(n=>n.toString(16).padStart(2,'0')).join('');
const digest=async text=>hex(await crypto.subtle.digest('SHA-256',encoder.encode(text)));
const identity=q=>JSON.stringify([q.id,q.pointId,q.reviewUnit||null,q.learningTarget||null,q.type,q.prompt,q.passage||null,q.audioText||null,q.options,q.answer,q.active!==false]);
export async function accountCode(secret,id){
  const key=await crypto.subtle.importKey('raw',encoder.encode(secret),{name:'HMAC',hash:'SHA-256'},false,['sign']);
  return hex(await crypto.subtle.sign('HMAC',key,encoder.encode('ella-account-v1:'+id))).slice(0,24);
}
export async function accountSeeds(){
  return ACCOUNTS.map(a=>({...a,codeHash:''}));
}
const iterations=100000;
async function passwordHash(password,salt=hex(crypto.getRandomValues(new Uint8Array(16)))){
  const key=await crypto.subtle.importKey('raw',encoder.encode(password),'PBKDF2',false,['deriveBits']);
  const bits=await crypto.subtle.deriveBits({name:'PBKDF2',hash:'SHA-256',iterations,salt:encoder.encode(salt)},key,256);
  return `pbkdf2-sha256$${iterations}$${salt}$${hex(bits)}`;
}
async function matchesPassword(password,stored){
  if(stored.startsWith('pbkdf2-sha256$')){
    const parts=stored.split('$');
    return parts.length===4&&parts[1]===String(iterations)&&await passwordHash(password,parts[2])===stored;
  }
  return /^[a-f0-9]{64}$/.test(stored)&&await digest(password)===stored;
}
// Also covers a legacy login made between the migration and worker deployment.
async function preserveLegacyBindings(db){
  await db.prepare(`INSERT OR IGNORE INTO account_credentials(account_id,password_hash,initialized_at)
    SELECT a.id,a.code_hash,COALESCE(a.updated_at,strftime('%Y-%m-%dT%H:%M:%fZ','now'))
    FROM accounts a WHERE a.code_hash<>'' AND (a.bundle IS NOT NULL OR a.revision>0 OR
    EXISTS(SELECT 1 FROM account_sessions s WHERE s.account_id=a.id))`).run();
}
function fail(status,message){throw Object.assign(new Error(message),{status});}
const json=(data,status=200)=>new Response(JSON.stringify(data),{status,headers:{'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store','X-Content-Type-Options':'nosniff'}});
async function read(request){
  if(!request.headers.get('content-type')?.startsWith('application/json'))fail(415,'需要 JSON');
  if(Number(request.headers.get('content-length')||0)>12000000)fail(413,'记录超过12MB，请联系家长导出备份');
  const text=await request.text();
  if(text.length>12000000)fail(413,'记录超过12MB，请联系家长导出备份');
  try{return JSON.parse(text);}catch{fail(400,'JSON 无效');}
}
function publicAccount(a){return {id:a.id,name:a.name,kind:a.kind};}
function snapshot(a){return {account:publicAccount(a),revision:a.revision,bundle:a.bundle?JSON.parse(a.bundle):null,updatedAt:a.updated_at};}
async function validateBundle(db,bundle,account,deviceId,previous,migrate){
  try{S.validate(bundle);}catch(e){fail(400,e.message);}
  if(bundle.state.accountId!==account.id)fail(403,'账号与记录不匹配');
  // The stored bank has already passed registration checks. State-only draws
  // need not read and hash every unchanged question again.
  const sameBank=previous&&JSON.stringify(bundle.bank)===JSON.stringify(previous.bank);
  const trusted=sameBank?[]:(await db.prepare(`SELECT q.fingerprint,q.snapshot FROM questions q
    WHERE NOT EXISTS(SELECT 1 FROM account_practice_questions p WHERE p.fingerprint=q.fingerprint)
    OR EXISTS(SELECT 1 FROM account_practice_questions p WHERE p.fingerprint=q.fingerprint AND p.account_id=?)`).bind(account.id).all()).results;
  const qs=new Map();
  for(const q of bundle.bank.questions){
    if(sameBank){qs.set(q.id,{q});continue;}
    const fp=await digest(identity(q));
    let registered=trusted.find(x=>x.fingerprint===fp);
    if(!registered&&q.practiceFor===account.id&&q.active===false&&bundle.bank.questions.find(x=>x.id===q.baseQuestionId)?.active===false){
      registered=trusted.find(x=>{const old=JSON.parse(x.snapshot),candidate={...q};delete candidate.active;return old.id===q.id&&JSON.stringify(candidate)===JSON.stringify(old);});
    }
    if(!registered)fail(422,'题库版本尚未在服务器登记，请先更新正式题库');
    if(q.practiceFor){
      const candidate={...q};if(q.active===false)delete candidate.active;
      if(q.practiceFor!==account.id||bundle.bank.practiceAccountId!==account.id||
        JSON.stringify(q)!==registered.snapshot&&JSON.stringify(candidate)!==registered.snapshot)fail(403,'专属题归属或内容不一致');
    }
    qs.set(q.id,{q,fp});
  }
  for(const q of previous?.bank.questions||[])if(q.practiceFor===account.id&&!qs.has(q.id))fail(409,'同步不能删除专属题，请先合并云端题库');
  const known=new Map((previous?.state.history||[]).map(h=>[h.syncId,h]));
  for(const h of bundle.state.history){
    const prior=known.get(h.syncId),entry=qs.get(h.questionId)||{},q=entry.q;
    if(!q||h.correct!==(h.selected===q.answer))fail(400,'作答与题目答案不一致');
    if(prior){
      if(JSON.stringify(prior)!==JSON.stringify(h))fail(409,'已同步的作答不能改写');
      known.delete(h.syncId);
    }else if(h.recordSource==='live'){
      const fp=entry.fp ||= await digest(identity(q));
      if(h.accountId!==account.id||h.deviceId!==deviceId||!uuid.test(h.eventId||'')||
        h.syncId!=='event-'+h.eventId||h.fingerprint!==fp||
        !Number.isFinite(Date.parse(h.occurredAt))||Date.parse(h.occurredAt)>Date.now()+86400000)fail(400,'新作答来源无效');
    }else if(h.recordSource!=='imported')fail(400,'旧记录须标记为历史迁移');
  }
  if(known.size)fail(409,'同步不能删除已有作答，请合并云端记录后重试');
  // Imported rewards may add old cats, but cannot remove existing earned rewards.
  if(previous){
    for(const key of ['settlements','openings']){
      for(const value of previous.state.rewards?.[key]||[]){
        const match=bundle.state.rewards?.[key].find(x=>x.id===value.id);
        if(!match||JSON.stringify(match)!==JSON.stringify(value))fail(409,'同步不能移除已有星星或猫咪');
      }
    }
  }
  if(!migrate&&(bundle.state.rewards?.openings||[]).some(o=>!previous?.state.rewards?.openings.some(p=>p.id===o.id)))fail(409,'请通过云端宝箱领取新猫咪');
}
export async function handleAccounts(request,env){
  try{
    if(!env.LEARNING_DB||!env.LEARNING_ADMIN_TOKEN)fail(503,'云端账号尚未配置，本机记录保留');
    const db=env.LEARNING_DB,url=new URL(request.url),route=url.pathname.replace(/\/$/,'');
    if(request.method!=='GET'&&request.headers.get('origin')!==url.origin)fail(403,'来源无效');
    const auth=request.headers.get('authorization')||'',now=new Date().toISOString();
    if(route==='/api/accounts/status'&&request.method==='GET'){
      await preserveLegacyBindings(db);
      const accounts=(await db.prepare(`SELECT a.id,a.name,a.kind,c.account_id AS initialized
        FROM accounts a LEFT JOIN account_credentials c ON c.account_id=a.id`).all()).results;
      return json({accounts:accounts.map(a=>({...publicAccount(a),needsSetup:!a.initialized}))});
    }
    if(route==='/api/admin/accounts'){
      if(auth!=='Bearer '+env.LEARNING_ADMIN_TOKEN)fail(401,'管理凭据无效');
      if(request.method!=='GET')fail(405,'方法无效');
      await preserveLegacyBindings(db);
      const accounts=(await db.prepare(`SELECT a.id,a.name,a.kind,a.revision,a.updated_at,
        CASE WHEN c.account_id IS NULL THEN 'needs_setup'
          WHEN c.password_hash LIKE 'pbkdf2-%' THEN 'user_password' ELSE 'legacy_code' END AS passwordMode
        FROM accounts a LEFT JOIN account_credentials c ON c.account_id=a.id`).all()).results;
      return json({accounts});
    }
    if(route==='/api/admin/account-code'){
      if(auth!=='Bearer '+env.LEARNING_ADMIN_TOKEN)fail(401,'管理凭据无效');
      if(request.method!=='POST')fail(405,'方法无效');
      const data=await read(request);
      if(!ACCOUNTS.some(a=>a.id===data.accountId))fail(404,'账号不存在');
      await preserveLegacyBindings(db);
      const credential=await db.prepare('SELECT * FROM account_credentials WHERE account_id=?').bind(data.accountId).first();
      if(!credential)fail(409,'该账号等待首次绑定时设置密码，没有预设登录码');
      if(credential.password_hash.startsWith('pbkdf2-'))fail(409,'该账号使用自行设置的密码，不能导出明文密码');
      return json({accountId:data.accountId,code:await accountCode(env.LEARNING_ADMIN_TOKEN,data.accountId)});
    }
    if(route==='/api/admin/account-records'){
      if(auth!=='Bearer '+env.LEARNING_ADMIN_TOKEN)fail(401,'管理凭据无效');
      if(request.method!=='GET')fail(405,'方法无效');
      const id=url.searchParams.get('accountId');
      const account=await db.prepare('SELECT * FROM accounts WHERE id=?').bind(id||'ella').first();
      if(!account)fail(404,'账号不存在');
      const bundle=account.bundle?JSON.parse(account.bundle):null;
      const approved=url.searchParams.get('generation')==='true';
      const records=(bundle?.state.history||[]).filter(h=>!approved||(account.kind==='learner'&&h.recordSource==='live'&&h.accountId===account.id));
      return json({account:publicAccount(account),revision:account.revision,records});
    }
    if(route==='/api/admin/account-inspect'){
      if(auth!=='Bearer '+env.LEARNING_ADMIN_TOKEN)fail(401,'管理凭据无效');
      if(request.method!=='GET')fail(405,'方法无效');
      const id=url.searchParams.get('accountId');
      if(!ACCOUNTS.some(a=>a.id===id))fail(400,'请明确指定有效账号');
      const account=await db.prepare('SELECT * FROM accounts WHERE id=?').bind(id).first();
      if(!account)fail(404,'账号不存在');
      // Browser installations, not inferred physical models. Never expose session
      // tokens, credential hashes, or records from other accounts.
      const devices=(await db.prepare(`SELECT s.device_id AS deviceId,
        MIN(s.created_at) AS firstBoundAt,MAX(s.created_at) AS lastBoundAt,
        MAX(s.expires_at) AS expiresAt,COUNT(*) AS sessionCount,d.name AS name
        FROM account_sessions s LEFT JOIN devices d ON d.id=s.device_id
        WHERE s.account_id=? AND s.expires_at>?
        GROUP BY s.device_id,d.name ORDER BY firstBoundAt,s.device_id`).bind(id,now).all()).results;
      const bundle=account.bundle?JSON.parse(account.bundle):null;
      // The public bank is already available separately; do not send multiple
      // copies of it (including the sync baseline) in a private diagnosis.
      return json({account:publicAccount(account),revision:account.revision,updatedAt:account.updated_at,
        bankRevision:bundle?.bank.revision??null,state:bundle?.state??null,devices});
    }
    if(route==='/api/accounts/login'&&request.method==='POST'){
      const data=await read(request);
      const accountId=typeof data.accountId==='string'?data.accountId:'';
      const rateKey=await digest((request.headers.get('cf-connecting-ip')||'local')+'|'+accountId);
      const nowMs=Date.now();
      const rate=await db.prepare(`INSERT INTO account_login_limits(key,attempts,reset_at) VALUES(?,1,?)
        ON CONFLICT(key) DO UPDATE SET attempts=CASE WHEN reset_at<=? THEN 1 ELSE attempts+1 END,
        reset_at=CASE WHEN reset_at<=? THEN excluded.reset_at ELSE reset_at END RETURNING attempts,reset_at`)
        .bind(rateKey,nowMs+900000,nowMs,nowMs).first();
      if(rate.attempts>10)fail(429,'尝试次数较多，请15分钟后再试');
      const account=await db.prepare('SELECT * FROM accounts WHERE id=?').bind(accountId).first();
      if(!account||typeof data.code!=='string'||!uuid.test(data.deviceId||''))fail(401,'账号或密码不正确');
      const password=data.code.trim();
      if(!password||password.length>128)fail(400,'请输入1至128个字符的密码');
      await preserveLegacyBindings(db);
      let credential=await db.prepare('SELECT * FROM account_credentials WHERE account_id=?').bind(accountId).first();
      const token=hex(crypto.getRandomValues(new Uint8Array(32)));
      const tokenHash=await digest(token);
      const expiresAt=new Date(nowMs+180*86400000).toISOString();
      if(!credential){
        if(data.initialize!==true)fail(409,'该账号尚未设置密码，请刷新页面后首次设置并绑定');
        const hash=await passwordHash(password);
        // One transaction wins the account claim and creates its first session.
        // A competing request can neither overwrite the password nor obtain a session.
        const results=await db.batch([
          db.prepare(`INSERT OR IGNORE INTO account_credentials(account_id,password_hash,initialized_at)
            SELECT id,?,? FROM accounts WHERE id=? AND bundle IS NULL AND revision=0
            AND NOT EXISTS(SELECT 1 FROM account_sessions WHERE account_id=?)`)
            .bind(hash,now,accountId,accountId),
          db.prepare(`INSERT INTO account_sessions(token_hash,account_id,device_id,created_at,expires_at)
            SELECT ?,account_id,?,?,? FROM account_credentials WHERE account_id=? AND password_hash=?`)
            .bind(tokenHash,data.deviceId,now,expiresAt,accountId,hash)
        ]);
        if(results[1].meta.changes)return json({...snapshot(account),token,expiresAt});
        await preserveLegacyBindings(db);
        credential=await db.prepare('SELECT * FROM account_credentials WHERE account_id=?').bind(accountId).first();
      }
      if(!credential||!await matchesPassword(password,credential.password_hash))fail(401,'账号或密码不正确，请使用这个账号首次绑定时设置的密码');
      await db.prepare('INSERT INTO account_sessions(token_hash,account_id,device_id,created_at,expires_at) VALUES(?,?,?,?,?)')
        .bind(tokenHash,account.id,data.deviceId,now,expiresAt).run();
      return json({...snapshot(account),token,expiresAt});
    }
    const session=auth.startsWith('Bearer ')?await db.prepare('SELECT * FROM account_sessions WHERE token_hash=? AND expires_at>?').bind(await digest(auth.slice(7)),now).first():null;
    if(!session||session.device_id!==request.headers.get('x-device-id'))fail(401,'请重新输入账号密码；本机记录仍保留');
    const account=await db.prepare('SELECT * FROM accounts WHERE id=?').bind(session.account_id).first();
    if(route==='/api/accounts/state'&&request.method==='GET')return json(snapshot(account));
    if(route==='/api/accounts/open'&&request.method==='GET'){
      const operationId=url.searchParams.get('operationId');
      if(!uuid.test(operationId||''))fail(400,'宝箱操作编号无效');
      const receipt=await db.prepare('SELECT * FROM account_operations WHERE account_id=? AND operation_id=?').bind(account.id,operationId).first();
      if(!receipt?.result)return json({processed:false});
      const current=await db.prepare('SELECT * FROM accounts WHERE id=?').bind(account.id).first();
      return json({processed:true,...snapshot(current),result:JSON.parse(receipt.result)});
    }
    if(route==='/api/accounts/logout'&&request.method==='POST'){
      await db.prepare('DELETE FROM account_sessions WHERE token_hash=?').bind(session.token_hash).run();
      return json({loggedOut:true});
    }
    if((route==='/api/accounts/state'||route==='/api/accounts/open')&&request.method==='POST'){
      const data=await read(request);
      if(!uuid.test(data.operationId||'')||!Number.isSafeInteger(data.revision)||data.revision<0)fail(400,'同步版本或操作编号无效');
      const payloadHash=await digest(JSON.stringify(data));
      const previous=await db.prepare('SELECT * FROM account_operations WHERE account_id=? AND operation_id=?').bind(account.id,data.operationId).first();
      if(previous){
        if(previous.payload_hash!==payloadHash)fail(409,'重试的操作内容不一致');
        const current=await db.prepare('SELECT * FROM accounts WHERE id=?').bind(account.id).first();
        return json({...snapshot(current),result:previous.result?JSON.parse(previous.result):null});
      }
      if(data.revision!==account.revision)fail(409,'另一台设备刚刚同步，请合并后重试');
      let bundle,result=null;
      if(route==='/api/accounts/open'){
        if(!account.bundle)fail(409,'请先同步学习记录');
        const previousBundle=JSON.parse(account.bundle);
        if(data.state!==undefined&&(!data.state||typeof data.state!=='object'||Array.isArray(data.state)||data.bundle))
          fail(400,'宝箱学习记录格式无效');
        bundle=data.state?{...previousBundle,state:data.state}:data.bundle||previousBundle;
        if(data.state||data.bundle)await validateBundle(db,bundle,account,session.device_id,previousBundle,false);
        try{result=R.open(bundle.state,data.operationId,()=>crypto.getRandomValues(new Uint32Array(1))[0]/4294967296);}
        catch(e){fail(409,e.message);}
      }else{
        bundle=data.bundle;
        if(!bundle||typeof bundle!=='object')fail(400,'缺少学习记录');
        await validateBundle(db,bundle,account,session.device_id,account.bundle?JSON.parse(account.bundle):null,data.migrate===true);
      }
      const text=JSON.stringify(bundle);
      if(text.length>12000000)fail(413,'学习记录超过容量，请联系家长导出备份');
      const results=await db.batch([
        db.prepare('UPDATE accounts SET bundle=?,revision=revision+1,updated_at=?,last_operation=? WHERE id=? AND revision=?')
          .bind(text,now,data.operationId,account.id,data.revision),
        db.prepare(`INSERT OR IGNORE INTO account_operations(account_id,operation_id,payload_hash,result)
          SELECT id,?,?,? FROM accounts WHERE id=? AND last_operation=?`)
          .bind(data.operationId,payloadHash,result?JSON.stringify(result):null,account.id,data.operationId)
      ]);
      if(!results[0].meta.changes){
        // An aborted HTTP request can still commit while its identical retry
        // is in flight. Return that receipt, never misreport it as a new draw.
        const receipt=await db.prepare('SELECT * FROM account_operations WHERE account_id=? AND operation_id=?').bind(account.id,data.operationId).first();
        if(receipt?.payload_hash===payloadHash){
          const current=await db.prepare('SELECT * FROM accounts WHERE id=?').bind(account.id).first();
          return json({...snapshot(current),result:receipt.result?JSON.parse(receipt.result):null});
        }
        fail(409,'另一台设备刚刚同步，请合并后重试');
      }
      return json({...snapshot({...account,bundle:text,revision:account.revision+1,updated_at:now}),result});
    }
    fail(404,'接口不存在');
  }catch(error){return json({error:error.status?error.message:'云端暂时未能同步，本机记录仍保留'},error.status||503);}
}
