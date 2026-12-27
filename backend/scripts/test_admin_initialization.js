// Execute shipped bootstrap code: catches temporal-dead-zone runtime failures.
const fs=require('fs'),vm=require('vm'),path=require('path');
let element;
element=new Proxy({value:'',dataset:{},elements:{},classList:{add(){},remove(){},toggle(){}},
  querySelector:()=>element,querySelectorAll:()=>[],closest:()=>element,addEventListener(){},setAttribute(){},insertBefore(){},prepend(){},after(){},appendChild(){},insertAdjacentHTML(){}},
  {get(target,key){return key in target?target[key]:undefined}});
const sandbox={document:{body:element,querySelector:()=>element,querySelectorAll:()=>[],createElement:()=>({...element}),addEventListener(){}},
  window:{location:{pathname:'/ops/'},addEventListener(){}},fetch:()=>new Promise(()=>{}),
  setTimeout:()=>0,clearTimeout(){},URLSearchParams,console};
const root=path.resolve(__dirname,'../admin_portal/static');
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(root,'app.js'),'utf8'),sandbox);
vm.runInContext(fs.readFileSync(path.join(root,'school-library.js'),'utf8'),sandbox);
vm.runInContext(fs.readFileSync(path.join(root,'evidence-calibration.js'),'utf8'),sandbox);
vm.runInContext(fs.readFileSync(path.join(root,'ops-workspace.js'),'utf8'),sandbox);
console.log(JSON.stringify({suite:'admin-initialization',scripts:4,passed:4}));
