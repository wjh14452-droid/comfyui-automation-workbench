<script setup lang="ts">
import {computed, ref, watch} from 'vue';
import {getAssetUsage, type AssetUsage} from '../media-api';

const props=defineProps<{pid:string; aid:string; version:number}>();
const open=ref(false), result=ref<AssetUsage|null>(null), error=ref('');
watch(()=>[open.value, props.pid, props.aid, props.version] as const, async ([expanded,pid,aid],_,onCleanup)=>{
  result.value=null;
  error.value='';
  if(!expanded)return;
  const controller=new AbortController();
  onCleanup(()=>controller.abort());
  try{
    const next=await getAssetUsage(pid,aid,controller.signal);
    if(!controller.signal.aborted)result.value=next;
  }catch(e){
    if(!controller.signal.aborted)error.value=e instanceof Error?e.message:'读取场次失败。';
  }
});
const episodes=computed(()=>{
  const groups=new Map<string,string[]>();
  for(const {episode_id,scene_id} of result.value?.locked_scenes||[]){
    if(!groups.has(episode_id))groups.set(episode_id,[]);
    groups.get(episode_id)!.push(scene_id);
  }
  return Array.from(groups.entries()).sort(([a],[b])=>a.localeCompare(b,undefined,{numeric:true}));
});
</script>
<template>
 <details @toggle="open=($event.currentTarget as HTMLDetailsElement).open">
  <summary>查看锁定引用的集数与场次</summary>
  <p v-if="error" class="inline-error">{{ error }}</p>
  <p v-else-if="!result" class="subtle">正在读取场次…</p>
  <p v-else-if="!result.locked_relationships_current" class="subtle">当前版本的场次关系尚未锁定。</p>
  <p v-else-if="!episodes.length" class="subtle">已锁定的场次尚未引用这项资产。</p>
  <ul v-else><li v-for="[episode,scenes] in episodes" :key="episode"><strong>{{ episode }}</strong> · {{ scenes.join('、') }}</li></ul>
 </details>
</template>
