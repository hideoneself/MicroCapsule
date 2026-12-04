const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(path.join(__dirname, '../static/js/app.js'), 'utf8');
const template = fs.readFileSync(path.join(__dirname, '../templates/index.html'), 'utf8');
const styles = fs.readFileSync(path.join(__dirname, '../static/css/style.css'), 'utf8');
function element(tag='div') {
    return {tag,children:[],dataset:{},attributes:{},textContent:'',className:'',disabled:false,
        appendChild(child){this.children.push(child);},setAttribute(k,v){this.attributes[k]=v;},
        addEventListener(type,fn){this[type]=fn;}};
}

test('account and administrator session controls are present and accessible', () => {
    for (const id of ['dropdown-sessions', 'session-dialog', 'session-list', 'btn-session-logout-others',
        'admin-session-dialog', 'admin-session-list', 'security-policy-form', 'security-policy-status']) {
        assert.match(template, new RegExp('id="' + id + '"'));
    }
    assert.match(template, /aria-live="polite"/);
    assert.match(styles, /\.session-status-rail/);
    assert.match(styles, /@media\s*\(max-width:\s*600px\)/);
});

test('session rendering uses DOM text nodes rather than interpolated HTML', () => {
    assert.match(source, /function renderSessionLedger\(/);
    assert.match(source, /document\.createElement\(['"]article['"]\)/);
    assert.match(source, /\.textContent\s*=/);
    const start = source.indexOf('function renderSessionLedger(');
    const end = source.indexOf('// End session management', start);
    assert.ok(start >= 0 && end > start);
    assert.doesNotMatch(source.slice(start, end), /innerHTML\s*=/);
});

test('device ledger safely renders untrusted labels and never offers current-session revoke', () => {
    const vm = require('node:vm');
    const start = source.indexOf('    function sessionState(');
    const end = source.indexOf('    function sessionRequestCurrent(', start);
    const ctx = vm.createContext({document:{createElement:tag=>element(tag)},formatTime:value=>value || '—'});
    vm.runInContext(source.slice(start,end),ctx);
    const container=element();
    ctx.renderSessionLedger(container,[
        {session_id:'current',current:true,device_label:'<img src=x onerror=alert(1)>',client_ip:'127.0.0.1'},
        {session_id:'other',current:false,device_label:'Laptop',client_ip:'10.0.0.2'},
    ],{onRevoke(){}});
    assert.equal(container.children.length,2);
    assert.equal(container.children[0].children[1].children[0].children[0].textContent,'<img src=x onerror=alert(1)>');
    assert.equal(container.children[0].children.length,2,'current device has no revoke button');
    assert.equal(container.children[1].children.at(-1).textContent,'退出此设备');
});

test('server logout is attempted before browser credentials are removed', () => {
    const start = source.indexOf('async function logout()');
    const end = source.indexOf('async function finishLogout', start);
    const body = source.slice(start, end);
    const server = body.indexOf('/auth/logout');
    const storageCleanup = body.indexOf('markSharedLogout');
    assert.ok(server >= 0 && storageCleanup > server, 'server session must be revoked before browser credential cleanup');
    assert.match(body, /err\.status\s*!==\s*401/);
});

test('admin user rows expose session management and policy uses strict fields', () => {
    assert.match(source, /data-action=\\"user-sessions\\"/);
    assert.match(source, /\/admin\/users\/.*\/sessions/);
    assert.match(source, /\/admin\/security-policy/);
    for (const field of ['account_failure_limit','account_lock_seconds','ip_attempt_limit','ip_window_seconds',
        'session_lifetime_seconds','session_idle_seconds','session_touch_seconds','retention_seconds','prune_batch_size']) {
        assert.match(template, new RegExp('name="' + field + '"'));
    }
    assert.match(source, /touch.*idle|session_touch_seconds[^\n]+session_idle_seconds/s);
});

test('private session requests are generation-bound and abortable', () => {
    assert.match(source, /sessionUiVersion/);
    assert.match(source, /adminSessionUiVersion/);
    assert.match(source, /AbortController/);
    assert.match(source, /closeSessionDialog/);
    assert.match(source, /closeAdminSessionDialog/);
});
