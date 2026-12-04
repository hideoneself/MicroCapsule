const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(require('node:path').join(__dirname,'../static/js/app.js'),'utf8');
const begin=source.indexOf('    async function loadAppConfig('),end=source.indexOf('    async function saveAppConfig(',begin);
const textarea={value:'A secret',dataset:{appId:'A'}},status={textContent:'',style:{}};
const pending=[];
const ctx=vm.createContext({state:{currentAppId:'A'},document:{getElementById:id=>id==='app-runtime-config'?textarea:status},api:()=>new Promise((resolve,reject)=>pending.push({resolve,reject})),_configLoadVersion:0});
vm.runInContext(source.slice(begin,end),ctx);
(async()=>{
 const a=ctx.loadAppConfig('A');ctx.state.currentAppId='B';const b=ctx.loadAppConfig('B');
 assert.equal(textarea.value,'','switching app must clear the previous app configuration');
 pending[1].reject(new Error('missing file'));await b;
 pending[0].resolve({runtime_config:{password:'A secret'}});await a;
 assert.equal(textarea.value,'','late response must not populate another app editor');
 console.log('Configuration editor isolation regression passed');
})();
