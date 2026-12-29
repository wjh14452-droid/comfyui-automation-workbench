<script setup lang="ts">
import {computed, ref, watch, onUnmounted, onActivated, onDeactivated} from 'vue';
import {useFlow} from '../context';
import {getQueue, setQueue, type Queue} from '../workbench-api';
const {project, navigate}=useFlow();
const queue=ref<Queue|null>(null), busy=ref(false), error=ref(''), notice=ref('');
let active=true, generation=0, timer:ReturnType<typeof setTimeout>|undefined, controller:AbortController|undefined;
const ready=computed(()=>queue.value?.available===true && typeof queue.value?.scope_paused==='boolean' && Number.isInteger(queue.value?.revision));
const status=computed(()=>!queue.value ? '读取状态中…' : error.value ? '状态待刷新' : queue.value.global_paused ? '全局已暂停' : queue.value.scope_paused ? '项目已暂停' : queue.value.worker_available===false ? '后台离线' : '可运行');
function stop(){generation++;if(timer)clearTimeout(timer);controller?.abort();timer=undefined;}
function valid(pid:string,g:number){return active && generation===g && project.value?.id===pid;}
async function refresh(){
 const pid=project.value?.id,g=generation;if(!active||!pid||busy.value)return;
 if(timer)clearTimeout(timer);controller?.abort();const abort=new AbortController();controller=abort;
 try{const data=await getQueue(pid,abort.signal);
  if(!valid(pid,g))return;
  if(data.queue.project_id!==pid || !data.queue.available)throw Error('项目队列状态暂不可用');
  queue.value=data.queue;error.value='';
 }catch(e:any){if(valid(pid,g)&&e?.name!=='AbortError')error.value=e.message||'读取项目队列失败';}
 finally{if(valid(pid,g)&&!busy.value)timer=setTimeout(refresh,5000);}
}
async function change(paused:boolean){
 const pid=project.value?.id,q=queue.value,g=generation;
 if(!pid||!q||!ready.value||busy.value||!!error.value||q.scope_paused===paused)return;
 busy.value=true;notice.value='';if(timer)clearTimeout(timer);controller?.abort();
 try{const result=await setQueue(paused,pid,q.revision);if(!valid(pid,g))return;
  if(result.queue.project_id!==pid || result.queue.scope_paused!==paused)throw Error('项目队列状态尚未确认，请刷新');
  queue.value=result.queue;
  notice.value=paused?'项目已暂停，当前任务完成后停止。':result.queue.global_paused?'项目暂停已解除，全局仍暂停。':'项目队列已继续。';
 }catch(e:any){if(valid(pid,g))error.value=e.message||'操作未完成，请刷新状态';}
 finally{if(valid(pid,g)){busy.value=false;timer=setTimeout(refresh,1000);}}
}
watch(()=>project.value?.id,()=>{stop();queue.value=null;busy.value=false;error.value='';notice.value='';void refresh();},{immediate:true});
onUnmounted(stop);
onActivated(()=>{active=true;void refresh();});
onDeactivated(()=>{active=false;stop();busy.value=false;});
</script>
<template>
 <section class="panel project-queue-controls" aria-label="当前项目暂停与继续">
  <div class="panel-head">
   <h3>项目队列 <span class="chip" role="status">{{ status }}</span></h3>
   <div class="actions left">
    <button v-if="error" class="ghost" :disabled="busy" @click="refresh">重试</button>
    <button v-else-if="ready" :class="queue?.scope_paused?'primary':'ghost'" :disabled="busy" @click="change(!queue?.scope_paused)">{{ busy?'处理中…':queue?.scope_paused?'继续项目':'暂停项目' }}</button>
    <button v-if="queue?.global_paused" class="link" @click="navigate('任务后台')">查看全局暂停</button>
   </div>
  </div>
  <p v-if="notice" role="status">{{ notice }}</p><p v-if="error" class="inline-error" role="alert">{{ error }}</p>
 </section>
</template>
<style scoped>.project-queue-controls{padding:10px 16px}.project-queue-controls .panel-head{flex-wrap:wrap;align-items:center;flex-direction:row;gap:10px;margin:0}.project-queue-controls h3{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.project-queue-controls p{margin-bottom:0}.project-queue-controls .actions{flex-wrap:wrap;margin:0}</style>
