import { computed, ref } from 'vue';
import {bridge} from './editing';
export function createFlowRouter(){
 const page=ref('总览');
const entry=new URL(location.href);
if(entry.searchParams.get('agent')==='1'){
 entry.searchParams.delete('agent');entry.hash='agent';history.replaceState(history.state,'',entry);
}
const routeMap:Record<string,string>={'#dashboard':'总览','#projects':'项目管理','#agent':'项目 Agent','#production':'剧本流程','#library':'资产库','#videos':'制作视频','#canvas':'自由画布','#admin':'任务后台','#settings':'设置','#/updates':'在线更新'};
routeMap['#auto-edit']='自动剪辑';
const navGroups=computed(()=>[{title:'项目',items:['总览','项目管理','项目 Agent']},{title:'生产流程',items:['剧本流程','资产库','制作视频',...(bridge.value?.show?['自动剪辑']:[])]},{title:'后台',items:['任务后台','设置','在线更新']}]);
function readRoute(){page.value=routeMap[location.hash] || '总览';window.scrollTo({top:0});}
function navigate(name:string){const hash=Object.keys(routeMap).find(k=>routeMap[k]===name)||'#dashboard';if(location.hash===hash){page.value=name;window.scrollTo({top:0});}else location.hash=hash;}

return {page,navGroups,readRoute,navigate};
}
