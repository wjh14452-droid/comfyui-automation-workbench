import { onMounted, onBeforeUnmount, ref } from 'vue';
import { api } from './api';

type AgentEndpoint = {session_url:string; settings_url:string; build_id:string};
type RepairTarget = {flow_id?:string; job_id?:string};

export function useProjectAgent() {
  const endpoint=ref<AgentEndpoint|null>(null);
  const requests=new Map<string,string>();
  async function refreshEndpoint() {
    try {
      const next=await api('/project-agent');
      if((next?.session_url||null)!==(endpoint.value?.session_url||null))endpoint.value=next;
    }
    catch { endpoint.value=null; }
  }
  async function repair(pid:string, version:number, target:RepairTarget) {
    await refreshEndpoint();
    if(!endpoint.value)throw Error('项目 Agent 服务尚未就绪，请稍后重试。');
    const scope=JSON.stringify([pid,version,target]);
    const id=requests.get(scope) || crypto.randomUUID().replaceAll('-','');
    requests.set(scope,id);
    const url=new URL('/api/session/'+encodeURIComponent(pid)+'/repair',endpoint.value.session_url);
    const response=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({expected_version:version,request_id:id,...target})});
    const result=await response.json();
    if(!response.ok)throw Error(result.detail || '工作台暂时无法处理这条报错。');
    try {
      const chats=JSON.parse(localStorage.getItem('r52-agent-chats') || '{}') || {};
      localStorage.setItem('r52-agent-chats',JSON.stringify({...chats,[pid]:result.chat_id}));
    } catch {}
    return result;
  }
  let due:ReturnType<typeof setTimeout>|undefined;
  let closed=false;
  async function refresh(){
    await refreshEndpoint();
    if(!closed)due=setTimeout(refresh,endpoint.value?30000:2500);
  }
  onMounted(()=>{void refresh();});
  onBeforeUnmount(()=>{closed=true;if(due!==undefined)clearTimeout(due);});
  return {endpoint, repair};
}
