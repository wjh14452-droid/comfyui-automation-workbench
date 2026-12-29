<script setup lang="ts">
import {computed,onActivated,onDeactivated,onBeforeUnmount,ref,watch} from 'vue';
import {useFlow} from '../context';
import {getCharacterAudio,saveCharacterAudio,type MediaObject} from '../media-api';
type AudioChoice={id:string;filename:string;url:string;label?:string};
type AccentOption={id:string;label:string};
type AudioAction={action:'upload';file:File}|{action:'remove'}|{action:'select';audio_id:string}|{action:'set_accent';accent:string};
const {project,anyDirty,busy,adopt}=useFlow();
const rows=ref<MediaObject[]>([]),selected=ref(''),version=ref(0),working=ref(false),error=ref(''),notice=ref('');
const accentOptions=ref<AccentOption[]>([]),selectedAccent=ref('reference');
const current=computed(()=>rows.value.find(r=>r.speaker_ref===selected.value));
const audio=computed(()=>current.value?.audio);
const audioChoices=computed<AudioChoice[]>(()=>Array.isArray(current.value?.audio_choices)?current.value.audio_choices:[]);
const disabled=computed(()=>working.value||busy.value||anyDirty.value||!current.value);
let generation=0,controller:AbortController|undefined;
function stop(){generation++;controller?.abort();}
async function load(){
 const pid=project.value?.id;if(!pid)return;const g=++generation;controller?.abort();controller=new AbortController();
 try{const data=await getCharacterAudio(pid,controller.signal);if(g!==generation||project.value?.id!==pid)return;
 rows.value=Array.isArray(data.characters)?data.characters:[];
 accentOptions.value=Array.isArray(data.accent_options)?data.accent_options:[];
 version.value=data.version;if(!current.value)selected.value=rows.value[0]?.speaker_ref||'';
 }catch(e:any){if(g===generation&&e.name!=='AbortError')error.value=e.message;}
}
function encode(file:File):Promise<string>{return new Promise((resolve,reject)=>{const r=new FileReader();r.onerror=()=>reject(Error('无法读取音频文件'));r.onload=()=>resolve(String(r.result).split(',')[1]);r.readAsDataURL(file);});}
async function save(change:AudioAction){
 if(disabled.value||!project.value)return;const pid=project.value.id,speaker=selected.value,g=generation,expected_version=version.value;
 working.value=true;error.value='';notice.value='';
 try{
  const {action}=change;
  let body:MediaObject=change;
  if(action==='upload'){
   const {file}=change;
   if(!/\.(mp3|wav)$/i.test(file.name)||file.size>15*1024*1024)throw Error('请选择不超过15MB的 WAV 或 MP3。');
   body={action,filename:file.name,data_base64:await encode(file)};
  }
  if(g!==generation||project.value?.id!==pid)return;
  const result=await saveCharacterAudio(pid,speaker,{expected_version,request_id:crypto.randomUUID(),...body});
  if(g!==generation||project.value?.id!==pid)return;
  if(!anyDirty.value){
   if(result.project&&result.project.version>=project.value.version)adopt(result.project as any,false);
   else if(result.version!==undefined&&result.version>project.value.version)adopt({...project.value,version:result.version},false);
  }
  notice.value=action==='set_accent'?'角色口音已保存。':action==='remove'?'已取消该角色的音频绑定。':'角色音频已绑定。';await load();
 }catch(e:any){if(project.value?.id===pid)error.value=e.message;}
 finally{working.value=false;}
}
function upload(event:Event){const input=event.target as HTMLInputElement;const file=input.files?.[0];input.value='';if(file)void save({action:'upload',file});}
watch(selected,()=>{error.value='';notice.value='';});
watch(current,row=>{selectedAccent.value=row?.accent||'reference';});
watch(()=>project.value?.id,()=>{stop();rows.value=[];accentOptions.value=[];selected.value='';error.value='';notice.value='';void load();},{immediate:true});
onActivated(()=>void load());onDeactivated(stop);onBeforeUnmount(stop);
</script>
<template>
 <section class="panel character-audio">
  <div class="panel-head"><h3>角色声音</h3><button class="ghost" :disabled="working" @click="load">刷新</button></div>
  <p v-if="error" class="inline-error" role="alert">{{ error }}</p><p v-if="notice" role="status">{{ notice }}</p>
  <div v-if="rows.length" class="audio-controls">
   <label>角色<select v-model="selected" :disabled="working"><option v-for="row in rows" :key="row.speaker_ref" :value="row.speaker_ref">{{ row.name }} · {{ row.speaker_ref }}</option></select></label>
   <span class="chip">{{ audio?'已绑定参考音频':audioChoices.length?'待指定参考音频':'模型生成声音' }}</span>
   <label class="audio-upload">{{ audio?'更换参考音频':'上传参考音频' }}<input type="file" accept=".mp3,.wav,audio/mpeg,audio/wav" :disabled="disabled" @change="upload"></label>
   <button v-if="audio" class="ghost" :disabled="disabled" @click="save({action:'remove'})">取消绑定</button>
  </div>
  <div v-if="current&&accentOptions.length" class="audio-controls">
   <label>角色口音<select v-model="selectedAccent" :disabled="disabled"><option v-for="option in accentOptions" :key="option.id" :value="option.id">{{ option.label }}</option></select></label>
   <button class="ghost" :disabled="disabled || selectedAccent===current.accent" @click="save({action:'set_accent',accent:selectedAccent})">保存口音</button>
  </div>
  <div v-if="audio" class="audio-controls"><span>{{ audio.filename }}</span><audio :key="audio.id" :src="audio.url" controls preload="none" /></div>
  <ul v-if="audioChoices.length" class="audio-choices" aria-label="可选历史录音">
   <li v-for="choice in audioChoices" :key="choice.id" class="audio-controls">
    <span>{{ choice.filename }}<small v-if="choice.label" class="subtle"> · {{ choice.label }}</small></span>
    <audio :src="choice.url" controls preload="none" :aria-label="choice.filename" />
    <button class="ghost" :disabled="disabled || choice.id===audio?.id"
            @click="save({action:'select',audio_id:choice.id})">{{ choice.id===audio?.id?'使用中':'设为角色录音' }}</button>
   </li>
  </ul>
  <p v-if="rows.length" class="subtle">WAV / MP3 · 2～15 秒 · ≤15 MB</p>
  <p v-else class="subtle">暂无可独立绑定参考音频的人物。</p>
 </section>
</template>
<style scoped>
.audio-controls{display:flex;align-items:center;gap:16px;flex-wrap:wrap;margin:12px 0}.audio-controls label{display:grid;gap:6px}.audio-controls select{min-width:180px}.audio-upload input{max-width:260px}audio{height:38px;max-width:100%}
.audio-choices{padding:0;margin:12px 0;list-style:none}.audio-choices li{gap:8px 12px;margin:8px 0}
</style>
