<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { useFlow } from '../context';
import AgentChatShelf from '../components/AgentChatShelf.vue';

const { agent, boot, project, busy, initializing, openProject, guarded, dialog }=useFlow();
const { endpoint }=agent;
const frame=ref<HTMLIFrameElement|null>(null), revision=ref(0), remembered=ref<Record<string,string>>({});
try { remembered.value=JSON.parse(localStorage.getItem('r52-agent-chats') || '{}') || {}; } catch {}
const query=new URL(location.href).searchParams;
const pinnedProject=query.get('project_id'), pinnedChat=query.get('chat_id');
if(pinnedProject && pinnedChat)remembered.value[pinnedProject]=pinnedChat;
const chatId=computed(()=>remembered.value[project.value?.id] || 'main');
const origin=computed(()=>endpoint.value ? new URL(endpoint.value.session_url).origin : '');
const frameUrl=computed(()=>{
  if(!endpoint.value || !project.value?.id)return '';
  const url=new URL(endpoint.value.session_url);
  url.searchParams.set('project_id',project.value.id);
  url.searchParams.set('panel','1');
  if(chatId.value!=='main')url.searchParams.set('chat_id',chatId.value);
  return url.href;
});
function openChat(pid:string,id:string) {
  const select=()=>{
    remembered.value[pid]=id;
    try { localStorage.setItem('r52-agent-chats',JSON.stringify(remembered.value)); } catch {}
  };
  if(pid===project.value?.id){select();return;}
  guarded(()=>{void openProject(pid).then(ok=>{if(ok)select();});});
}
function handleMessage(event:MessageEvent) {
  if(event.source!==frame.value?.contentWindow || event.origin!==origin.value)return;
  if(event.data?.type==='agent-chat-updated' && event.data.projectId===project.value?.id)revision.value++;
}
watch([()=>project.value?.id,chatId],([pid,id])=>{
  if(!pid)return;
  const url=new URL(location.href);
  url.searchParams.set('project_id',pid);
  if(id==='main')url.searchParams.delete('chat_id'); else url.searchParams.set('chat_id',id);
  history.replaceState(history.state,'',url);
});
onMounted(()=>window.addEventListener('message',handleMessage));
onUnmounted(()=>{
  window.removeEventListener('message',handleMessage);
  const url=new URL(location.href);
  url.searchParams.delete('project_id');url.searchParams.delete('chat_id');
  history.replaceState(history.state,'',url);
});
</script>

<template>
 <main class="agent-page" aria-label="项目 Agent">
  <AgentChatShelf :projects="boot.projects" :pid="project?.id || ''" :chat-id="chatId" :origin="origin"
    :busy="busy || initializing" :revision="revision" @open="openChat" />
  <section class="agent-chat" aria-label="Agent 聊天">
   <iframe v-if="frameUrl" ref="frame" :key="frameUrl" :src="frameUrl" title="当前项目 Agent 会话"></iframe>
   <div v-else class="agent-empty">
    <p v-if="initializing" role="status">正在读取项目…</p>
    <template v-else-if="!project">
     <p>选择一个项目开始聊天。</p>
     <button class="primary" @click="guarded(()=>{dialog='create'})">新建项目</button>
    </template>
    <p v-else role="status">项目 Agent 服务未就绪。</p>
    <a v-if="endpoint" :href="endpoint.settings_url" target="_blank" rel="noopener">Agent 接口设置</a>
   </div>
  </section>
 </main>
</template>

<style scoped>
.agent-page{display:flex;flex:1;min-width:0;height:100dvh;min-height:0;background:#f9fbfa}
.agent-chat{display:flex;min-width:0;min-height:0;flex:1}
.agent-chat iframe{width:100%;flex:1;min-height:0;border:0}
.agent-empty{align-self:center;margin:0 auto;padding:20px;text-align:center}
.agent-empty a{display:block;margin-top:16px}
@media(max-width:900px){.agent-page{flex-direction:column}}
</style>
