<script setup lang="ts">
import {ref, watch} from 'vue';
import UiIcon from './UiIcon.vue';

type Chat={id:string;title:string};
const props=defineProps<{projects:{id:string;name:string}[]; pid:string; chatId:string; origin:string; busy:boolean; revision:number}>();
const emit=defineEmits<{open:[projectId:string,chatId:string]}>();
const expanded=ref<Record<string,boolean>>({});
const lists=ref<Record<string,Chat[]>>({});
const errors=ref<Record<string,string>>({});
const creating=ref<Record<string,boolean>>({});
const generations=new Map<string,number>();
function endpoint(pid:string){return props.origin+'/api/session/'+encodeURIComponent(pid)+'/chats';}
async function refresh(pid:string){
 if(!props.origin || !pid)return;
 const generation=(generations.get(pid) ?? 0)+1;
 generations.set(pid,generation);
 try{
  const response=await fetch(endpoint(pid));
  if(!response.ok)throw Error();
  const chats:Chat[]=await response.json();
  if(generations.get(pid)===generation){lists.value[pid]=chats; errors.value[pid]='';}
 }catch{if(generations.get(pid)===generation)errors.value[pid]='聊天列表读取失败';}
}
function toggle(pid:string){
 expanded.value[pid]=!expanded.value[pid];
 if(expanded.value[pid])void refresh(pid);
}
// Reuse the ID on a retry if the server created the chat before the connection dropped.
const pending=new Map<string,string>();
async function create(pid:string){
 if(creating.value[pid])return;
 creating.value[pid]=true;
 const id=pending.get(pid) ?? crypto.randomUUID().replaceAll('-','');
 pending.set(pid,id);
 try{
  const response=await fetch(endpoint(pid),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id})});
  if(!response.ok)throw Error();
  const chat=await response.json();
  pending.delete(pid);
  await refresh(pid);
  emit('open',pid,chat.id);
 }catch{errors.value[pid]='新建失败，请再试一次';}
 finally{creating.value[pid]=false;}
}
watch(()=>[props.pid,props.origin],()=>{
 if(props.pid){expanded.value[props.pid]=true;void refresh(props.pid);}
},{immediate:true});
watch(()=>props.revision,()=>{if(props.pid)void refresh(props.pid);});
</script>
<template>
 <nav class="chat-tree" aria-label="项目会话列表">
  <strong>项目会话</strong>
  <div v-for="p in projects" :key="p.id" class="group">
   <button class="project" :aria-expanded="!!expanded[p.id]" :title="p.name" @click="toggle(p.id)">
    <span class="chevron" aria-hidden="true">{{ expanded[p.id] ? '▾' : '▸' }}</span><UiIcon name="项目管理"/><span class="name">{{ p.name }}</span>
   </button>
   <div v-if="expanded[p.id]" class="children">
    <button class="create" :disabled="busy || !origin || creating[p.id]" @click="create(p.id)">＋ 新建聊天</button>
    <button v-for="c in lists[p.id]" :key="c.id" :title="c.title" :aria-current="pid===p.id && chatId===c.id ? 'page' : undefined"
      :disabled="busy" @click="emit('open',p.id,c.id)"><span class="name">{{ c.title }}</span></button>
    <small v-if="errors[p.id]" role="alert">{{ errors[p.id] }} <button @click="refresh(p.id)">刷新</button></small>
   </div>
  </div>
 </nav>
</template>
<style scoped>
.chat-tree{flex:none;width:clamp(170px,18vw,270px);overflow:auto;padding:12px 8px;background:#f1f6f3;color:#29494b;border-right:1px solid #dce5e1}
strong{display:block;padding:0 9px 8px;font-size:13px}
.group+.group{margin-top:4px}
button{display:flex;align-items:center;gap:6px;width:100%;min-width:0;padding:6px 8px;border:0;border-radius:6px;color:inherit;background:transparent;text-align:left;font-size:13px}
button:hover,button:focus-visible{background:#e3eeea}
button[aria-current]{background:#cfdfda;font-weight:600}
.ui-icon{width:15px;height:15px;flex:none}.name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.children{margin:2px 0 6px 16px;padding-left:8px;border-left:1px solid #c9d8d1}
.create{color:#44665d}.chevron{width:10px}
@media(max-width:900px){.chat-tree{width:auto;max-height:24dvh;padding:5px 12px;border-right:0;border-bottom:1px solid #dce5e1}}
</style>
