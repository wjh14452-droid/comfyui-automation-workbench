<script setup lang="ts">
import {onMounted,onBeforeUnmount,ref} from 'vue';
const form=ref({enabled:false,python:'',comfy_dir:'',model_config:'',port:59188,unload_after_video:true});
const state=ref('checking'),busy=ref(false),error=ref(''),notice=ref('');
async function load(){error.value='';try{const r=await fetch('/api/workbench/media/local-runtime');if(!r.ok)throw Error();const v=await r.json();state.value=v.state;if(v.config&&Object.keys(v.config).length)form.value={...form.value,...v.config};}catch{state.value='unknown';error.value='本地服务状态读取失败。';}}
async function save(){busy.value=true;error.value='';notice.value='';try{const r=await fetch('/api/workbench/media/local-runtime',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(form.value)});const v=await r.json();if(!r.ok)throw Error(v?.error?.message||'保存失败');state.value=v.state;notice.value='本地服务设置已保存。';window.dispatchEvent(new Event('text-interfaces-changed'));}catch(e:any){error.value=e?.message||'本地服务设置保存失败。';}finally{busy.value=false;}}
function updateStatus(event:Event){state.value=(event as CustomEvent).detail;}
onMounted(()=>{window.addEventListener('r52-gpu-status',updateStatus);void load();});
onBeforeUnmount(()=>window.removeEventListener('r52-gpu-status',updateStatus));
</script>
<template><section class="panel"><div class="panel-head"><h3>本地生成服务</h3><span class="chip" :class="state==='online'?'good':'warn'">{{state==='online'?'GPU 在线':state==='starting'?'GPU 启动中':state==='waiting'?'等待其他本地生成任务结束':state==='disabled'?'GPU 未启用':state==='checking'?'正在检测 GPU':state==='unknown'?'GPU 状态未知':'GPU 未连接'}}</span></div>
<p v-if="error" class="inline-error">{{error}}</p><p v-if="notice" class="message success">{{notice}}</p>
<label><input v-model="form.enabled" type="checkbox"> 启动工作台时自动连接专属 ComfyUI</label>
<div class="grid two"><label>ComfyUI 目录<input v-model="form.comfy_dir"></label><label>Python 程序<input v-model="form.python"></label><label>模型路径配置<input v-model="form.model_config"></label><label>专属端口<input v-model.number="form.port" type="number" min="1024" max="65535"></label></div>
<label><input v-model="form.unload_after_video" type="checkbox"> 图片和视频生成空闲 60 秒后自动卸载模型，释放显存</label>
<p class="subtle">服务地址：http://127.0.0.1:{{form.port}}</p>
<div class="actions"><button :disabled="busy" @click="load">刷新状态</button><button :disabled="busy" @click="save">保存本地服务设置</button></div></section></template>
