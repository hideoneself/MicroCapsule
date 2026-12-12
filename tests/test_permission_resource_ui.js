// Real render/lifecycle functions in a small DOM harness; no app boot or server.
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const {test} = require('node:test');
const source = fs.readFileSync(require('node:path').join(__dirname, '../static/js/app.js'), 'utf8');
const styles = fs.readFileSync(require('node:path').join(__dirname, '../static/css/style.css'), 'utf8');
const template = fs.readFileSync(require('node:path').join(__dirname, '../templates/index.html'), 'utf8');
const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const plain = value => JSON.parse(JSON.stringify(value));
function region(start, end) {
    const a = source.indexOf(start), b = source.indexOf(end, a + start.length);
    assert.ok(a >= 0 && b > a, 'required UI implementation exists: ' + start);
    return source.slice(a, b);
}
function helpers(extra = {}) {
    const ctx = vm.createContext({escapeHtml, ...extra});
    vm.runInContext(region('    // Permission and resource presentation', '    // End permission and resource presentation'), ctx);
    return ctx;
}
const actions = html => [...html.matchAll(/<button\b[^>]*\bdata-action="([^"]+)"/g)].map(m => m[1]);
const app = {app_id:'demo', name:'Demo', version:'1.0', status:'running', port:5000, can_manage:true};

test('platform script and stylesheet share the installed release version placeholder', () => {
    const script = template.match(/<script\b[^>]*src="(\/static\/js\/app\.js[^"]*)"/)?.[1];
    const stylesheet = template.match(/<link\b[^>]*href="(\/static\/css\/style\.css[^"]*)"/)?.[1];
    assert.equal(script, '/static/js/app.js?v=__ASSET_VERSION__');
    assert.equal(stylesheet, '/static/css/style.css?v=__ASSET_VERSION__');
});

test('application permission dialog is centered in the viewport', () => {
    const rule = styles.match(/\.permission-dialog\s*\{([^}]+)\}/)?.[1] || '';
    assert.match(rule, /position\s*:\s*fixed/);
    assert.match(rule, /inset\s*:\s*0/);
    assert.match(rule, /margin\s*:\s*auto/);
});

test('market actions follow effective permissions, order and running state', () => {
    const ctx = helpers();
    for (const identity of ['admin','owner','manager']) {
        assert.deepEqual(actions(ctx.marketActionHtml({...app, identity})), ['start','stop','visit','detail']);
    }
    const html = ctx.marketActionHtml({...app, can_manage:false, status:'stopped'});
    assert.deepEqual(actions(html), ['visit']);
    assert.match(html, /disabled/);
    assert.match(html, />应用未运行<\//, 'stopped visit status is visible text, not only a hover tooltip');
    assert.doesNotMatch(html, /运行时|Docker|详情/);
});

test('running market cards provide a visit surface and retain explicit buttons', () => {
    const ctx = vm.createContext({escapeHtml});
    vm.runInContext(region('    function renderAppCard(', '    function renderPagination('), ctx);
    if (source.includes('    // Permission and resource presentation')) {
        vm.runInContext(region('    // Permission and resource presentation', '    // End permission and resource presentation'), ctx);
    }
    const card = ctx.renderAppCard(app);
    assert.match(card, /^<div class="app-card status-running" data-action="visit" data-appid="demo">/);
    assert.deepEqual(actions(card), ['start','stop','visit','detail']);
    assert.deepEqual(actions(ctx.renderAppCard({...app, can_manage:false})), ['visit']);
    const stopped = ctx.renderAppCard({...app, status:'stopped'});
    assert.match(stopped, /^<div class="app-card status-stopped">/);
    assert.deepEqual(actions(stopped), ['start','stop','visit','detail']);
    assert.doesNotMatch(ctx.renderAppCard({...app, can_manage:false,status:'error'}), /异常|status-error/, 'access-only cards use the available/unavailable state only');
});

test('market offers card and list view controls', () => {
    assert.match(template, /class="[^"]*market-view-btn[^"]*"[^>]*data-view="card"/);
    assert.match(template, /class="[^"]*market-view-btn[^"]*"[^>]*data-view="list"/);
});

test('market list exposes the same fields and effective actions as cards', () => {
    const ctx = vm.createContext({escapeHtml});
    vm.runInContext(region('    function renderAppCard(', '    function renderPagination('), ctx);
    vm.runInContext(region('    // Permission and resource presentation', '    // End permission and resource presentation'), ctx);
    const manager = ctx.renderAppList([app]);
    for (const text of ['Demo','demo','1.0','运行中','操作']) assert.match(manager, new RegExp(text));
    assert.match(manager, /<button type="button" class="market-app-name" data-action="visit" data-appid="demo">Demo<\/button>/);
    assert.deepEqual(actions(manager), ['visit','start','stop','visit','detail']);
    const reader = ctx.renderAppList([{...app,can_manage:false,status:'error'}]);
    assert.doesNotMatch(reader, /market-app-name/);
    assert.deepEqual(actions(reader), ['visit']);
    assert.doesNotMatch(reader, /异常|badge-error/);
});

test('resource cells handle first sample, unavailable Docker, zero values and stopped apps', () => {
    const ctx = helpers();
    for (const [value, want] of [
        [{state:'running', cpu_percent:1.8, memory_mb:86}, 'CPU 1.8% · 内存 86 MB'],
        [{state:'running', cpu_percent:null, memory_mb:8.25}, 'CPU — · 内存 8.3 MB'],
        [{state:'running', cpu_percent:0, memory_mb:0}, 'CPU 0% · 内存 0 MB'],
        [{state:'stopped'}, '未运行'], [{state:'unavailable'}, '获取失败'],
        [undefined, '获取失败'], [{state:'running',cpu_percent:NaN,memory_mb:Infinity}, '获取失败'],
    ]) assert.equal(ctx.resourceCell(value), want);
});

test('dashboard rows contain resource values and no app action buttons', () => {
    const ctx = helpers();
    vm.runInContext(region('    function renderAppRow(', '    // ============================================================\n    //  应用市场'), ctx);
    const html = ctx.renderAppRow(app, {state:'running',cpu_percent:1.8,memory_mb:86});
    assert.deepEqual(actions(html), []);
    assert.match(html, /CPU 1.8% · 内存 86 MB/);
});

test('permission rows show tri-state controls and lock inherent admin and owner grants', () => {
    const ctx = helpers();
    const row = {app_id:'<demo>',name:'<Demo>',owner_id:7,permission:'access',effective_permission:'access',locked_reason:null};
    const html = ctx.permissionRowHtml(row, 0);
    assert.match(html, /&lt;Demo&gt;/);
    assert.match(html, /所有者 #7/);
    for (const text of ['无权限','仅访问','可管理']) assert.ok(html.includes(text));
    assert.match(html, /value="access" selected/);
    for (const reason of ['admin','owner']) {
        const locked = ctx.permissionRowHtml({...row,permission:'none',effective_permission:'manage',locked_reason:reason}, 1);
        assert.match(locked, /disabled/);
        assert.match(locked, /value="manage" selected/);
        assert.match(locked, reason === 'admin' ? /管理员固有权限/ : /所有者固有权限/);
    }
    assert.deepEqual(plain(ctx.serializePermissions([
        {dataset:{appId:'a',initial:'none'},value:'none',disabled:false},
        {dataset:{appId:'b',initial:'manage'},value:'access',disabled:false},
        {dataset:{appId:'c',initial:'none'},value:'manage',disabled:false},
        {dataset:{appId:'owner'},value:'manage',disabled:true},
    ], 'revision')), {revision:'revision', permissions:[{app_id:'b',permission:'access'},{app_id:'c',permission:'manage'}]});
});

test('disabled and hidden delegated controls cannot dispatch actions', () => {
    const ctx = helpers();
    const button = {disabled:false, getAttribute:()=>null, closest:()=>null};
    assert.equal(ctx.canHandleAction(button), true);
    assert.equal(ctx.canHandleAction({...button,disabled:true}), false);
    assert.equal(ctx.canHandleAction({...button,closest:()=>({})}), false);
    assert.equal(ctx.canHandleAction({...button,getAttribute:()=> 'true'}), false);
});

function element() {
    return {innerHTML:'',textContent:'',disabled:false,dataset:{},style:{},setAttribute(name,value){this[name]=value;},classList:{add(){},remove(){},toggle(){}},focus(){this.focused=true;}};
}
function lifecycleHarness() {
    const cells = [Object.assign(element(), {dataset:{resourceAppid:'a'}}), Object.assign(element(), {dataset:{resourceAppid:'b'}})];
    const pending = [], intervals = new Map(); let nextTimer = 0;
    const ctx = helpers({
        AbortController,setTimeout:(fn,ms)=>0,clearTimeout(){},
        state:{token:'token',user:{role:'user'},currentPage:'dashboard'},
        DOM:{recentApps:{querySelectorAll:()=>cells},pages:[],navItems:[],statApps:element(),statRunning:element(),statUsers:element(),statLogs:element()},
        api:(method,url)=>new Promise((resolve,reject)=>pending.push({method,url,resolve,reject})),
        setInterval:(fn,ms)=>{const id=++nextTimer;intervals.set(id,{fn,ms});return id;},
        clearInterval:id=>intervals.delete(id),
        document:{getElementById:()=>null,querySelector:()=>null}, $:()=>null,
        invalidateView(){}, authAttempt:0, _inactivityTimer:null, loadDashboard(){}, memoryRefreshTimer:null, toast(){}, showLogin(){},updateUserUI(){},updateNav(){},
        pendingRestore:null, rejectedSession:null, lastActivity:0, cancelPasswordChange(){},
        localStorage:{getItem:()=>null,removeItem(){}}, closePermissionEditor(){}, invalidateMarket(){},
    });
    vm.runInContext(region('    function storedSession(', '    let authAttempt'),ctx);
    vm.runInContext(region('    let dashboardRefreshTimer', '    async function loadDashboard('),ctx);
    vm.runInContext(region('    function navigate(', '    function refreshCurrentPage('),ctx);
    vm.runInContext(region('    async function withCredentialLock(', '    function saveAuthenticatedUser('),ctx);
    vm.runInContext(region('    async function logout(', '    function updateUserUI('),ctx);
    return {ctx,cells,pending,intervals};
}

test('resources merge by app ID, skip pending ticks and suppress logged-out responses', async () => {
    const {ctx,cells,pending,intervals} = lifecycleHarness();
    ctx.startDashboardResources();
    assert.equal(intervals.size,1);
    assert.equal([...intervals.values()][0].ms,5000);
    assert.equal(pending[0].url,'/apps/resources');
    ctx.refreshDashboardResources();
    assert.equal(pending.length,1,'a pending sample must not be superseded by another dispatch');
    pending[0].resolve({items:{a:{state:'stopped'},b:{state:'unavailable'}}}); await new Promise(setImmediate);
    assert.equal(cells[0].textContent,'未运行');assert.equal(cells[1].textContent,'获取失败');
    ctx.navigate('unknown');assert.equal(intervals.size,0);
    ctx.state.currentPage='dashboard';ctx.startDashboardResources();
    const late=pending.at(-1);ctx.logout();assert.equal(intervals.size,0);
    late.resolve({items:{a:{state:'running',cpu_percent:80,memory_mb:60}}});await new Promise(setImmediate);
    assert.equal(cells[0].textContent,'未运行','logged-out result must not update the page');
});

test('ordinary users can open an empty authorized market', async () => {
    const {ctx,pending,DOM}=marketHarness();
    const load=ctx.loadMarket();pending[0].resolve({items:[],total:0});await load;
    assert.match(DOM.appGrid.innerHTML,/暂无已授权应用，请联系管理员/);
});

function permissionHarness() {
    const ids=['permission-dialog','permission-title','permission-list','permission-status','btn-permission-save','btn-permission-reload','btn-permission-close'];
    const nodes=Object.fromEntries(ids.map(id=>[id,element()]));
    nodes['permission-dialog'].open=false;
    nodes['permission-dialog'].showModal=function(){this.open=true;};
    nodes['permission-dialog'].close=function(){this.open=false;};
    let controls=[];
    Object.defineProperty(nodes['permission-list'],'innerHTML',{
        get(){return this.html||'';},set(html){
            this.html=html;
            controls=[...html.matchAll(/<select\b([^>]*)>([\s\S]*?)<\/select>/g)].map(([,attrs,opts])=>({
                dataset:{appId:attrs.match(/data-app-id="([^"]*)"/)[1],initial:opts.match(/value="([^"]*)" selected/)[1]},
                disabled:/\bdisabled\b/.test(attrs), value:opts.match(/value="([^"]*)" selected/)[1],
            }));
        },
    });
    nodes['permission-list'].querySelectorAll=()=>controls;
    const pending=[];
    const trigger=element();
    const ctx=helpers({state:{token:'token',user:{role:'admin'},currentPage:'admin-users'},
        document:{getElementById:id=>nodes[id],activeElement:trigger},
        api:(method,url,body)=>new Promise((resolve,reject)=>pending.push({method,url,body,resolve,reject})),
    });
    vm.runInContext(region('    let permissionEditor', '    async function loadLogs('),ctx);
    return {ctx,nodes,pending,controls:()=>controls,trigger};
}
const permissionResponse=(user=9,permission='manage')=>({revision:'1234',user:{id:user,username:'reader',role:'user'},items:[
    {app_id:'demo',name:'Demo',owner_id:7,permission,effective_permission:permission,locked_reason:null},
    {app_id:'owned',name:'Own',owner_id:user,permission:'none',effective_permission:'manage',locked_reason:'owner'},
]});

test('permission editor loads admin endpoint, saves downgrade/revoke and reloads server result',async()=>{
    const {ctx,nodes,pending,controls,trigger}=permissionHarness();
    const opened=ctx.openPermissionEditor(9);
    assert.equal(nodes['permission-dialog'].open,true);
    assert.equal(nodes['btn-permission-save'].disabled,true);
    assert.equal(pending[0].url,'/admin/users/9/app-permissions');
    pending[0].resolve(permissionResponse());await opened;
    assert.equal(controls()[0].value,'manage');
    assert.equal(controls()[1].disabled,true);
    for(const permission of ['access','none']) {
        controls()[0].value=permission;
        const saved=ctx.saveUserPermissions();
        const put=pending.at(-1);
        assert.equal(put.method,'PUT');
        assert.deepEqual(plain(put.body),{revision:'1234',permissions:[{app_id:'demo',permission}]});
        assert.equal(nodes['btn-permission-save'].disabled,true);
        assert.match(nodes['permission-status'].textContent,/保存/);
        put.resolve(permissionResponse(9,permission));await new Promise(setImmediate);
        const reload=pending.at(-1);assert.equal(reload.method,'GET');
        reload.resolve(permissionResponse(9,permission));await saved;
        assert.equal(controls()[0].value,permission);
        assert.match(nodes['permission-status'].textContent,/已保存/);
    }
    ctx.closePermissionEditor();assert.equal(nodes['permission-dialog'].open,false);assert.equal(trigger.focused,true);
});

test('permission errors retain edits and late responses cannot populate another user',async()=>{
    const {ctx,nodes,pending,controls}=permissionHarness();
    const a=ctx.openPermissionEditor(9);
    const b=ctx.openPermissionEditor(10);
    pending[1].resolve(permissionResponse(10,'access'));await b;
    pending[0].resolve(permissionResponse(9,'manage'));await a;
    assert.equal(controls()[0].value,'access');
    controls()[0].value='none';
    const saved=ctx.saveUserPermissions();pending.at(-1).reject(new Error('授权保存失败'));await saved;
    assert.equal(controls()[0].value,'none');
    assert.equal(nodes['btn-permission-save'].disabled,false);
    assert.match(nodes['permission-status'].textContent,/授权保存失败/);
    const failed=ctx.loadUserPermissions();pending.at(-1).reject(new Error('加载失败'));await failed;
    assert.equal(controls().length,0);assert.equal(nodes['btn-permission-save'].disabled,true);
    assert.match(nodes['permission-status'].textContent,/加载失败/);
});

test('closing a pending save and opening another user resets saving label',async()=>{
    const {ctx,nodes,pending,controls}=permissionHarness();
    const first=ctx.openPermissionEditor(9);pending[0].resolve(permissionResponse());await first;
    controls()[0].value='access';
    const save=ctx.saveUserPermissions();const oldPut=pending.at(-1);
    ctx.closePermissionEditor();
    const next=ctx.openPermissionEditor(10);pending.at(-1).resolve(permissionResponse(10));await next;
    assert.equal(nodes['btn-permission-save'].textContent,'保存权限');
    oldPut.resolve(permissionResponse());await save;
    assert.equal(nodes['btn-permission-save'].textContent,'保存权限');
});

test('delegated click handler uses disabled/hidden guard before any application action',()=>{
    const calls=[];
    let handler;
    const ctx=helpers({document:{addEventListener:(type,fn)=>handler=fn},
        actionApp:(id,action)=>calls.push(action), navigate:()=>calls.push('detail'),
        window:{visitApp:()=>calls.push('visit')},openPermissionEditor:()=>calls.push('permissions')});
    vm.runInContext(region('    document.addEventListener("click", function(e) {\n        var btn', '    // 用户设置下拉菜单'),ctx);
    for(const action of ['start','stop','visit','detail','user-permissions']) {
        const button={disabled:false,dataset:{action,appid:'a',uid:'7'},getAttribute:()=>null,closest:()=>null};
        handler({target:{closest:()=>({...button,disabled:true})}});
        handler({target:{closest:()=>({...button,closest:()=>({})})}});
        assert.equal(calls.length,0);
    }
    const enabled={disabled:false,dataset:{action:'visit',appid:'a'},getAttribute:()=>null,closest:()=>null};
    handler({target:{closest:()=>enabled}});assert.deepEqual(calls,['visit']);
});

test('ordinary user market navigation remains visible',()=>{
    let marketHidden;
    const ctx=vm.createContext({state:{user:{role:'user'}},
        DOM:{navUpload:element(),navTasks:element()},
        document:{getElementById:id=>id==='nav-market'?{classList:{toggle:(name,value)=>marketHidden=value}}:null}});
    vm.runInContext(region('    function updateNav(', '    // ============================================================\n    //  路由'),ctx);
    ctx.updateNav();assert.equal(marketHidden,false);
});

test('dashboard app loading cannot restart polling after navigation or overwrite a newer refresh',async()=>{
    const {ctx,pending,intervals}=lifecycleHarness();
    vm.runInContext(region('    async function loadDashboard(', '    // ============================================================\n    //  应用市场'),ctx);
    const first=ctx.loadDashboard();const old=pending[0];
    const second=ctx.loadDashboard();pending[1].resolve({items:[app],total:1});await second;
    assert.equal(intervals.size,1);
    const html=ctx.DOM.recentApps.innerHTML;
    old.resolve({items:[],total:0});await first;
    assert.equal(ctx.DOM.recentApps.innerHTML,html);
    const third=ctx.loadDashboard();const late=pending.at(-1);
    ctx.navigate('unknown');late.resolve({items:[],total:0});await third;
    assert.equal(intervals.size,0);assert.equal(ctx.DOM.recentApps.innerHTML,html);
});


test('resource responses slower than five seconds render without accumulating requests',async()=>{
    const {ctx,cells,pending,intervals}=lifecycleHarness();
    ctx.startDashboardResources();
    ctx.startDashboardResources();
    assert.equal(intervals.size,1,'restarting sampling must retain only one timer');
    assert.equal(pending.length,1,'restarting sampling must retain only one pending request');
    for(let completed=0;completed<4;completed++) {
        const timer=[...intervals.values()][0];
        // Multiple five-second ticks pass before the current network response arrives.
        timer.fn();timer.fn();timer.fn();
        assert.equal(pending.length,completed+1,'slow samples must not accumulate');
        pending[completed].resolve({items:{a:{state:'running',cpu_percent:completed+1,memory_mb:86}}});
        await new Promise(setImmediate);
        assert.equal(cells[0].textContent,'CPU '+(completed+1)+'% · 内存 86 MB');
        if(completed<3) timer.fn();
    }
    ctx.logout();assert.equal(intervals.size,0);
});

test('resource session changes reject old samples and release the pending slot safely',async()=>{
    const {ctx,cells,pending,intervals}=lifecycleHarness();
    ctx.state.user.id=1;ctx.startDashboardResources();
    ctx.state.token='reader-token';ctx.state.user={id:2,role:'user'};
    pending[0].resolve({items:{a:{state:'running',cpu_percent:99,memory_mb:99}}});
    await new Promise(setImmediate);
    assert.equal(cells[0].textContent,'','prior-account sample must not render');
    [...intervals.values()][0].fn();assert.equal(pending.length,2);
    pending[1].resolve({items:{a:{state:'stopped'}}});await new Promise(setImmediate);
    assert.equal(cells[0].textContent,'未运行');
});

function marketHarness() {
    const pending=[],toasts=[],details=[],visits=[],lifecycle=[];
    const DOM={filterTabs:[],marketSearch:{value:''},appGrid:element(),marketPagination:element(),pages:[],navItems:[]};
    let click;
    const ctx=helpers({state:{token:'reader-token',user:{id:2,role:'user'},currentPage:'market',marketPage:1,marketFilter:'all'},DOM,
        api:(method,url)=>new Promise((resolve,reject)=>pending.push({method,url,resolve,reject})),
        document:{getElementById:()=>null,querySelector:()=>null,addEventListener:(event,fn)=>click=fn},$:()=>null,
        toast:message=>toasts.push(message),renderPagination(){},
        stopDashboardResources(){},closePermissionEditor(){},memoryRefreshTimer:null,
        invalidateView(){}, authAttempt:0, clearTimeout(){}, _inactivityTimer:null, loadDashboard(){},
        updateUserUI(){},updateNav(){},showLogin(){},pendingRestore:null,rejectedSession:null,lastActivity:0,
        cancelPasswordChange(){},localStorage:{getItem:()=>null,removeItem(){}},
        loadDetail:id=>details.push(id),window:{visitApp:id=>visits.push(id)},actionApp:(id,action)=>lifecycle.push({id,action}),openPermissionEditor(){},
    });
    vm.runInContext(region('    function storedSession(', '    let authAttempt'),ctx);
    vm.runInContext(region('    let marketData =', '    async function loadAdminDashboard('),ctx);
    vm.runInContext(region('    async function loadMarket(', '    // 暴露到全局供 onclick 使用'),ctx);
    vm.runInContext(region('    function navigate(', '    function refreshCurrentPage('),ctx);
    vm.runInContext(region('    async function withCredentialLock(', '    function saveAuthenticatedUser('),ctx);
    vm.runInContext(region('    async function logout(', '    function updateUserUI('),ctx);
    vm.runInContext(region('    document.addEventListener("click", function(e) {\n        var btn', '    // 用户设置下拉菜单'),ctx);
    const button=(action,appId)=>({disabled:false,dataset:{action,appid:appId},getAttribute:()=>null,
        closest:selector=>selector==='#app-grid'?DOM.appGrid:null});
    return {ctx,DOM,pending,toasts,details,visits,lifecycle,button,click:button=>click({target:{closest:()=>button}})};
}

test('logout clears manager cards and old administrator responses cannot replace reader buttons or open detail',async()=>{
    const {ctx,DOM,pending,details,visits,button,click}=marketHarness();
    ctx.state.user={id:1,role:'admin'};ctx.state.token='admin-token';
    const initial=ctx.loadMarket();pending[0].resolve({items:[{...app,app_id:'private',name:'Admin private name'}],total:1});await initial;
    assert.deepEqual(actions(DOM.appGrid.innerHTML),['start','stop','visit','detail']);
    const staleDetail=button('detail','private');
    const oldAdmin=ctx.loadMarket();const oldResponse=pending[1];
    ctx.logout();assert.deepEqual(actions(DOM.appGrid.innerHTML),[],'logout removes prior-session actions immediately');
    ctx.state.user={id:2,role:'user'};ctx.state.token='reader-token';ctx.state.currentPage='market';
    const reader=ctx.loadMarket();pending[2].resolve({items:[{...app,app_id:'public',name:'Reader public',can_manage:false}],total:1});await reader;
    oldResponse.resolve({items:[{...app,app_id:'private',name:'Admin private name'}],total:1});await oldAdmin;
    assert.doesNotMatch(DOM.appGrid.innerHTML,/Admin private name|data-appid="private"/);
    assert.deepEqual(actions(DOM.appGrid.innerHTML),['visit']);
    click(staleDetail);click(button('start','private'));click(button('detail','public'));click(button('stop','public'));click(null);
    assert.deepEqual(details,[]);assert.equal(ctx.state.currentPage,'market');
    click(button('visit','public'));assert.deepEqual(visits,['public']);
});

test('latest market search/page owns rendering and pagination, while stale errors and navigation are ignored',async()=>{
    const {ctx,DOM,pending,toasts}=marketHarness();
    const older=ctx.loadMarket(1);DOM.marketSearch.value='new';const newer=ctx.loadMarket(2);
    pending[1].resolve({items:[{...app,name:'Latest search',can_manage:false}],total:24});await newer;
    const latestHtml=DOM.appGrid.innerHTML,latestPages=DOM.marketPagination.innerHTML;
    pending[0].resolve({items:[{...app,name:'Old search'}],total:72});await older;
    assert.equal(DOM.appGrid.innerHTML,latestHtml);assert.equal(DOM.marketPagination.innerHTML,latestPages);
    const failedOld=ctx.loadMarket(1);const fresh=ctx.loadMarket(2);
    pending[3].resolve({items:[{...app,name:'Fresh',can_manage:false}],total:1});await fresh;
    pending[2].reject(new Error('Old error'));await failedOld;assert.deepEqual(toasts,[]);
    const leaving=ctx.loadMarket();const late=pending[4];ctx.navigate('unknown');
    const cleared=DOM.appGrid.innerHTML;
    late.resolve({items:[{...app,name:'After navigation'}],total:1});await leaving;
    assert.equal(DOM.appGrid.innerHTML,cleared);assert.deepEqual(actions(cleared),[]);
});

test('market detects account changes even without logout and resets prior-account page/filter context',async()=>{
    const {ctx,DOM,pending}=marketHarness();
    const old=ctx.loadMarket(3,'running');
    ctx.state.token='another-token';ctx.state.user={id:8,role:'user'};DOM.marketSearch.value='old account query';
    const fresh=ctx.loadMarket();assert.match(pending[1].url,/page=1&/);
    assert.doesNotMatch(pending[1].url,/keyword|status=/);
    pending[1].resolve({items:[],total:0});await fresh;
    pending[0].resolve({items:[{...app,name:'Other account secret'}],total:1});await old;
    assert.doesNotMatch(DOM.appGrid.innerHTML,/Other account secret/);
});


test('current market manager actions still dispatch and account changes disable the accepted dataset immediately',async()=>{
    const {ctx,pending,details,lifecycle,button,click}=marketHarness();
    ctx.state.user={id:1,role:'admin'};ctx.state.token='admin-token';
    const load=ctx.loadMarket();pending[0].resolve({items:[app],total:1});await load;
    click(button('stop','demo'));assert.deepEqual(lifecycle,[{id:'demo',action:'stop'}]);
    click(button('start','demo'));assert.equal(lifecycle.length,1,'running start cannot dispatch');
    ctx.state.user={id:2,role:'user'};ctx.state.token='reader-token';
    click(button('detail','demo'));assert.deepEqual(details,[],'session change rejects even previously accepted buttons');
    ctx.state.user={id:1,role:'admin'};ctx.state.token='admin-token';
    click(button('detail','demo'));assert.deepEqual(details,['demo']);
});

test('resource pending slot remains single across navigation and is released on failure',async()=>{
    const {ctx,pending,intervals,cells}=lifecycleHarness();
    ctx.startDashboardResources();ctx.navigate('unknown');
    ctx.state.currentPage='dashboard';ctx.startDashboardResources();
    assert.equal(intervals.size,1);assert.equal(pending.length,1,'navigation must not create a second in-flight request');
    pending[0].resolve({items:{a:{state:'running',cpu_percent:99,memory_mb:99}}});await new Promise(setImmediate);
    assert.equal(cells[0].textContent,'','obsolete page response must not render');
    [...intervals.values()][0].fn();assert.equal(pending.length,2);
    pending[1].reject(new Error('network'));await new Promise(setImmediate);
    assert.equal(cells[0].textContent,'获取失败');
    [...intervals.values()][0].fn();assert.equal(pending.length,3,'error releases the request slot');
    pending[2].resolve({items:{a:{state:'stopped'}}});await new Promise(setImmediate);
    assert.equal(cells[0].textContent,'未运行');ctx.logout();
});

test('a stale grant save reloads the catalog and discards the obsolete edit',async()=>{
    const {ctx,nodes,pending,controls}=permissionHarness();
    const opened=ctx.openPermissionEditor(9);pending[0].resolve(permissionResponse());await opened;
    controls()[0].value='access';
    const save=ctx.saveUserPermissions();
    pending.at(-1).reject(Object.assign(new Error('已变更'),{status:409}));await new Promise(setImmediate);
    assert.equal(pending.at(-1).method,'GET');
    pending.at(-1).resolve(permissionResponse(9,'none'));await save;
    assert.equal(controls()[0].value,'none');
    assert.match(nodes['permission-status'].textContent,/变更/);
});

test('system performance shows CPU and memory together and keeps missing CPU distinct from zero', () => {
    const ctx = vm.createContext({});
    vm.runInContext(region('    function performanceOverviewHtml(', '    //  事件绑定'), ctx);
    const system = {total_mb: 2048, used_mb: 512, available_mb: 1536};
    const platform = {rss_mb: 96};
    const html = ctx.performanceOverviewHtml({...system, cpu_percent: 0}, platform);
    assert.match(html, /系统 CPU 使用率<\/span><strong>0\.0%/);
    assert.match(html, /系统内存使用率<\/span><strong>25\.0%/);
    assert.match(html, /平台进程/);
    const pending = ctx.performanceOverviewHtml({...system, cpu_percent: null}, platform);
    assert.match(pending, /系统 CPU 使用率<\/span><strong>—/);
    assert.match(pending, /aria-valuetext="暂无数据"/);
});

test('market identifies applications without a web interface and offers an explanatory action', () => {
    const ctx = vm.createContext({escapeHtml});
    vm.runInContext(region('    function renderAppCard(', '    function renderPagination('), ctx);
    vm.runInContext(region('    // Permission and resource presentation', '    // End permission and resource presentation'), ctx);
    const worker = {...app, web_ui:false, can_manage:false};
    const card = ctx.renderAppCard(worker);
    assert.match(card, /data-action="nonweb"/);
    assert.match(card, /无网页界面/);
    assert.deepEqual(actions(card), ['nonweb']);
    const list = ctx.renderAppList([worker]);
    assert.match(list, /无网页界面/);
    assert.deepEqual(actions(list), ['nonweb', 'nonweb']);
});
