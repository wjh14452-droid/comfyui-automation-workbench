<script setup lang="ts">
import {ref,watch,onUnmounted} from 'vue';
import {useFlow} from '../context';
import {api} from '../api';
const {project,busy,pendingJobs,anyDirty,stylePending,adopt}=useFlow();
const editing=ref(false),value=ref(''),message=ref(''),saving=ref(false);
const styles=['真人摄影写实 / photorealistic live-action photography','半写实CG / semi-realistic CG','三维动画 / 3D animation','二维动漫 / 2D anime'];
function close(){editing.value=false;stylePending.value=false;}
function edit(){value.value=project.value?.visual_style||styles[0]!;editing.value=true;message.value='';}
watch(()=>project.value?.id,close);watch(stylePending,(value,previous)=>{if(previous && !value && editing.value)close();});onUnmounted(close);
async function save(){
 if(!project.value||saving.value||busy.value)return;
 const id=project.value.id,version=project.value.version;saving.value=true;message.value='';
 try{const data=await api('/projects/'+encodeURIComponent(id),{method:'PATCH',body:JSON.stringify({expected_version:version,visual_style:value.value})});if(project.value?.id!==id)return;adopt(data);close();message.value='画风已保存；原结果保留，不会自动重新生成。';}
 catch(e:any){message.value=e.message||'画风保存失败';}finally{saving.value=false;}
}
</script>
<template><section v-if="project" class="panel">
 <div class="panel-head"><strong>项目画风 · 版本 {{ project.style_snapshot?.revision||1 }}</strong><button v-if="!editing" :disabled="busy||!!pendingJobs||anyDirty" @click="edit">修改画风</button></div>
 <p v-if="!editing">{{ project.style_snapshot?.text||project.visual_style }}</p>
 <template v-else><label>画风<select v-model="value" @change="stylePending=true"><option v-if="!styles.includes(value)" :value="value">{{ value }}</option><option v-for="s in styles" :key="s" :value="s">{{ s }}</option></select></label>
 <label>自定义画风<input v-model="value" maxlength="500" @input="stylePending=true" placeholder="美术风格、渲染质感"></label>
 <div class="actions"><button :disabled="saving" @click="close">取消</button><button :disabled="saving||!value.trim()" @click="save">保存画风</button></div></template>
 <p v-if="message" role="status">{{ message }}</p>
</section></template>
