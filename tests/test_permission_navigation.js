// Exercise application boot, navigation, login, event bindings and fetch together.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../static/js/app.js'), 'utf8');
const tick = () => new Promise(setImmediate);

function browser(saved = {}, clock = {now: Date.now()}, tabStorage = {}, navigator = {locks:{request:(_name, operation)=>operation()}}, autoServerLogout = true, registrationEnabled = true) {
    const nodes = new Map(), calls = [], timeouts = new Map(), intervals = new Map(), tabs = [], popups = [];
    let timer = 0;
    function element() {
        const events = {}, classes = new Set();
        let html = '', text = '';
        return {value:'', dataset:{}, style:{}, parentElement:{}, children:[],
            closest(){return null;},getAttribute(){return null;},
            get innerHTML(){return html;}, set innerHTML(value){
                html=value;text='';
                this.selects=[...String(value).matchAll(/<select[^>]*data-app-id="([^"]+)"[^>]*data-initial="([^"]+)"[^>]*>/g)]
                    .map(match=>({dataset:{appId:match[1],initial:match[2]},value:match[2],disabled:match[0].includes('disabled')}));
            },
            get textContent(){return text;}, set textContent(value){text=String(value);html=text;this.children=[];},
            classList:{add:v=>classes.add(v), remove:v=>classes.delete(v), contains:v=>classes.has(v),
                toggle:(v,force)=>force?classes.add(v):classes.delete(v)},
            addEventListener(type,fn){(events[type] ||= []).push(fn);},
            fire(type,event={}){return Promise.all((events[type]||[]).map(fn=>fn({type,preventDefault(){},...event})));},
            querySelector(){return null;}, querySelectorAll(){return this.selects||[];}, setAttribute(k,v){this[k]=v;},
            appendChild(el){this.children.push(el);}, append(...els){this.children.push(...els);},
            replaceChildren(...els){this.children=[...els];}, remove(){}, focus(){}, close(){this.open=false;}, showModal(){this.open=true;},
        };
    }
    function node(id) {if (!nodes.has(id)) nodes.set(id, element());return nodes.get(id);}
    const forms = {
        'login-form':['login-username','login-password'],
        'register-form':['reg-username','reg-password','reg-display'],
        'change-password-form':['cp-old','cp-new','cp-confirm'],
        'create-user-form':['cu-username','cu-password','cu-display','cu-role'],
    };
    for (const [form, fields] of Object.entries(forms)) {
        node(form).reset = () => fields.forEach(id => { node(id).value = id === 'cu-role' ? 'user' : ''; });
    }
    node('nas-form').elements = Object.fromEntries(
        ['app_id','protocol','host','share','username','password','readonly'].map(name => [name, element()]));
    for (const id of ['create-user-modal','change-password-modal','reset-password-modal']) node(id).classList.add('hidden');
    for (const filter of ['all','running','stopped','error']) tabs.push(Object.assign(element(),{dataset:{filter}}));
    const document = Object.assign(element(), {getElementById:node,createElement:element,
        querySelector:sel=>node(sel.replace(/^#/,'')), querySelectorAll:sel=>sel==='.filter-tab'?tabs:[]});
    const window = Object.assign(element(),{open:()=>{
        const popup={closed:false,href:null,close(){this.closed=true;},location:{replace(url){popup.href=url;}}};
        popups.push(popup);return popup;
    }});
    const storage = {getItem:key=>saved[key],setItem:(key,value)=>saved[key]=value,removeItem:key=>delete saved[key]};
    const ctx={window,document,URL,URLSearchParams,AbortController,confirm:()=>true,location:{origin:'https://platform.test'},
        Date:class extends Date { static now(){return clock.now;} },
        crypto:require('node:crypto').webcrypto, navigator, localStorage:storage,
        sessionStorage:{getItem:key=>tabStorage[key],setItem:(key,value)=>tabStorage[key]=value,removeItem:key=>delete tabStorage[key]},
        setTimeout(fn,ms){timeouts.set(++timer,{fn,ms});return timer;},clearTimeout:id=>timeouts.delete(id),
        setInterval(fn,ms){intervals.set(++timer,{fn,ms});return timer;},clearInterval:id=>intervals.delete(id),
        fetch(url,options){return new Promise((resolve,reject)=>{
            const call = {url, options, reject, reply(body,status=200,headers={}){resolve({ok:status<400,status,headers:{get:key=>headers[key]},json:async()=>body});}};
            if (url === '/api/auth/registration') {
                call.reply({enabled: registrationEnabled});
                return;
            }
            calls.push(call);
            options.signal?.addEventListener('abort',()=>{ if (!call.ignoreAbort) reject(new Error('aborted')); });
            if (autoServerLogout && url.endsWith('/auth/logout')) call.reply({revoked:true});
        })},
    };
    vm.runInNewContext(source,ctx);
    function request(part){const req=calls.findLast(r=>r.url.includes(part));assert.ok(req,part);return req;}
    async function login(role,id){
        node('login-username').value=role;node('login-password').value='password';
        const done=node('login-form').fire('submit');
        request('/auth/login').reply({access_token:'token'+id,user:{id,role,username:role}});await done;
    }
    function fireTimers(ms){clock.now+=ms; for(const [id,t] of [...timeouts]){if(t.ms===ms){timeouts.delete(id);t.fn();}}}
    return {window,document,node,calls,tabs,timeouts,intervals,popups,request,login,fireTimers,storage};
}

test('manual logout keeps browser credentials until server revocation and restores identity on failure', async () => {
    const b = browser({}, {now:Date.now()}, {}, {locks:{request:(_name, operation)=>operation()}}, false);
    await b.login('admin',1);
    const token = b.storage.getItem('token');
    const pending = b.node('btn-logout').fire('click');
    const request = b.request('/auth/logout');
    assert.equal(b.storage.getItem('token'), token, 'credentials remain while server revocation is pending');
    assert.equal(b.node('user-name').textContent, '未登录', 'private document is scrubbed immediately');
    request.reply({detail:'temporary'},503);
    await pending;
    assert.equal(b.storage.getItem('token'), token, 'failed server revocation keeps credentials');
    assert.equal(b.node('user-name').textContent, 'admin', 'failed revocation restores the signed-in identity');
});

test('interface management navigation follows role or explicit interface access', async () => {
    const ordinary = browser();
    await ordinary.login('user', 2);
    assert.equal(ordinary.node('nav-managed-apis').classList.contains('hidden'), true);
    ordinary.request('/managed/access').reply({allowed:true,items:[]});
    await tick();
    assert.equal(ordinary.node('nav-managed-apis').classList.contains('hidden'), false);
    assert.equal(ordinary.node('nav-admin-group').classList.contains('hidden'), true);

    const developer = browser();
    await developer.login('developer', 3);
    assert.equal(developer.node('nav-managed-apis').classList.contains('hidden'), false);
    assert.equal(developer.node('nav-admin-group').classList.contains('hidden'), true);
});

test('manual logout removes browser credentials only after server confirms revocation', async () => {
    const b = browser({}, {now:Date.now()}, {}, {locks:{request:(_name, operation)=>operation()}}, false);
    await b.login('admin',1);
    const pending = b.node('btn-logout').fire('click');
    const request = b.request('/auth/logout');
    assert.ok(b.storage.getItem('token'));
    request.reply({revoked:true});
    await pending;
    assert.equal(b.storage.getItem('token'), undefined);
    assert.equal(b.storage.getItem('user'), undefined);
});

test('administrator self session action uses current-aware user ledger', async () => {
    const b=browser();await b.login('admin',1);
    const button=Object.assign(b.node('self-session-button'),{dataset:{action:'user-sessions',uid:'1'}});
    const opening=b.document.fire('click',{target:{closest:selector=>selector==='[data-action]'?button:null}});
    const request=b.request('/auth/sessions');
    assert.doesNotMatch(request.url,/\/admin\/users/);
    request.reply({items:[{session_id:'sid-current',current:true,device_label:'Current',client_ip:'127.0.0.1'}]});
    await opening;await tick();
    const row=b.node('session-list').children[0];
    assert.equal(row.dataset.sessionState,'current');
    assert.equal(row.children.length,2,'current session cannot be revoked from the ledger');
    b.window.navigate('dashboard');
    assert.equal(b.node('session-dialog').open,false);
    assert.equal(b.node('session-list').children.length,0,'navigation clears private session metadata');
});

test('administrator session refresh 401 clears only the matching authenticated identity', async () => {
    const b=browser();await b.login('admin',1);
    const button=Object.assign(b.node('other-session-button'),{dataset:{action:'user-sessions',uid:'2'}});
    const opening=b.document.fire('click',{target:{closest:selector=>selector==='[data-action]'?button:null}});
    b.request('/admin/users/2/sessions').reply({user_id:2,items:[{session_id:'member-sid',device_label:'Member',client_ip:'10.0.0.2'}]});
    await opening;await tick();
    const revoke=b.node('admin-session-list').children[0].children.at(-1);
    const mutation=revoke.fire('click');
    b.request('/admin/users/2/sessions/member-sid').reply({revoked:true});
    await tick();
    b.request('/admin/users/2/sessions').reply({detail:'revoked actor'},401);
    await mutation;await tick();
    assert.equal(b.node('user-name').textContent,'未登录');
    assert.equal(b.storage.getItem('token'),undefined);
    assert.equal(b.node('admin-session-list').children.length,0);
});

test('closed or replaced administrator session dialog ignores a late response', async () => {
    const b=browser();await b.login('admin',1);
    const action=uid=>Object.assign(b.node('session-button-'+uid),{dataset:{action:'user-sessions',uid:String(uid)}});
    b.document.fire('click',{target:{closest:selector=>selector==='[data-action]'?action(2):null}});
    const old=b.request('/admin/users/2/sessions');old.ignoreAbort=true;
    await b.node('btn-admin-session-close').fire('click');
    b.document.fire('click',{target:{closest:selector=>selector==='[data-action]'?action(3):null}});
    const fresh=b.request('/admin/users/3/sessions');
    fresh.reply({user_id:3,items:[{session_id:'fresh',device_label:'Fresh device'}]});await tick();
    old.reply({user_id:2,items:[{session_id:'old',device_label:'Old private device'}]});await tick();
    const labels=JSON.stringify(b.node('admin-session-list').children);
    assert.match(labels,/Fresh device/);assert.doesNotMatch(labels,/Old private device/);
});

test('user management and security policy load independently', async () => {
    const b = browser();
    await b.login('admin', 1);
    b.window.navigate('admin-users');
    assert.ok(b.calls.some(call => call.url.includes('/admin/users?')));
    assert.ok(!b.calls.some(call => call.url.includes('/admin/security-policy')));

    const before = b.calls.length;
    b.window.navigate('admin-security');
    const calls = b.calls.slice(before);
    assert.equal(calls.length, 3);
    assert.match(calls[0].url, /\/admin\/security-policy$/);
    assert.match(calls[1].url, /\/admin\/registration$/);
    assert.match(calls[2].url, /\/admin\/login-access$/);

    b.window.navigate('admin-users');
    assert.equal(calls[0].options.signal.aborted, true);
});

test('login lists can be loaded and saved independently on the security page', async () => {
    const b = browser();
    await b.login('admin', 1);
    const empty = {ip_blacklist:[], ip_whitelist:[], account_blacklist:[], account_whitelist:[]};
    const inputs = Object.fromEntries(Object.keys(empty).map(key => [key, {value:'stale'}]));
    b.node('login-access-form').elements = {namedItem:key => inputs[key]};
    b.window.navigate('admin-security');
    const load = b.request('/admin/login-access');
    assert.equal(b.node('btn-login-access-save').disabled, true);
    load.reply(empty);
    await tick();
    assert.equal(b.node('btn-login-access-save').disabled, false);
    inputs.ip_blacklist.value = ' 192.0.2.15 \n\n2001:db8::1';
    inputs.account_whitelist.value = ' admin';
    const done = b.node('login-access-form').fire('submit');
    const save = b.request('/admin/login-access');
    assert.equal(save.options.method, 'PUT');
    const body = JSON.parse(save.options.body);
    assert.deepEqual(body, {...empty, ip_blacklist:['192.0.2.15','2001:db8::1'], account_whitelist:['admin']});
    save.reply(body);
    await done;
    assert.match(b.node('login-access-status').textContent, /立即生效/);
});

test('policy form converts display units to seconds and blocks invalid ordering', async () => {
    const b=browser();await b.login('admin',1);
    const values={account_failure_limit:5,account_lock_seconds:15,ip_attempt_limit:10,ip_window_seconds:60,
        session_lifetime_seconds:12,session_idle_seconds:30,session_touch_seconds:60,retention_seconds:720,prune_batch_size:500};
    const multipliers={account_lock_seconds:60,session_lifetime_seconds:3600,session_idle_seconds:60,retention_seconds:3600};
    const inputs={};for(const [key,value] of Object.entries(values))inputs[key]={value:String(value),dataset:{multiplier:String(multipliers[key]||1)},parentElement:{textContent:key}};
    b.node('security-policy-form').elements={namedItem:key=>inputs[key]};
    b.window.navigate('admin-security');
    const load = b.request('/admin/security-policy');
    assert.equal(b.node('btn-security-policy-save').disabled, true);
    load.reply(Object.fromEntries(Object.entries(values).map(([key, value]) => [key, value * (multipliers[key] || 1)])));
    await tick();
    assert.equal(b.node('btn-security-policy-save').disabled, false);
    const save=b.node('security-policy-form').fire('submit');
    const request=b.request('/admin/security-policy');
    const payload=JSON.parse(request.options.body);
    assert.equal(payload.account_lock_seconds,900);assert.equal(payload.session_lifetime_seconds,43200);
    assert.equal(payload.session_idle_seconds,1800);assert.equal(payload.retention_seconds,2592000);
    request.reply(payload);await save;
    const before=b.calls.length;inputs.session_touch_seconds.value='1900';
    await b.node('security-policy-form').fire('submit');
    assert.equal(b.calls.length,before);assert.match(b.node('security-policy-status').textContent,/活动写入间隔必须小于空闲期限/);
});

test('real detail navigation clears rendered secrets, pending subrequests and denied same-app reads',async()=>{
    const b=browser();await b.login('admin',1);
    b.window.navigate('detail',{appId:'resources'});
    const first=b.calls.at(-1);
    first.reply({app_id:'resources',name:'Manager-only app',can_manage:true,status:'running'});
    await tick();b.fireTimers(200);
    b.request('/env').reply({runtime_env:'PRIVATE_ENV'});
    b.request('/config').reply({runtime_config:{key:'PRIVATE_CONFIG'}});
    b.request('/logs?').reply({items:[{message:'PRIVATE_LOG',log_type:'stderr'}]});
    await tick();
    assert.equal(b.node('app-runtime-env').value,'PRIVATE_ENV');
    assert.match(b.node('app-runtime-config').value,/PRIVATE_CONFIG/);
    assert.match(b.node('log-output').innerHTML,/PRIVATE_LOG/);
    b.node('btn-load-env').onclick();b.node('btn-load-config').onclick();await b.node('btn-refresh-logs').fire('click');
    await b.node('btn-logout').fire('click');
    for(const id of ['app-runtime-config','app-runtime-env']) assert.equal(b.node(id).value,'',id);
    for(const id of ['log-output','detail-actions','detail-info','detail-name']) assert.equal(b.node(id).innerHTML,'',id);
    await b.login('user',2);
    assert.match(b.calls.at(-1).url,/apps\?page=1/);
    b.window.navigate('detail',{appId:'resources'});
    assert.equal(b.calls.at(-1).url,'/api/apps/resources/detail');
    b.calls.at(-1).reply({detail:'forbidden'},403);
    b.request('/env').reply({runtime_env:'LATE_ENV'});
    b.request('/config').reply({runtime_config:{name:'LATE_CONFIG'}});
    b.request('/logs?').reply({items:[{message:'LATE_LOG'}]});await tick();
    for(const id of ['app-runtime-config','app-runtime-env']) assert.equal(b.node(id).value,'');
    assert.doesNotMatch(b.node('log-output').innerHTML,/LATE/);
    assert.ok(b.node('app-config-panel').classList.contains('hidden'));
});

test('pending visit and lifecycle callbacks cannot operate in next authenticated session',async()=>{
    const b=browser();await b.login('admin',1);b.window.navigate('market');
    const visit=b.window.visitApp('demo'), action=b.window.actionApp('demo','stop');
    await b.node('btn-logout').fire('click');
    assert.equal(b.popups[0].closed,true,'blank popup closes immediately');
    await b.login('user',2);
    const count=b.calls.length, toasts=b.node('toast-container').children.length;
    b.request('/launch').reply({url:'https://gateway.test/synthetic'});
    b.request('/stop').reply({detail:'old failure'},403);
    await Promise.all([visit,action]);
    assert.equal(b.popups[0].href,null);assert.equal(b.calls.length,count);
    assert.equal(b.node('toast-container').children.length,toasts);
});

test('native market status buttons dispatch page one and render the filtered list',async()=>{
    const b=browser();await b.login('user',2);b.window.navigate('market');
    b.tabs[2].fire('click');
    assert.match(b.calls.at(-1).url,/status_filter=stopped/);
    assert.match(b.calls.at(-1).url,/page=1&/);
    b.calls.at(-1).reply({items:[{app_id:'sleep',name:'Sleeping',version:'1',status:'stopped'}],total:1});
    await tick();assert.match(b.node('app-grid').innerHTML,/Sleeping/);
});

test('persisted pageshow resumes dashboard and a deadline releases a hung resource request',async()=>{
    const b=browser();await b.login('user',2);b.request('/apps?page=').reply({items:[],total:0});await tick();
    const req=b.request('/apps/resources');
    const deadline=[...b.timeouts.values()].find(t=>t.ms>5000 && t.ms<120000);
    assert.ok(deadline);deadline.fn();await tick();assert.ok(req.options.signal.aborted);
    [...b.intervals.values()].find(t=>t.ms===5000).fn();
    assert.equal(b.calls.filter(r=>r.url.endsWith('/resources')).length,2);
    await b.window.fire('pagehide');const calls=b.calls.length;
    await b.window.fire('pageshow',{persisted:true});assert.ok(b.calls.length>calls);
});

test('user search and pagination reach an older account and open its permission editor',async()=>{
    const b=browser();await b.login('admin',1);b.window.navigate('admin-users');
    b.calls.at(-1).reply({items:[],total:60});await tick();
    b.node('admin-users-next').fire('click');
    assert.match(b.calls.at(-1).url,/page=2&/);
    b.node('admin-user-search').value='older';await b.node('admin-user-search').fire('input');b.fireTimers(300);
    assert.match(b.calls.at(-1).url,/keyword=older/);
    b.calls.at(-1).reply({items:[{id:4,username:'older',role:'user'}],total:1});await tick();
    assert.match(b.node('admin-users-table tbody').innerHTML,/data-action="user-permissions" data-uid="4"/);
    const button=Object.assign(b.node('editor-button'),{dataset:{action:'user-permissions',uid:'4'}});
    b.document.fire('click',{target:{closest:selector=>selector==='[data-action]'?button:null}});
    const catalog={revision:'a'.repeat(64),user:{id:4,username:'older'},items:[
        {app_id:'demo',name:'Demo',permission:'none'}, {app_id:'keep',name:'Keep',permission:'access'}]};
    b.request('/admin/users/4/app-permissions').reply(catalog);await tick();
    b.node('permission-list').selects[0].value='manage';
    b.node('btn-permission-save').fire('click');
    const save=b.calls.at(-1);assert.equal(save.options.method,'PUT');
    assert.deepEqual(JSON.parse(save.options.body),{revision:catalog.revision,permissions:[{app_id:'demo',permission:'manage'}]});
    save.reply({});await tick();b.calls.at(-1).reply(catalog);await tick();
});

test('a late saved-session identity cannot restore administrator UI after a new login',async()=>{
    const storage={token:'stored',user:JSON.stringify({id:1,role:'admin',username:'old-admin'})};
    const b=browser(storage);
    const me=b.request('/auth/me');
    await b.node('btn-logout').fire('click');
    await b.login('user',2);
    me.reply({user:{id:1,role:'admin',username:'old-admin'}});await tick();
    assert.equal(b.node('user-name').textContent,'user');
    assert.equal(JSON.parse(storage.user).id,2);
});

test('delayed same-app detail cannot restore controls or launch private reads after a denial',async()=>{
    const b=browser();await b.login('admin',1);
    b.window.navigate('detail',{appId:'demo'});const old=b.calls.at(-1);
    await b.node('btn-logout').fire('click');await b.login('user',2);
    b.window.navigate('detail',{appId:'demo'});b.calls.at(-1).reply({detail:'forbidden'},403);await tick();
    const count=b.calls.length;
    old.reply({app_id:'demo',name:'old',can_manage:true,status:'running'});await tick();
    assert.equal(b.calls.length,count);
    assert.equal(b.node('detail-actions').innerHTML,'');
    assert.ok(b.node('app-env-panel').classList.contains('hidden'));
});

test('forbidden lifecycle response clears privileges on a still-open detail page',async()=>{
    const b=browser();await b.login('admin',1);
    b.window.navigate('detail',{appId:'demo'});
    b.calls.at(-1).reply({app_id:'demo',can_manage:true,status:'running'});await tick();
    b.request('/env').reply({runtime_env:'private'});await tick();
    const stop=b.window.actionApp('demo','stop');
    b.request('/stop').reply({detail:'forbidden'},403);await stop;
    assert.equal(b.node('app-runtime-env').value,'');
    assert.equal(b.node('detail-actions').innerHTML,'');
});

test('a lifecycle success arriving after logout does not refresh the next account',async()=>{
    const b=browser();await b.login('admin',1);b.window.navigate('market');
    const stop=b.window.actionApp('demo','stop');await b.node('btn-logout').fire('click');await b.login('user',2);
    const count=b.calls.length;b.request('/stop').reply({});await stop;
    assert.equal(b.calls.length,count);
});

test('successful login and registration erase credentials from both hidden forms', async () => {
    const b = browser();
    b.node('reg-username').value = 'unfinished';
    b.node('reg-password').value = 'unused';
    await b.login('admin', 1);
    const assertEmpty = () => {
        for (const id of ['login-username', 'login-password', 'reg-username', 'reg-password', 'reg-display'])
            assert.equal(b.node(id).value, '', id);
    };
    assertEmpty();
    await b.node('btn-logout').fire('click');
    b.node('login-username').value = 'unfinished';
    b.node('reg-username').value = 'reader';
    b.node('reg-password').value = 'register-fixture';
    b.node('reg-display').value = 'Reader';
    const submit = b.node('register-form').fire('submit');
    b.request('/auth/register').reply({access_token:'new', user:{id:2, username:'reader', role:'user'}});
    await submit;
    assertEmpty();
});

const credentialFields = ['login-username', 'login-password', 'reg-username', 'reg-password', 'reg-display',
    'cu-username', 'cu-password', 'cu-display', 'cp-old', 'cp-new', 'cp-confirm', 'rp-new-password'];
const credentialModals = ['create-user-modal', 'change-password-modal', 'reset-password-modal'];

test('pending reset success and failure cannot render after another user signs in', async () => {
    const b = browser();
    await b.login('admin', 1);
    const lateSuccess = b.window.resetUserPassword(7, 'second');
    const lateFailure = b.window.resetUserPassword(8, 'third');
    await b.node('btn-logout').fire('click');
    await b.login('user', 2);
    const toasts = b.node('toast-container').children.length;
    b.request('/7/reset-password').reply({username:'second', new_password:'late-fixture'});
    b.request('/8/reset-password').reply({detail:'stale failure'}, 403);
    await Promise.all([lateSuccess, lateFailure]);
    assert.equal(b.node('rp-new-password').value, '');
    assert.ok(b.node('reset-password-modal').classList.contains('hidden'));
    assert.equal(b.node('toast-container').children.length, toasts);
});

for (const transition of ['logout', 'inactivity', 'login as another user']) {
    test(transition + ' clears credential dialogs and private detail immediately and suppresses a late reset result', async () => {
        const b = browser();
        await b.login('admin', 1);
        b.window.navigate('detail', {appId:'fixture'});
        b.calls.at(-1).reply({app_id:'fixture', name:'Private detail', can_manage:true, status:'running'});
        await tick();
        b.request('/env').reply({runtime_env:'fixture-env'});
        b.request('/config').reply({runtime_config:{value:'fixture-config'}});
        b.request('/logs?').reply({items:[{message:'fixture-log', log_type:'stderr'}]});
        await tick();
        assert.equal(b.node('app-runtime-env').value, 'fixture-env');
        const first = b.window.resetUserPassword(6, 'fixture-user');
        b.request('/6/reset-password').reply({username:'fixture-user', new_password:'fixture-secret'});
        await first;
        assert.equal(b.node('rp-new-password').value, 'fixture-secret');
        const outstanding = b.window.resetUserPassword(7, 'other');
        for (const id of credentialFields) b.node(id).value = 'fixture';
        for (const id of credentialModals) b.node(id).classList.remove('hidden');
        if (transition === 'logout') b.node('dropdown-logout').fire('click');
        else if (transition === 'inactivity') b.fireTimers(15 * 60 * 1000);
        else await b.login('user', 2);

        for (const id of credentialFields) assert.equal(b.node(id).value, '', id);
        for (const id of credentialModals) assert.ok(b.node(id).classList.contains('hidden'), id);
        for (const id of ['rp-username', 'detail-name', 'detail-info', 'detail-runtime', 'detail-actions', 'log-output'])
            assert.equal(b.node(id).textContent, '', id);
        for (const id of ['app-runtime-config','app-runtime-env']) assert.equal(b.node(id).value, '', id);
        assert.equal(b.node('login-modal').classList.contains('hidden'), transition === 'login as another user');
        b.request('/7/reset-password').reply({username:'other', new_password:'late-fixture'});
        await outstanding;
        assert.equal(b.node('rp-new-password').value, '');
        assert.ok(b.node('reset-password-modal').classList.contains('hidden'));
    });
}

test('closing an issued reset result erases the plaintext and ignores a later outstanding reply', async () => {
    const b = browser();
    await b.login('admin', 1);
    const first = b.window.resetUserPassword(5, 'fixture');
    b.request('/5/reset-password').reply({username:'fixture', new_password:'visible-fixture'});
    await first;
    const second = b.window.resetUserPassword(6, 'other');
    await b.node('btn-rp-close2').fire('click');
    assert.equal(b.node('rp-new-password').value, '');
    assert.equal(b.node('rp-username').textContent, '');
    b.request('/6/reset-password').reply({username:'other', new_password:'late-fixture'});
    await second;
    assert.ok(b.node('reset-password-modal').classList.contains('hidden'));
    assert.equal(b.node('rp-new-password').value, '');
});

for (const replacement of ['removed', 'new token and user', 'different user with same stored token']) {
    test('persisted pageshow reconciles a ' + replacement + ' session before sending a request', async () => {
        const saved = {};
        const b = browser(saved);
        await b.login('admin', 1);
        b.request('/apps?page=').reply({items:[{app_id:'fixture', name:'Private fixture'}], total:1});
        await tick();
        await b.window.fire('pagehide');
        const count = b.calls.length;
        if (replacement === 'removed') {
            delete saved.token;
            delete saved.user;
        } else {
            if (replacement === 'new token and user') saved.token = 'new-session-token';
            saved.user = JSON.stringify({id:2, username:'reader', role:'user'});
        }
        b.window.fire('pageshow', {persisted:true});
        const resumed = b.calls.slice(count);
        if (replacement === 'new token and user')
            assert.ok(resumed.every(r => r.options.headers.Authorization === 'Bearer new-session-token'));
        else assert.equal(resumed.length, 0);
        assert.equal(b.node('recent-apps tbody').innerHTML, '');
        assert.ok(!b.node('login-modal').classList.contains('hidden'));
        if (replacement !== 'new token and user') {
            assert.equal(resumed.length, 0);
            assert.equal(b.node('user-name').textContent, '未登录');
            b.window.fire('storage', {key:'user'});
            assert.equal(b.calls.length, count);
        } else {
            assert.equal(resumed.length, 1);
            assert.equal(resumed[0].url, '/api/auth/me');
            assert.equal(resumed[0].options.headers.Authorization, 'Bearer ' + saved.token);
            assert.equal(JSON.parse(saved.user).id, 2);
            b.window.fire('storage', {key:'token'});
            b.window.fire('storage', {key:'user'});
            assert.equal(b.calls.length, count + 1);
            resumed[0].reply({user:{id:2, username:'reader', role:'user'}});
            await tick();
            assert.equal(b.node('user-name').textContent, 'reader');
            assert.equal(b.calls.at(-1).options.headers.Authorization, 'Bearer ' + saved.token);
            assert.match(b.calls.at(-1).url, /apps\?page=/);
        }
    });
}

function submitPasswordChange(b) {
    b.node('dropdown-change-pwd').fire('click');
    b.node('cp-old').value = 'old-fixture';
    b.node('cp-new').value = b.node('cp-confirm').value = 'new-fixture';
    b.node('change-password-form').fire('submit');
    return b.request('/auth/change-password');
}

test('storage logout also clears a visible session without requiring a page restore', async () => {
    const saved = {}, b = browser(saved);
    await b.login('admin', 1);
    b.window.navigate('detail', {appId:'fixture'});
    b.calls.at(-1).reply({app_id:'fixture', name:'Private detail', can_manage:true, status:'running'});
    await tick();
    b.request('/env').reply({runtime_env:'private-fixture'});
    await tick();
    assert.equal(b.node('app-runtime-env').value, 'private-fixture');
    delete saved.token;
    delete saved.user;
    const count = b.calls.length;
    b.window.fire('storage', {key:'token'});
    assert.equal(b.node('app-runtime-env').value, '');
    assert.equal(b.node('detail-name').textContent, '');
    assert.ok(!b.node('login-modal').classList.contains('hidden'));
    assert.equal(b.calls.length, count);
});

test('logout while a replacement identity is being verified preserves the newer stored credentials', async () => {
    const saved = {}, b = browser(saved);
    await b.login('admin', 1);
    await b.window.fire('pagehide');
    saved.token = 'reader-session';
    saved.user = JSON.stringify({id:2, username:'reader', role:'user'});
    b.window.fire('pageshow', {persisted:true});
    const me = b.request('/auth/me');
    saved.token = 'latest-session';
    saved.user = JSON.stringify({id:3, username:'latest', role:'user'});
    await b.node('btn-logout').fire('click');
    me.reply({user:{id:2, username:'reader', role:'user'}});
    await tick();
    assert.equal(saved.token, 'latest-session');
    assert.equal(JSON.parse(saved.user).id, 3);
    assert.equal(b.node('user-name').textContent, '未登录');
});

test('password change after same-session navigation renews the token and refreshes current detail controls', async () => {
    const saved = {}, b = browser(saved);
    await b.login('admin', 1);
    const change = submitPasswordChange(b);
    b.window.navigate('detail', {appId:'fixture'});
    const old = b.calls.at(-1);
    change.reply({access_token:'renewed', user:{id:1, username:'admin', role:'admin'}});
    await tick();
    assert.equal(saved.token, 'renewed');
    const refreshed = b.calls.at(-1);
    assert.equal(refreshed.url, '/api/apps/fixture/detail');
    assert.equal(refreshed.options.headers.Authorization, 'Bearer renewed');
    old.reply({detail:'superseded'}, 401);
    refreshed.reply({app_id:'fixture', name:'Current detail', can_manage:true, status:'running'});
    await tick();
    assert.equal(b.node('detail-name').textContent, 'Current detail');
    assert.equal(b.request('/env').options.headers.Authorization, 'Bearer renewed');
});

test('a canceled change cannot overwrite the token or a newly opened same-account dialog', async () => {
    const saved = {}, b = browser(saved);
    await b.login('admin', 1);
    const change = submitPasswordChange(b);
    change.ignoreAbort = true;
    await b.node('btn-cancel-change-pwd').fire('click');
    b.node('dropdown-change-pwd').fire('click');
    b.node('cp-old').value = 'fresh-input';
    change.reply({access_token:'renewed', user:{id:1, username:'admin', role:'admin'}});
    await tick();
    assert.equal(saved.token, 'token1');
    assert.ok(!b.node('change-password-modal').classList.contains('hidden'));
    assert.equal(b.node('cp-old').value, 'fresh-input');
});

test('a successful first-login password change closes and scrubs the forced dialog and uses the new token', async () => {
    const saved = {token:'initial', user:JSON.stringify({id:1, username:'admin', role:'admin'})};
    const b = browser(saved);
    b.request('/auth/me').reply({user:JSON.parse(saved.user), require_password_change:true});
    await tick();
    assert.ok(!b.node('change-password-modal').classList.contains('hidden'));
    assert.ok(!b.node('cp-warning').classList.contains('hidden'));
    b.node('cp-old').value = 'old-fixture';
    b.node('cp-new').value = b.node('cp-confirm').value = 'new-fixture';
    b.node('change-password-form').fire('submit');
    b.request('/auth/change-password').reply({access_token:'renewed', user:JSON.parse(saved.user)});
    await tick();
    assert.equal(saved.token, 'renewed');
    assert.ok(b.node('change-password-modal').classList.contains('hidden'));
    assert.equal(b.node('cp-new').value, '');
    assert.equal(b.calls.at(-1).options.headers.Authorization, 'Bearer renewed');
});

for (const transition of ['logout', 'another login', 'same user signs in again', 'storage replacement']) {
    test('password change completion cannot overwrite a session after ' + transition, async () => {
        const saved = {}, b = browser(saved);
        await b.login('admin', 1);
        const change = submitPasswordChange(b);
        if (transition === 'storage replacement') {
            saved.token = 'other-tab';
            saved.user = JSON.stringify({id:2, username:'reader', role:'user'});
        } else {
            await b.node('btn-logout').fire('click');
            if (transition === 'another login') await b.login('user', 2);
            if (transition === 'same user signs in again') await b.login('admin', 1);
        }
        const expected = [saved.token, saved.user, saved['mc-session-activity']], count = b.calls.length;
        change.reply({access_token:'obsolete', user:{id:1, username:'admin', role:'admin'}});
        await tick();
        assert.deepEqual([saved.token, saved.user, saved['mc-session-activity']], expected);
        assert.equal(b.calls.length, count);
    });
}

for (const operation of ['getItem', 'removeItem']) {
    test('manual logout scrubs the page before storage ' + operation + ' can fail', async () => {
        const b = browser();
        await b.login('admin', 1);
        const reset = b.window.resetUserPassword(2, 'fixture');
        b.request('/reset-password').reply({username:'fixture', new_password:'temporary-fixture'});
        await reset;
        b.node('app-runtime-env').value = 'private-env';
        const atStorage = [];
        b.storage[operation] = () => {
            atStorage.push(b.node('rp-new-password').value);
            throw new Error('storage unavailable');
        };
        await b.node('btn-logout').fire('click');
        assert.ok(atStorage.length && atStorage.every(value => value === ''));
        assert.equal(b.node('app-runtime-env').value, '');
        assert.equal(b.node('user-name').textContent, '未登录');
        const count = b.calls.length;
        b.window.fire('pageshow', {persisted:true});
        assert.equal(b.calls.length, count);
    });
}

test('storage read failure during persisted restore clears the cached document', async () => {
    const b = browser();
    await b.login('admin', 1);
    await b.window.fire('pagehide');
    b.node('rp-new-password').value = 'fixture';
    const count = b.calls.length;
    b.storage.getItem = () => { throw new Error('unavailable'); };
    await b.window.fire('pageshow', {persisted:true});
    assert.equal(b.node('rp-new-password').value, '');
    assert.equal(b.node('user-name').textContent, '未登录');
    assert.equal(b.calls.length, count);
});

for (const key of ['token', 'user', 'mc-session-activity']) {
    test('a failed ' + key + ' write cannot publish a partially installed account', async () => {
        const saved = {}, b = browser(saved);
        await b.login('admin', 1);
        const previous = {...saved};
        b.node('rp-new-password').value = 'old-fixture';
        const write = b.storage.setItem;
        b.storage.setItem = (name, value) => {
            if (name === key) throw new Error('quota');
            write(name, value);
        };
        await b.login('user', 2);
        assert.equal(b.node('user-name').textContent, '未登录');
        assert.equal(b.node('rp-new-password').value, '');
        assert.ok(!b.node('login-modal').classList.contains('hidden'));
        assert.deepEqual(saved, previous, 'restore the previous committed login');
        assert.equal(b.calls.at(-1).url, '/api/auth/login');
    });
}

for (const failure of ['network', '503', 'timeout']) {
    test('transient peer verification ' + failure + ' keeps the active session and allows retry', async () => {
        const saved = {}, active = browser(saved), peer = browser(saved);
        await active.login('user', 2);
        peer.window.fire('storage', {key:'token'});
        const me = peer.request('/auth/me');
        if (failure === 'network') me.reject(new Error('offline'));
        else if (failure === '503') me.reply({detail:'unavailable'}, 503);
        else {
            const deadline = [...peer.timeouts.values()].find(timer => timer.ms >= 1000 && timer.ms < 60000);
            assert.ok(deadline, 'identity verification has a deadline');
            deadline.fn();
            assert.ok(me.options.signal.aborted);
        }
        await tick();
        assert.equal(saved.token, 'token2');
        assert.equal(JSON.parse(saved.user).id, 2);
        assert.equal(peer.node('user-name').textContent, '未登录');
        assert.equal(peer.calls.at(-1).url, '/api/auth/me');
        await active.window.fire('storage', {key:'user'});
        assert.equal(active.node('user-name').textContent, 'user');
        peer.window.fire('pageshow', {persisted:true});
        const retry = peer.request('/auth/me');
        assert.notEqual(retry, me);
        retry.reply({user:JSON.parse(saved.user)});
        await tick();
        assert.equal(peer.node('user-name').textContent, 'user');
    });
}

test('matching unauthorized verification clears shared credentials after scrubbing the local document', async () => {
    const saved = {token:'expired',user:JSON.stringify({id:1,username:'user',role:'user'})};
    const b = browser(saved);
    b.node('login-password').value = 'old-fixture';
    const duringRemoval = [], remove = b.storage.removeItem;
    b.storage.removeItem = key => { duringRemoval.push(b.node('login-password').value); remove(key); };
    b.request('/auth/me').reply({detail:'expired'}, 401);
    await tick();
    assert.ok(duringRemoval.length && duringRemoval.every(value => value === ''));
    assert.equal(saved.token, undefined);
    assert.equal(saved.user, undefined);
});

test('an obsolete unauthorized verification cannot erase replacement credentials', async () => {
    const saved = {token:'old', user:JSON.stringify({id:1, username:'first', role:'user'})};
    const b = browser(saved);
    const obsolete = b.request('/auth/me');
    saved.token = 'new';
    saved.user = JSON.stringify({id:2, username:'second', role:'user'});
    await b.window.fire('storage', {key:'token'});
    const current = b.request('/auth/me');
    obsolete.reply({detail:'expired'}, 401);
    await tick();
    assert.equal(saved.token, 'new');
    assert.equal(JSON.parse(saved.user).id, 2);
    current.reply({user:JSON.parse(saved.user)});
    await tick();
    assert.equal(b.node('user-name').textContent, 'second');
});

test('a storage read failure during password rotation scrubs the dialog and locks the tab', async () => {
    const b = browser();
    await b.login('admin', 1);
    const change = submitPasswordChange(b);
    b.storage.getItem = () => { throw new Error('unavailable'); };
    change.reply({access_token:'renewed', user:{id:1, role:'admin', username:'admin'}});
    await tick();
    assert.equal(b.node('cp-new').value, '');
    assert.equal(b.node('user-name').textContent, '未登录');
    assert.ok(b.node('change-password-modal').classList.contains('hidden'));
});

test('foreground input extends a peer deadline and all-idle tabs lock without starting a logout storm', async () => {
    const saved = {}, clock = {now:1000000}, idle = 15 * 60 * 1000;
    const active = browser(saved, clock);
    await active.login('user', 2);
    const peer = browser(saved, clock);
    peer.request('/auth/me').reply({user:JSON.parse(saved.user)});
    await tick();
    const deadline = [...peer.timeouts.values()].find(timer => timer.ms === idle);
    clock.now += idle - 5000;
    await active.document.fire('keydown');
    clock.now += 5000;
    deadline.fn();
    assert.equal(saved.token, 'token2');
    assert.equal(peer.node('user-name').textContent, 'user');
    const extended = [...peer.timeouts.values()].find(timer => timer.ms === idle - 5000);
    assert.ok(extended);
    clock.now += idle - 5000;
    extended.fn();
    assert.equal(peer.node('user-name').textContent, '未登录');
    const activeDeadline = [...active.timeouts.values()].find(timer => timer.ms === idle);
    activeDeadline.fn();
    assert.equal(active.node('user-name').textContent, '未登录');
    assert.equal(saved.token, 'token2');
    for (const tab of [active, peer]) {
        const count = tab.calls.length;
        for (const key of ['token', 'user', null]) await tab.window.fire('storage', {key});
        assert.equal(tab.calls.length, count);
    }
    const fresh = browser(saved, clock);
    assert.equal(fresh.calls.length, 0, 'a reload must respect the expired activity timestamp');
    assert.equal(fresh.node('user-name').textContent, '未登录');
});

test('an idle tab cannot sign out an active peer whose activity writes have failed', async () => {
    const saved = {}, clock = {now:1000000}, idle = 15 * 60 * 1000;
    const active = browser(saved, clock);
    await active.login('user', 2);
    const peer = browser(saved, clock);
    peer.request('/auth/me').reply({user:JSON.parse(saved.user)});
    await tick();
    active.storage.setItem = () => { throw new Error('read-only'); };
    clock.now += idle - 1000;
    await active.document.fire('keydown');
    clock.now += 1000;
    [...peer.timeouts.values()].find(timer => timer.ms === idle).fn();
    assert.equal(saved.token, 'token2');
    assert.equal(peer.node('user-name').textContent, '未登录');
    await active.window.fire('pageshow', {persisted:true});
    assert.equal(active.node('user-name').textContent, 'user');
});

test('passive restores do not extend a session and an expired cached page locks before fetching', async () => {
    const saved = {}, clock = {now:1000000}, idle = 15 * 60 * 1000;
    const active = browser(saved, clock);
    await active.login('admin', 1);
    await active.window.fire('pagehide');
    clock.now += idle - 1000;
    const peer = browser(saved, clock);
    peer.request('/auth/me').reply({user:JSON.parse(saved.user)});
    await tick();
    assert.equal(peer.node('user-name').textContent, 'admin');
    clock.now += 1000;
    const count = active.calls.length;
    await active.window.fire('pageshow', {persisted:true});
    assert.equal(active.node('user-name').textContent, '未登录');
    assert.equal(active.calls.length, count);
});

test('queued peer logout notifications preserve a fresh interactive login attempt', async () => {
    const saved = {}, active = browser(saved);
    await active.login('user', 2);
    const peer = browser(saved);
    peer.request('/auth/me').reply({user:JSON.parse(saved.user)});
    await tick();
    await active.node('btn-logout').fire('click');
    assert.equal(saved.token, undefined);
    await peer.window.fire('storage', {key:'token'});
    peer.node('login-username').value = 'reader';
    peer.node('login-password').value = 'fixture';
    const login = peer.node('login-form').fire('submit');
    for (const key of ['user', null, 'token']) await peer.window.fire('storage', {key});
    peer.request('/auth/login').reply({access_token:'new', user:{id:3, role:'user', username:'reader'}});
    await login;
    assert.equal(peer.node('user-name').textContent, 'reader');
    assert.equal(saved.token, 'new');
});

test('storage outage at idle expiry locally locks the tab without destroying the shared login', async () => {
    const saved = {}, b = browser(saved);
    await b.login('user', 2);
    b.node('rp-new-password').value = 'fixture';
    b.storage.getItem = () => { throw new Error('unreadable'); };
    b.fireTimers(15 * 60 * 1000);
    assert.equal(b.node('rp-new-password').value, '');
    assert.equal(b.node('user-name').textContent, '未登录');
    assert.equal(saved.token, 'token2');
});

test('verifying an existing login requires no shared writes and preserves a healthy peer with read-only storage', async () => {
    const saved = {}, active = browser(saved);
    await active.login('user', 2);
    const peer = browser(saved);
    peer.storage.setItem = () => { throw new Error('read-only'); };
    peer.request('/auth/me').reply({user:JSON.parse(saved.user)});
    await tick();
    assert.equal(saved.token, 'token2');
    assert.equal(JSON.parse(saved.user).id, 2);
    assert.equal(peer.node('user-name').textContent, 'user');
});

test('a legacy login without a writable initial activity record stays locked locally', async () => {
    const saved = {token:'legacy', user:JSON.stringify({id:2, role:'user', username:'reader'})};
    const b = browser(saved);
    b.storage.setItem = () => { throw new Error('read-only'); };
    b.request('/auth/me').reply({user:JSON.parse(saved.user)});
    await tick();
    assert.equal(saved.token, 'legacy');
    assert.equal(b.node('user-name').textContent, '未登录');
    assert.equal(b.calls.at(-1).url, '/api/auth/me');
});

test('an unreadable idle check cannot automatically restore a locally locked session', async () => {
    const saved = {}, b = browser(saved);
    await b.login('user', 2);
    const get = b.storage.getItem;
    b.storage.getItem = key => {
        if (key === 'token') throw new Error('unavailable');
        return get(key);
    };
    b.fireTimers(15 * 60 * 1000);
    assert.equal(b.node('user-name').textContent, '未登录');
    assert.equal(saved.token, 'token2');
    b.storage.getItem = get;
    const count = b.calls.length;
    b.window.fire('pageshow', {persisted:true});
    assert.equal(b.calls.length, count);
});

test('late password-required responses preserve the in-flight forced change and leave it closed after success', async () => {
    const saved = {token:'first',user:JSON.stringify({id:1,username:'admin',role:'admin'})};
    const b = browser(saved);
    b.request('/auth/me').reply({user:JSON.parse(saved.user),require_password_change:true});
    await tick();
    const before = b.request('/apps?page=');
    b.node('cp-old').value = 'old-fixture';
    b.node('cp-new').value = b.node('cp-confirm').value = 'new-fixture';
    b.window.fire('pageshow', {persisted:true});
    const beforeSubmit = b.request('/apps?page=');
    const headers = {'X-Require-Password-Change':'true'};
    beforeSubmit.reply({detail:'change required'}, 403, headers);
    await tick();
    assert.equal(b.node('cp-new').value, 'new-fixture');
    b.node('change-password-form').fire('submit');
    const change = b.request('/auth/change-password');
    before.reply({detail:'change required'}, 403, headers);
    await tick();
    assert.equal(b.node('cp-new').value, 'new-fixture');
    b.window.fire('pageshow', {persisted:true});
    const during = b.request('/apps?page=');
    assert.notEqual(during, before);
    change.reply({access_token:'first',user:JSON.parse(saved.user)});
    await tick();
    during.reply({detail:'change required'}, 403, headers);
    await tick();
    assert.equal(saved.token, 'first');
    assert.ok(b.node('change-password-modal').classList.contains('hidden'));
    assert.equal(b.node('cp-new').value, '');
});

test('a first-write failure preserves a healthy peer without any cleanup writes', async () => {
    const saved = {}, active = browser(saved);
    await active.login('admin', 1);
    const peer = browser(saved);
    peer.request('/auth/me').reply({user:JSON.parse(saved.user)});
    await tick();
    const before = {...saved}, removals = [];
    peer.storage.setItem = () => { throw new Error('quota'); };
    peer.storage.removeItem = key => { removals.push(key); delete saved[key]; };
    await peer.login('user', 2);
    assert.deepEqual(removals, []);
    assert.deepEqual(saved, before);
    await active.window.fire('storage', {key:'user'});
    assert.equal(active.node('user-name').textContent, 'admin');
    assert.equal(peer.node('user-name').textContent, '未登录');
});

for (const reason of ['logout', '401']) {
    test('a replacement installed during ' + reason + ' cleanup keeps all of its credentials', async () => {
        const saved = {}, old = browser(saved);
        await old.login('admin', 1);
        const target = reason === '401' ? browser(saved) : old;
        const newer = {};
        await browser(newer).login('user', 2);
        let replaced = false;
        target.storage.removeItem = key => {
            delete saved[key];
            if (!replaced) {
                replaced = true;
                Object.assign(saved, newer);
            }
        };
        if (reason === '401') target.request('/auth/me').reply({detail:'expired'}, 401);
        else await target.node('btn-logout').fire('click');
        await tick();
        assert.ok(replaced);
        for (const key of Object.keys(newer)) assert.equal(saved[key], newer[key], key);
    });
}

test('an explicit cancel releases the change form and a late aborted success cannot win', async () => {
    const saved = {}, b = browser(saved);
    await b.login('admin', 1);
    const first = submitPasswordChange(b);
    first.ignoreAbort = true;
    await b.node('change-password-form').fire('submit');
    assert.equal(b.calls.filter(call => call.url.endsWith('/auth/change-password')).length, 1);
    await b.node('btn-cancel-change-pwd').fire('click');
    assert.ok(first.options.signal?.aborted);
    const second = submitPasswordChange(b);
    assert.notEqual(second, first);
    first.reply({access_token:'canceled',user:JSON.parse(saved.user)});
    await tick();
    assert.equal(saved.token, 'token1');
    second.reply({access_token:'renewed',user:JSON.parse(saved.user)});
    await tick();
    assert.equal(saved.token, 'renewed');
});

test('a password-change deadline releases a hung transport and explains how to recover', async () => {
    const saved = {}, b = browser(saved);
    await b.login('admin', 1);
    const hung = submitPasswordChange(b);
    hung.ignoreAbort = true;
    const deadline = [...b.timeouts.values()].find(timer => timer.ms >= 5000 && timer.ms <= 60000);
    assert.ok(deadline, 'password changes have a bounded deadline');
    deadline.fn();
    assert.ok(hung.options.signal.aborted);
    assert.match(b.node('cp-error').textContent, /新密码.*登录/);
    await b.node('change-password-form').fire('submit');
    const retry = b.request('/auth/change-password');
    assert.notEqual(retry, hung);
    hung.reply({access_token:'stale',user:JSON.parse(saved.user)});
    await tick();
    assert.equal(saved.token, 'token1');
});

test('a peer that explicitly logs out during password rotation stays logged out after the renewal event', async () => {
    const saved = {}, active = browser(saved), peerTab = {};
    await active.login('admin', 1);
    const peer = browser(saved, {now:Date.now()}, peerTab);
    peer.request('/auth/me').reply({user:JSON.parse(saved.user)});
    await tick();
    const change = submitPasswordChange(active);
    change.reply({access_token:'renewed', user:{id:1, username:'admin', role:'admin'}});
    await tick();
    assert.equal(saved.token, 'renewed');
    await peer.node('btn-logout').fire('click');
    const restoreCalls = peer.calls.filter(call => call.url.endsWith('/auth/me')).length;
    await peer.window.fire('storage', {key:'token'});
    await peer.window.fire('storage', {key:'user'});
    assert.equal(peer.node('user-name').textContent, '未登录');
    assert.equal(peer.calls.filter(call => call.url.endsWith('/auth/me')).length, restoreCalls);
    assert.equal(saved.token, 'renewed');
});

test('without Web Locks an old logout cannot remove a login committed during cleanup', async () => {
    const saved = {}, old = browser(saved, {now:Date.now()}, {}, {});
    await old.login('admin', 1);
    const replacement = {};
    await browser(replacement).login('user', 2);
    let installed = false;
    const write = old.storage.setItem;
    old.storage.setItem = (key, value) => {
        write(key, value);
        if (!installed && key.startsWith('mc-logout-')) {
            installed = true;
            Object.assign(saved, replacement);
        }
    };
    await old.node('btn-logout').fire('click');
    assert.ok(installed);
    assert.equal(saved.token, replacement.token);
    assert.equal(saved.user, replacement.user);
});

test('a fresh page rejects a tombstoned session while accepting a distinct replacement', async () => {
    const saved = {}, tab = {};
    const first = browser(saved, {now:Date.now()}, tab);
    await first.login('admin', 1);
    const oldCredentials = {token:saved.token, user:saved.user};
    await first.node('btn-logout').fire('click');
    Object.assign(saved, oldCredentials);
    const rejected = browser(saved);
    assert.equal(rejected.calls.some(call => call.url.endsWith('/auth/me')), false);
    const replacement = {};
    await browser(replacement).login('user', 2);
    Object.assign(saved, replacement);
    const accepted = browser(saved);
    assert.ok(accepted.calls.some(call => call.url.endsWith('/auth/me')));
});

test('manual login clears the per-tab explicit logout lock', async () => {
    const saved = {}, tab = {}, b = browser(saved, {now:Date.now()}, tab);
    await b.login('admin', 1);
    await b.node('btn-logout').fire('click');
    await b.login('user', 2);
    assert.equal(b.node('user-name').textContent, 'user');
    assert.equal(saved.token, 'token2');
});

test('an in-memory explicit logout lock survives a failed tab-storage write', async () => {
    const saved = {}, active = browser(saved), peerTab = {};
    await active.login('admin', 1);
    const peer = browser(saved, {now:Date.now()}, peerTab);
    peer.request('/auth/me').reply({user:JSON.parse(saved.user)});
    await tick();
    const change = submitPasswordChange(active);
    change.reply({access_token:'renewed', user:{id:1, username:'admin', role:'admin'}});
    await tick();
    Object.defineProperty(peerTab, 'mc-explicit-logout', {set(){throw new Error('blocked')}, configurable:true});
    await peer.node('btn-logout').fire('click');
    const before = peer.calls.filter(call => call.url.endsWith('/auth/me')).length;
    await peer.window.fire('storage', {key:'token'});
    assert.equal(peer.calls.filter(call => call.url.endsWith('/auth/me')).length, before);
    assert.equal(peer.node('user-name').textContent, '未登录');
});

test('a tab-storage read failure does not hide a shared logout from an active tab', async () => {
    const saved = {}, activeTab = {}, active = browser(saved, {now:Date.now()}, activeTab);
    await active.login('admin', 1);
    const peer = browser(saved);
    peer.request('/auth/me').reply({user:JSON.parse(saved.user)});
    await tick();
    Object.defineProperty(activeTab, 'mc-explicit-logout', {get(){throw new Error('blocked')}, configurable:true});
    await peer.node('btn-logout').fire('click');
    await active.window.fire('storage', {key:'token'});
    assert.equal(active.node('user-name').textContent, '未登录');
});

test('without Web Locks a failed shared tombstone write reports partial logout', async () => {
    const saved = {}, b = browser(saved, {now:Date.now()}, {}, {});
    await b.login('admin', 1);
    const set = b.storage.setItem;
    b.storage.setItem = (key, value) => {
        if (key.startsWith('mc-logout-')) throw new Error('read-only');
        set(key, value);
    };
    await b.node('btn-logout').fire('click');
    assert.ok(!b.node('toast-container').children.some(n => n.textContent === '已退出登录'));
    assert.match(b.node('login-error').textContent, /无法确认/);
    const fresh = browser(saved);
    assert.ok(fresh.calls.some(call => call.url.endsWith('/auth/me')));
});

test('with Web Locks a failed tombstone write safely removes the old credentials', async () => {
    const saved = {}, b = browser(saved);
    await b.login('admin', 1);
    const set = b.storage.setItem;
    b.storage.setItem = (key, value) => {
        if (key.startsWith('mc-logout-')) throw new Error('quota');
        set(key, value);
    };
    await b.node('btn-logout').fire('click');
    assert.equal(saved.token, undefined);
    assert.equal(saved.user, undefined);
    assert.ok(b.node('toast-container').children.some(n => n.textContent === '已退出登录'));
});

test('a refreshed no-lock tab retries a previously failed shared logout tombstone', async () => {
    const saved = {}, tab = {}, first = browser(saved, {now:Date.now()}, tab, {});
    await first.login('admin', 1);
    const set = first.storage.setItem;
    first.storage.setItem = (key, value) => {
        if (key.startsWith('mc-logout-')) throw new Error('temporary quota');
        set(key, value);
    };
    await first.node('btn-logout').fire('click');
    const refreshed = browser(saved, {now:Date.now()}, tab, {});
    await tick();
    assert.equal(refreshed.calls.some(call => call.url.endsWith('/auth/me')), false);
    const fresh = browser(saved);
    assert.equal(fresh.calls.some(call => call.url.endsWith('/auth/me')), false);
});

test('without Web Locks a matching 401 tombstones the rejected session for other pages', async () => {
    const saved = {token:'expired', user:JSON.stringify({id:1, username:'admin', role:'admin', _mcSession:'expired-session'})};
    const b = browser(saved, {now:Date.now()}, {}, {});
    b.request('/auth/me').reply({detail:'expired'}, 401);
    await tick();
    const fresh = browser(saved);
    assert.equal(fresh.calls.some(call => call.url.endsWith('/auth/me')), false);
});

for (const failure of ['getItem', 'removeItem']) {
    test('failed shared logout ' + failure + ' leaves a fresh page locked and reports partial logout', async () => {
        const saved = {}, b = browser(saved);
        await b.login('admin', 1);
        const active = browser(saved);
        active.request('/auth/me').reply({user:JSON.parse(saved.user)});
        await tick();
        b.storage[failure] = () => { throw new Error('storage unavailable'); };
        await b.node('btn-logout').fire('click');
        assert.equal(b.node('user-name').textContent, '未登录');
        assert.ok(!b.node('toast-container').children.some(n => n.textContent === '已退出登录'));
        assert.match(b.node('login-error').textContent, /存储|本站数据/);
        const reloaded = browser(saved);
        assert.equal(reloaded.calls.length, 0);
        assert.equal(reloaded.node('user-name').textContent, '未登录');
        await tick();
        assert.equal(saved.token, undefined, 'reload retries the incomplete logout after storage recovers');
        await active.window.fire('storage', {key:null});
        assert.equal(active.node('user-name').textContent, '未登录');
    });
}

test('tab-local logout intent survives reload when all shared storage operations fail', async () => {
    const saved = {}, local = {}, clock = {now:Date.now()}, b = browser(saved, clock, local);
    await b.login('user', 2);
    for (const method of ['getItem','setItem','removeItem']) b.storage[method] = () => { throw new Error('offline'); };
    await b.node('btn-logout').fire('click');
    const reload = browser(saved, clock, local);
    assert.equal(reload.calls.length, 0);
    assert.equal(reload.node('user-name').textContent, '未登录');
});

for (const manualLogout of [false, true]) {
    test('peer 401 during a pending rotation ' + (manualLogout ? 'respects an explicit logout' : 'allows the initiating renewal'), async () => {
        const saved = {}, b = browser(saved);
        await b.login('admin', 1);
        const peer = browser(saved);
        const me = peer.request('/auth/me');
        const changing = submitPasswordChange(b);
        changing.ignoreAbort = true;
        me.reply({detail:'password version changed'}, 401);
        await tick();
        await b.window.fire('storage', {key:'token'});
        if (manualLogout) await b.node('btn-logout').fire('click');
        changing.reply({access_token:'replacement',user:{id:1, role:'admin', username:'admin'}});
        await tick();
        assert.equal(saved.token, manualLogout ? undefined : 'replacement');
        assert.equal(b.node('user-name').textContent, manualLogout ? '未登录' : 'admin');
        if (manualLogout) assert.ok(changing.options.signal?.aborted);
    });
}

test('logout in a separate tab cancels the initiating rotation after a peer 401', async () => {
    const saved = {}, b = browser(saved);
    await b.login('admin', 1);
    const active = browser(saved);
    active.request('/auth/me').reply({user:JSON.parse(saved.user)});
    await tick();
    const verifier = browser(saved);
    const change = submitPasswordChange(b);
    change.ignoreAbort = true;
    verifier.request('/auth/me').reply({detail:'version changed'}, 401);
    await tick();
    await active.node('btn-logout').fire('click');
    await b.window.fire('storage', {key:'token'});
    assert.ok(change.options.signal?.aborted);
    change.reply({access_token:'stale', user:{id:1, username:'admin', role:'admin'}});
    await tick();
    assert.equal(saved.token, undefined);
    assert.equal(b.node('user-name').textContent, '未登录');
});

for (const phase of ['partial failure', 'final write']) {
    test('a concurrent replacement during credential installation survives ' + phase, async () => {
        const saved = {}, b = browser(saved), replacement = {};
        await b.login('admin', 1);
        await browser(replacement).login('developer', 3);
        const write = b.storage.setItem;
        b.storage.setItem = (key, value) => {
            if (key === 'token') {
                if (phase === 'final write') write(key, value);
                Object.assign(saved, replacement);
                if (phase === 'partial failure') throw new Error('quota');
            } else write(key, value);
        };
        await b.login('user', 2);
        assert.equal(b.node('user-name').textContent, '未登录');
        assert.deepEqual(saved, replacement);
    });
}

test('a peer cleans up a definitively rejected token if its rotation never completes', async () => {
    const saved = {}, clock = {now:Date.now()}, b = browser(saved, clock);
    await b.login('admin', 1);
    const peer = browser(saved, clock);
    submitPasswordChange(b);
    peer.request('/auth/me').reply({detail:'expired'}, 401);
    await tick();
    assert.equal(saved.token, 'token1');
    assert.equal(peer.node('user-name').textContent, '未登录');
    const deadline = [...peer.timeouts.values()].find(timer => timer.ms >= 5000 && timer.ms <= 60000);
    assert.ok(deadline);
    peer.fireTimers(deadline.ms);
    await tick();
    assert.equal(saved.token, undefined);
});

test('a canceled rotation queued behind a browser storage lock cannot install its response', async () => {
    const saved = {}, navigator = {}, b = browser(saved, undefined, undefined, navigator);
    await b.login('admin', 1);
    let release;
    navigator.locks = {request:(name, commit)=>new Promise(resolve=>{ release = () => resolve(commit()); })};
    const change = submitPasswordChange(b);
    change.reply({access_token:'late',user:JSON.parse(saved.user)});
    await tick();
    await b.node('btn-cancel-change-pwd').fire('click');
    release();
    await tick();
    assert.equal(saved.token, 'token1');
});


test('open login dialog hides both registration controls when the server disables sign-up', async () => {
    const b = browser({}, undefined, undefined, undefined, true, false);
    await tick();
    assert.equal(b.node('auth-register-tab').hidden, true);
    assert.equal(b.node('register-form').hidden, true);
    assert.equal(b.node('login-form').classList.contains('active'), true);
    const actions = b.calls.length;
    b.node('reg-username').value = 'disabled_test';
    b.node('reg-password').value = 'some-password';
    await b.node('register-form').fire('submit');
    assert.equal(b.calls.length, actions);
});


test('administrator dashboard refreshes at 15 seconds without overlapping and aborts on navigation', async () => {
    const b = browser();
    await b.login('admin', 1);
    b.window.navigate('admin-dashboard');
    const pending = b.request('/admin/stats');
    const interval = [...b.intervals.values()].find(timer => timer.ms === 15000);
    assert.ok(interval);
    interval.fn();
    assert.equal(b.calls.filter(call => call.url.endsWith('/admin/stats')).length, 1);
    pending.reply({running_apps:1,total_apps:2,online_sessions:3,
        unhealthy_apps:[{name:'<Demo>',app_id:'demo',restart_limit:2,restart_count:1}],
        recent_audit:['[2026-12-08 10:00:00] 登录成功 | 账号: test | 来源 IP: 192.0.2.1']});
    await tick();
    assert.equal(b.node('adm-stat-running').textContent, '1 / 2');
    assert.match(b.node('adm-health-current').innerHTML, /&lt;Demo&gt;.*data-appid="demo"/);
    assert.match(b.node('adm-recent-audit').innerHTML, /192\.0\.2\.1/);
    interval.fn();
    const refresh = b.request('/admin/stats');
    b.window.navigate('admin-users');
    assert.equal(refresh.options.signal.aborted, true);
    assert.ok(![...b.intervals.values()].some(timer => timer.ms === 15000));
});


test('app details allow saving running service policy for its next start', async () => {
    const b = browser();
    await b.login('admin', 1);
    const app = {app_id:'demo', name:'Demo', status:'running', runtime_backend:'native',
        runtime_type:'python', execution_mode:'service', can_manage:true, health_path:'/health',
        restart_limit:2, max_memory_mb:256, max_disk_mb:1024};
    b.window.navigate('detail',{appId:'demo'});
    b.request('/apps/demo/detail').reply(app);
    await tick();
    await b.node('detail-tab-policy').fire('click');
    assert.equal(b.node('app-policy-panel').hidden, false);
    assert.equal(b.node('btn-save-app-policy').disabled, false);
    assert.equal(b.node('btn-check-app-health').disabled, false);
    const pending = b.node('btn-check-app-health').onclick();
    const check = b.request('/apps/demo/health-check');
    assert.equal(check.options.method, 'POST');
    check.reply({healthy:true, checked_at:'2026-12-08T14:00:00Z'});
    await pending;
    assert.match(b.node('app-policy-status').textContent,/检查通过/);

    b.node('policy-restart-limit').value = '3';
    const runningSave = b.node('app-policy-form').onsubmit({preventDefault(){}});
    const runningRequest = b.request('/apps/demo/policy');
    assert.equal(JSON.parse(runningRequest.options.body).restart_limit, 3);
    runningRequest.reply({message:'saved'});
    await tick();
    b.request('/apps/demo/detail').reply({...app,restart_limit:3});
    await runningSave;
    assert.match(b.node('app-policy-status').textContent,/下次启动后生效/);

    b.window.navigate('detail',{appId:'demo'});
    b.request('/apps/demo/detail').reply({...app,status:'stopped'});
    await tick();
    assert.equal(b.node('btn-save-app-policy').disabled, false);
    assert.equal(b.node('btn-check-app-health').disabled, true);
    b.node('policy-restart-limit').value = '3';
    const saving = b.node('app-policy-form').onsubmit({preventDefault(){}});
    const save = b.request('/apps/demo/policy');
    assert.equal(JSON.parse(save.options.body).restart_limit, 3);
    save.reply({message:'saved'});
    await tick();
    b.request('/apps/demo/detail').reply({...app,status:'stopped',restart_limit:3});
    await saving;
    assert.match(b.node('app-policy-status').textContent,/已保存/);
});

test('detail tabs keep operations visible and stop resource polling after navigation', async () => {
    const b = browser();
    await b.login('admin', 1);
    b.window.navigate('detail', {appId:'demo'});
    b.request('/apps/demo/detail').reply({app_id:'demo', name:'Demo', version:'1.0', status:'running',
        runtime_backend:'native', runtime_type:'python', execution_mode:'service', can_manage:true,
        max_memory_mb:256, max_disk_mb:1024});
    await tick();
    assert.equal(b.node('app-info-panel').hidden, false);
    assert.equal(b.node('app-preflight-panel').hidden, true);
    await b.node('detail-tab-preflight').fire('click');
    assert.equal(b.node('app-preflight-panel').hidden, false);
    assert.equal(b.node('detail-tab-preflight')['aria-selected'], 'true');
    await b.node('detail-tab-logs').fire('click');
    assert.equal(b.node('app-logs-panel').hidden, false);
    assert.equal(b.node('app-env-panel').hidden, true);
    const resources = b.request('/apps/demo/resource-summary');
    resources.reply({usage:{state:'running',cpu_percent:1.5,memory_mb:64,sampled_at:'2026-12-26T05:00:00Z'},
        disk_mb:12.5,disk_limit_mb:1024});
    await tick();
    assert.equal(b.node('detail-resource-cpu').textContent, '1.5%');
    assert.equal(b.node('detail-resource-disk').textContent, '12.5 MB / 1024 MB');
    b.window.navigate('market');
    assert.equal(b.node('detail-resource-cpu').textContent, '—');
    assert.ok(![...b.intervals.values()].some(timer => timer.ms === 15000));
});
