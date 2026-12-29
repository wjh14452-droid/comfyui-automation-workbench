<script setup lang="ts">
import {ref, onMounted} from 'vue';
import {loadBranding,saveBranding,defaultLogo,type Branding} from '../branding';
const name=ref(''),logo=ref<string|null>(null),revision=ref<number|null>(null),busy=ref(false),error=ref(''),notice=ref(''),confirmReset=ref(false);
let fileSequence=0;
function adopt(data:Branding){name.value=data.name;logo.value=data.logo;revision.value=data.revision;}
async function load(){if(busy.value)return;busy.value=true;error.value='';try{adopt(await loadBranding());}catch(e:any){error.value=e.message;}finally{busy.value=false;}}
async function select(event:Event){
 const input=event.target as HTMLInputElement,file=input.files?.[0];input.value='';if(!file||busy.value)return;
 error.value='';notice.value='';if(file.size>2*1024*1024 || !['image/png','image/jpeg','image/webp'].includes(file.type)){error.value='请选择最大 2 MB 的 PNG、JPG 或 WebP 图片。';return;}
 const seq=++fileSequence;busy.value=true;
 try{const data=await new Promise<string>((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(String(reader.result));reader.onerror=()=>reject(Error('图片读取失败，请重新选择'));reader.readAsDataURL(file);});if(seq===fileSequence)logo.value=data;}
 catch(e:any){error.value=e.message;}finally{if(seq===fileSequence)busy.value=false;}
}
async function save(reset=false){if(busy.value||revision.value===null)return;busy.value=true;error.value='';notice.value='';try{adopt(await saveBranding({name:name.value,logo:logo.value,expected_revision:revision.value,reset}));confirmReset.value=false;notice.value=reset?'已恢复默认图片和名称。':'已保存，重启后仍保留。';}catch(e:any){error.value=e.message;}finally{busy.value=false;}}
onMounted(load);
</script>
<template><section class="panel" id="workbench-branding"><h3>工作台图片与名称</h3><div class="branding-editor"><img :src="logo || defaultLogo" alt="工作台图片预览"><div><label>工作台名称<input v-model="name" maxlength="30" :disabled="busy || revision===null" placeholder="输入工作台名称"></label><label>图片（PNG / JPG / WebP，≤2 MB）<input type="file" accept="image/png,image/jpeg,image/webp" :disabled="busy || revision===null" @change="select"></label></div></div><div class="actions left"><button class="primary" :disabled="busy || revision===null || !name.trim()" @click="save()">{{ busy?'处理中…':'保存图片与名称' }}</button><button class="ghost" :disabled="busy || revision===null" @click="confirmReset=true">恢复默认</button><button v-if="error" class="ghost" :disabled="busy" @click="load">重新读取已保存设置</button></div><div v-if="confirmReset" class="actions left"><span>恢复默认图片和“comfyui自动化工作台”名称？</span><button :disabled="busy" @click="save(true)">确认恢复</button><button class="ghost" :disabled="busy" @click="confirmReset=false">取消</button></div><p v-if="error" class="inline-error" role="alert">{{ error }}</p><p v-if="notice" role="status">{{ notice }}</p></section></template>
<style scoped>.branding-editor{display:flex;align-items:center;gap:20px;flex-wrap:wrap}.branding-editor img{width:88px;height:88px;object-fit:contain;border-radius:16px}.branding-editor>div{flex:1;min-width:200px;max-width:520px}</style>
