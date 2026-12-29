<script setup lang="ts">
import {ref,computed} from 'vue';
import { useFlow } from '../context';
import type { Obj } from '../session';
import { api } from '../api';
import { projectTypeLabel } from '../projectType';
const {boot,project,page,episode,source,draft,assetsText,relations,relationJson,dirty,anyDirty,busy,notice,error,conflict,dialog,newName,newText,inputMode,newFile,pending,jobDetails,currentJob,editAsset,assetError,relationError,assetPending,relationPending,assetSearch,assetFilter,selectedAssetId,batchAssets,assetForm,definitionForm,formDirty,formError,definitionWasString,promptDirty,promptText,showAdvanced,showSource,showDraft,navGroups,readRoute,navigate,jobFilter,filteredJobs,episodes,activeRelation,activeStoryboard,jobList,pendingJobs,profile,stepReady,missing,episodeLabel,label,report,clearMessages,loadEditors,syncRelationJson,adopt,refreshBootstrap,openProject,guarded,proceedDiscard,chooseProject,enterProject,chooseEpisode,mark,save,doAction,launch,reassemblePlan,resumePolling,poll,result,refreshCurrent,createProject,fileSelected,ensureEpisode,addScene,addPerson,arrayText,setArray,setMulti,applyRelationJson,assets,assetName,assetType,editAssetItem,assetEditor,assetOptions,applyAsset,filteredAssets,usageEditable,selectedAsset,bindings,selectAsset,fieldText,definitionField,usageField,usageString,usageEpisodes,applyForm,toRelations,selectedPrompt,savePrompt,launchPrompts,toggleBatch,applyLibraryJson,isUnintegratedMedia,integration}=useFlow();
const projectSearch=ref('');
const visibleProjects=computed(()=>boot.value.projects.filter((p:Obj)=>[p.name,p.id].join(' ').toLowerCase().includes(projectSearch.value.toLowerCase())));
const projectError=ref(''),projectNotice=ref(''),changing=ref(false);
const deleteTarget=ref<Obj|null>(null),deleteConfirmation=ref('');
async function changeProject(p:Obj,action:'delete'|'restore'){
 if(changing.value||busy.value||anyDirty.value)return;
 if(action==='delete'&&(deleteTarget.value?.id!==p.id||deleteConfirmation.value!=='我同意'))return;
 changing.value=true;projectError.value='';projectNotice.value='';
 try{
  const result=await api('/projects/'+encodeURIComponent(p.id)+'/'+action,{method:'POST',body:JSON.stringify({expected_version:p.version,...(action==='delete'?{confirmation:deleteConfirmation.value}:{})})});
  deleteTarget.value=null;deleteConfirmation.value='';
  if(action==='delete'){
   boot.value={...boot.value,projects:boot.value.projects.filter((item:Obj)=>item.id!==p.id)};
   if(project.value?.id===p.id){project.value=null;episode.value='';}
   const cancelled=result.cancelled_queued_jobs?`已取消 ${result.cancelled_queued_jobs} 个排队任务。`:'';
   projectNotice.value='项目已移除。'+cancelled+(result.cleanup_pending?'文件和历史记录正在后台清理。':'');
  }else projectNotice.value='项目已恢复。';
  void refreshBootstrap().then(()=>{
   if(!project.value&&!busy.value&&boot.value.active_project_id)return openProject(boot.value.active_project_id);
  }).catch(e=>{projectError.value=e.message||'刷新项目列表失败。';});
 }catch(e:any){projectError.value=e.message||'操作未完成。';}
 finally{changing.value=false;}
}
function prepareDelete(p:Obj){deleteTarget.value=p;deleteConfirmation.value='';projectError.value='';}
</script>
<template><section class="panel project-list-panel"><p v-if="projectError && !deleteTarget" class="inline-error" role="alert">{{ projectError }}</p><p v-if="projectNotice" role="status">{{ projectNotice }}</p><p v-if="anyDirty" class="subtle">请先保存当前修改，再删除或恢复项目。</p><label class="project-search">搜索项目<input v-model="projectSearch" placeholder="按项目名称或编号搜索"></label><div v-if="!boot.projects?.length" class="subtle">暂无项目。</div><div class="project-grid"><div v-for="p in visibleProjects" :key="p.id" class="project-card"><div><strong>{{ p.name }}</strong><span v-if="p.id===project?.id" class="chip good">当前项目</span><p>{{ projectTypeLabel(p) }} · {{ p.episode_count }} 集</p></div><div class="actions"><button :disabled="busy||changing" @click="enterProject(p.id)">{{ p.id===project?.id?'进入当前项目':'选择并进入' }}</button><button :disabled="busy||changing||anyDirty" @click="prepareDelete(p)">删除</button></div></div></div><p v-if="boot.projects.length && !visibleProjects.length" class="empty">没有匹配的项目，请调整搜索词。</p><Teleport to="body"><div v-if="deleteTarget" class="overlay" @keydown.esc="!changing && (deleteTarget=null)"><div class="modal project-delete-modal" role="dialog" aria-modal="true" aria-labelledby="delete-project-title"><h2 id="delete-project-title">删除项目：{{ deleteTarget.name }}</h2><p>项目及其生成文件将被永久删除，排队任务同时取消，无法在工作台恢复。</p><label>输入“我同意”以确认删除<input v-model="deleteConfirmation" autocomplete="off" placeholder="我同意" autofocus></label><p v-if="projectError" class="inline-error" role="alert">{{ projectError }}</p><div class="actions"><button :disabled="changing" @click="deleteTarget=null;deleteConfirmation=''">取消</button><button class="primary" :disabled="changing||busy||anyDirty||deleteConfirmation!=='我同意'" @click="changeProject(deleteTarget!,'delete')">{{ changing?'删除中…':'确认删除' }}</button></div></div></div></Teleport></section></template>

