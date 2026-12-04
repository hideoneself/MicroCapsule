// Execute the real presentation/upload helpers without application boot or a network.
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const source = fs.readFileSync(require('node:path').join(__dirname, '../static/js/app.js'), 'utf8');
const begin = source.indexOf('    function runtimeRailHtml(');
const end = source.indexOf('    async function loadDetail(', begin);
assert.ok(begin >= 0 && end > begin, 'runtime rail renderer must exist');
const ctx = vm.createContext({
    escapeHtml: value => String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])),
});
vm.runInContext(source.slice(begin, end), ctx);
const render = app => ctx.runtimeRailHtml(app);
const app = {can_manage:true, runtime_backend:'docker', runtime_id_summary:'abcdef012345', container_health:'healthy'};
let html = render(app);
assert.match(html, /Docker/);
assert.match(html, /健康/);
assert.match(html, /abcdef012345/);
assert.match(html, /aria-hidden="true"/);
assert.equal(render({...app, can_manage:false}), '', 'access-only users get no runtime rail');
html = render({...app, runtime_backend:'/var/run/docker.sock', container_health:'<script>', runtime_id_summary:'f'.repeat(64)});
assert.doesNotMatch(html, /docker\.sock|<script>|f{64}/, 'unexpected backend/identity/health never rendered verbatim');
assert.match(render({...app, container_health:'unavailable'}), /暂不可用/);
assert.match(render({...app, runtime_backend:'native', runtime_id_summary:'', container_health:'not_applicable'}), /Python/);
// Cards keep runtime internals out of access-only browsing, while managers have explicit operations.
const presentationBegin = source.indexOf('    // Permission and resource presentation');
const presentationEnd = source.indexOf('    // End permission and resource presentation', presentationBegin);
vm.runInContext(source.slice(presentationBegin, presentationEnd), ctx);
const cardBegin = source.indexOf('    function renderAppCard(');
const cardEnd = source.indexOf('    function renderPagination(', cardBegin);
vm.runInContext(source.slice(cardBegin, cardEnd), ctx);
const cardApp = {...app, app_id:'demo',name:'Demo',version:'1.0',status:'running',max_memory_mb:8192};
const accessCard = ctx.renderAppCard({...cardApp,can_manage:false});
assert.doesNotMatch(accessCard, /Docker|abcdef012345|健康|8192|data-action="detail"|data-action="start"|data-action="stop"/);
assert.match(accessCard, /data-action="visit"/);
assert.deepEqual([...ctx.renderAppCard(cardApp).matchAll(/<button\b[^>]*\bdata-action="([^"]+)"/g)].map(match=>match[1]), ['start','stop','visit','detail']);


const uploadBegin = source.indexOf('    async function apiUpload(');
const uploadEnd = source.indexOf('\n    }', uploadBegin) + 6;
let sent;
class XHR {
    constructor() {this.upload = {}; this.status = 200; this.responseText = '{}';}
    open() {}
    setRequestHeader() {}
    send(form) {sent = form; this.onload();}
}
const uploadCtx = vm.createContext({XMLHttpRequest:XHR, FormData, API_BASE:'/api', state:{token:'test'}, window:{}});
vm.runInContext(source.slice(uploadBegin, uploadEnd), uploadCtx);
(async () => {
    await uploadCtx.apiUpload('/apps/upload', new Blob(['zip']), null, {runtime_type:'oci'});
    assert.equal(sent.get('runtime_type'), 'oci', 'OCI selection must reach the API form');
    assert.ok(sent.get('file'));
    await uploadCtx.apiUpload('/admin/upgrades', new Blob(['upgrade']), null);
    assert.equal(sent.get('runtime_type'), null, 'platform upgrade upload remains compatible');
    console.log('Runtime rail/card privacy and upload form regressions passed');
})();
