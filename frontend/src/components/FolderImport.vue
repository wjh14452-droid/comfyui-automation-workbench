<script setup lang="ts">
import {computed,onBeforeUnmount,ref,watch} from 'vue';
import {matchFolderAsset} from '../folder-match';
import {assetCaption} from '../library-policy';
import {importImageBatch,type MediaAsset,type MediaMode,type MediaCandidate} from '../media-api';

const props=defineProps<{projectId:string;version:number;mode:MediaMode;assets:MediaAsset[];disabled:boolean}>();
const emit=defineEmits<{
 (e:'finished',pid:string):void;
 (e:'started',pid:string):void;
 (e:'received',pid:string,version:number,items:MediaCandidate[]):void;
}>();
type Entry={id:string;file:File;path:string;assetId:string;reason:string;done:boolean};
const entries=ref<Entry[]>([]),running=ref(false),message=ref(''),error=ref('');
const unmatched=computed(()=>entries.value.filter(e=>!e.assetId&&!e.done));
const ready=computed(()=>entries.value.filter(e=>!!e.assetId&&!e.done&&!e.reason));
let generation=0;let pending:{request_id:string;expected_version:number;expected_provider_mode:MediaMode;images:{asset_id:string;filename:string;client_id:string;data_base64:string}[];items:Entry[]}|null=null;
watch(()=>props.projectId,()=>{generation++;running.value=false;entries.value=[];message.value='';error.value='';pending=null;});
onBeforeUnmount(()=>{generation++;pending=null;});
function chosen(event:Event){
 const input=event.target as HTMLInputElement;const files=Array.from(input.files||[]);input.value='';pending=null;error.value='';
 entries.value=files.filter(f=>/\.(png|jpe?g|webp)$/i.test(f.name)).map(file=>{
  const path=file.webkitRelativePath||file.name;
  return {id:crypto.randomUUID(),file,path,assetId:matchFolderAsset(path,props.assets)||'',reason:file.size>15*1024*1024?'超过 15 MB':'',done:false};
 });
 message.value=`已读取 ${entries.value.length} 张图片；其他文件已忽略。`;
}
function read(file:File){return new Promise<string>((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(String(reader.result).split(',')[1]||'');reader.onerror=()=>reject(Error('图片读取失败：'+file.name));reader.readAsDataURL(file);});}
async function start(){
 if(running.value||props.disabled||!ready.value.length)return;
 const pid=props.projectId,mode=props.mode,g=generation;let version=props.version,completed=0;running.value=true;error.value='';
 emit('started',pid);
 try{
  while(g===generation&&ready.value.length){
   if(!pending){
    const items:Entry[]=[];let bytes=0;
    for(const item of ready.value){if(items.length>=4||bytes+item.file.size>16*1024*1024)break;items.push(item);bytes+=item.file.size;}
    const images=[];
    for(const item of items){
     const data_base64=await read(item.file);
     if(g!==generation)return;
     images.push({asset_id:item.assetId,filename:item.file.name,client_id:item.id,data_base64});
    }
    pending={request_id:crypto.randomUUID(),expected_version:version,expected_provider_mode:mode,images,items};
   }
   const current=pending;const result=await importImageBatch(pid,{expected_version:current.expected_version,expected_provider_mode:current.expected_provider_mode,request_id:current.request_id,images:current.images});
   if(g!==generation)return;
   version=result.version;
   emit('received',pid,version,result.candidates||[]);
   const failed=new Map(result.failed.map(x=>[x.client_id,x.reason]));
   const saved=new Set(result.imported.map(x=>x.client_id));
   for(const item of current.items){if(saved.has(item.id)){item.done=true;completed++;}else item.reason=failed.get(item.id)||'未收到保存结果';}
   pending=null;message.value=`已导入 ${completed} 张，均待审核。`;
  }
 }catch(e:any){
  if(g!==generation)return;
  if(e.code==='VERSION_CONFLICT'){
   pending=null;
   error.value='项目已更新，请核对后继续导入剩余图片。';
  }else error.value=(e.message||'导入中断')+(pending?'，再次尝试会沿用当前批次编号。':'');
 }
 finally{if(g===generation){running.value=false;emit('finished',pid);}}
}
</script>
<template>
 <details class="folder-import"><summary>文件夹导入图片</summary>
  <div class="actions left"><label class="folder-picker">选择图片文件夹<input type="file" webkitdirectory multiple :disabled="disabled||running" @change="chosen"></label><button class="primary" :disabled="disabled||running||!ready.length" @click="start">{{ running?'正在导入…':`导入已匹配图片（${ready.length}）` }}</button></div>
  <p v-if="message" role="status">{{ message }}</p><p v-if="error" class="inline-error" role="alert">{{ error }}</p>
  <p v-if="unmatched.length">{{ unmatched.length }} 张图片的编号无法唯一匹配，请选择对应资产；不处理的图片不会导入。</p>
  <div v-for="entry in unmatched" :key="entry.path" class="folder-row"><span>{{ entry.path }}</span><select v-model="entry.assetId" :disabled="running"><option value="">选择资产</option><option v-for="asset in assets" :key="asset.asset_id" :value="asset.asset_id">{{ assetCaption(asset) }}（{{ asset.asset_id }}）</option></select></div>
  <p v-for="entry in entries.filter(e=>e.reason)" :key="entry.path" class="inline-error">{{ entry.path }}：{{ entry.reason }}</p>
 </details>
</template>
<style scoped>.folder-import{margin:12px 0}.folder-picker{display:inline-flex;align-items:center;gap:8px}.folder-picker input{max-width:280px}.folder-row{display:flex;gap:10px;align-items:center;margin:6px 0}.folder-row span{overflow-wrap:anywhere;flex:1}.folder-row select{max-width:360px}</style>
