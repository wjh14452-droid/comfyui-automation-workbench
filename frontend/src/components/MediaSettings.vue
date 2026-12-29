<script setup lang="ts">
import {ref,onMounted} from 'vue';
import {mediaExecutionLabel} from '../execution-status';
import {getMediaSettings} from '../media-api';
type Form={kind:string;base_url:string;model:string;api_key:string;api_key_configured?:boolean;image_size?:string;quality?:string;resolution?:string;workflowText:string;bindingsText:string};
const data=ref<any>(null),busy=ref(false),dirty=ref(false),error=ref(''),notice=ref('');
const image=ref<Form>({kind:'openai-images',base_url:'',model:'',api_key:'',workflowText:'{}',bindingsText:'{}'});
const video=ref<Form>({kind:'minimax-h3',base_url:'',model:'',api_key:'',workflowText:'{}',bindingsText:'{}'});
function loadForm(v:any,kind:string):Form{return {...v,kind:v?.kind||kind,base_url:v?.base_url||'',model:v?.model||'',api_key:'',workflowText:JSON.stringify(v?.workflow||{},null,2),bindingsText:JSON.stringify(v?.bindings||{},null,2)};}
async function load(){busy.value=true;error.value='';try{const r=await getMediaSettings();data.value=r;image.value=loadForm(r.image,'openai-images');video.value=loadForm(r.video,'minimax-h3');dirty.value=false;}catch(e:any){error.value=e?.message||'媒体设置读取失败。';}finally{busy.value=false;}}
function body(f:Form){const value:any={kind:f.kind,base_url:f.base_url,model:f.model,api_key:f.api_key};for(const k of ['image_size','quality','resolution'] as const){if(f[k])value[k]=f[k];}if(f.kind==='comfyui'){value.workflow=JSON.parse(f.workflowText);value.bindings=JSON.parse(f.bindingsText);}return value;}
async function save(){if(!data.value||busy.value)return;busy.value=true;error.value='';notice.value='';try{const payload:any={expected_revision:data.value.revision};if(image.value.base_url)payload.image=body(image.value);if(video.value.base_url)payload.video=body(video.value);const response=await fetch('/api/workbench/media/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});const r=await response.json();if(!response.ok)throw new Error(r?.error?.message||'媒体设置保存失败。');data.value=r;image.value=loadForm(r.image,'openai-images');video.value=loadForm(r.video,'minimax-h3');dirty.value=false;notice.value='媒体设置已保存；没有提交生成任务。';}catch(e:any){error.value=e?.message||'请检查工作流JSON；表单内容保留。';}finally{busy.value=false;}}
async function useDedicatedAddress(){try{const response=await fetch('/api/workbench/media/local-runtime');if(!response.ok)throw Error('本地服务状态读取失败。');const runtime=await response.json();if(!runtime.config?.enabled||!runtime.config?.port)throw Error('请先启用并保存专属 ComfyUI。');const url=`http://127.0.0.1:${runtime.config.port}`;let changed=false;for(const f of [image.value,video.value])if(f.kind==='comfyui'){f.base_url=url;changed=true;}if(!changed)throw Error('请先选择本地 ComfyUI 接口协议。');dirty.value=true;error.value='';notice.value='已填入专属地址，请保存媒体设置。';}catch(e:any){error.value=e?.message||'本地服务状态读取失败。';}}
onMounted(load);
</script>
<template><section class="panel"><div class="panel-head"><div><h3>图片与视频接口</h3></div><span v-if="data" class="chip" :class="(data.effective_mode||data.mode)==='real'?'good':'warn'" role="status">{{ mediaExecutionLabel(data) }}</span></div>
<p v-if="error" class="inline-error">{{ error }}</p><p v-if="notice" class="message success">{{ notice }}</p>

<div class="grid two"><div v-for="[key,f] in [['image',image],['video',video]] as const" :key="key" class="editor-box">
<h4>{{ key==='image'?'资产图片服务':'视频服务' }}</h4><label>接口协议<select v-model="f.kind" @change="dirty=true"><template v-if="key==='image'"><option value="openai-images">OpenAI兼容图片接口</option><option value="comfyui">本地ComfyUI工作流</option></template><template v-else><option value="minimax-h3">MiniMax H3 视频V2</option><option value="comfyui">本地ComfyUI工作流</option></template></select></label>
<label>服务地址<input v-model="f.base_url" @input="dirty=true"></label><label>模型名称<input v-model="f.model" @input="dirty=true"></label>
<label>接口密钥<input v-model="f.api_key" type="password" autocomplete="new-password" :placeholder="f.api_key_configured?'已配置，留空保留':'仅填新媒体接口密钥'" @input="dirty=true"></label>
<template v-if="key==='image'"><label>接口原始图片尺寸<input v-model="f.image_size" placeholder="按模型支持值填写，可留空" @input="dirty=true"></label><label>接口质量参数<input v-model="f.quality" placeholder="按模型支持值填写，可留空" @input="dirty=true"></label></template>
<label v-else>视频分辨率<input v-model="f.resolution" placeholder="H3:768P/2K；其他型号按支持值填写" @input="dirty=true"></label>
<details v-if="f.kind==='comfyui'"><summary>ComfyUI工作流与节点绑定</summary><label>工作流JSON<textarea v-model="f.workflowText" rows="8" @input="dirty=true"></textarea></label><label>节点绑定JSON<textarea v-model="f.bindingsText" rows="5" @input="dirty=true"></textarea></label></details>
</div></div>
<div class="actions"><span :class="dirty?'dirty':'subtle'">{{ dirty?'未保存':'已保存' }}</span><button v-if="image.kind==='comfyui'||video.kind==='comfyui'" :disabled="busy" @click="useDedicatedAddress">使用专属服务地址</button><button :disabled="busy" @click="load">{{ dirty?'放弃本次媒体编辑并刷新':'刷新媒体设置' }}</button><button :disabled="busy||!dirty||!data" @click="save">保存媒体设置</button></div></section></template>
