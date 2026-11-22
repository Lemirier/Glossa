const fs=require('fs');
const vm=require('vm');
const path=require('path');
const assert=require('assert/strict');
const elements=new Map();
const element=id=>{if(!elements.has(id))elements.set(id,{value:'',textContent:'',maxLength:1600,disabled:false,hidden:false,addEventListener(){},classList:{toggle(){}},setAttribute(){}});return elements.get(id);};
let finish;
const sandbox={document:{getElementById:element,querySelectorAll:()=>[]},window:{addEventListener(){}},setInterval(){},setTimeout(){},clearTimeout(){},fetch:path=>path.includes('bootstrap')?new Promise(()=>{}):new Promise(resolve=>{finish=saved=>resolve({ok:true,json:async()=>saved});})};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(__dirname,'../console/app.js'),'utf8'),sandbox);
async function test(){
  vm.runInContext("state.loadedMemoryType='long';state.memoryOriginal='旧内容';$('memory-editor').value='第一次提交';",sandbox);
  const pending=vm.runInContext('saveMemory()',sandbox);
  element('memory-editor').value='请求发出后新增的内容';
  vm.runInContext('memoryCount()',sandbox);
  assert.equal(element('save-memory').disabled,true);
  finish({summary:'第一次提交'});
  await pending;
  assert.equal(vm.runInContext('state.memoryOriginal',sandbox),'第一次提交');
  assert.equal(vm.runInContext('state.memoryDirty',sandbox),true);
  assert.equal(element('memory-editor').value,'请求发出后新增的内容');
  assert.equal(element('memory-state').textContent,'尚未保存');
  assert.equal(element('save-memory').disabled,false);
  vm.runInContext("$('memory-editor').value=' 再次提交 ';",sandbox);
  const normalized=vm.runInContext('saveMemory()',sandbox);
  finish({summary:'再次提交'});
  await normalized;
  assert.equal(element('memory-editor').value,'再次提交');
  assert.equal(vm.runInContext('state.memoryDirty',sandbox),false);
  assert.equal(element('memory-state').textContent,'已保存');
  console.log('PASS: delayed save preserves newer edits and server-normalized content.');
}
test().catch(error=>{console.error(error);process.exitCode=1;});

