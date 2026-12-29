<script setup lang="ts">
import {computed,ref,watch} from 'vue';
import {useFlow} from '../context';
import {getCurrentAutoFlow,type AutoFlow} from '../workbench-api';
const {project,episode,activeStoryboard,jobList}=useFlow();
const flow=ref<AutoFlow|null>(null), flowKnown=ref(false);
let flowRead=0;
watch(()=>[project.value?.id,project.value?.version],async ([id])=>{const read=++flowRead;flow.value=null;flowKnown.value=false;if(!id)return;try{const current=await getCurrentAutoFlow(id);if(read===flowRead && project.value?.id===id){flow.value=current;flowKnown.value=true;}}catch{if(read===flowRead && project.value?.id===id)flowKnown.value=false;}},{immediate:true});
const locked=computed(()=>activeStoryboard.value?.contract==='R52_LOCKED_STORYBOARD_PLAN_V1');
const rows=computed(()=>activeStoryboard.value?.technical?.segments||[]);
const jobs=computed(()=>jobList.value.filter((j:any)=>j.kind==='video_prompts'&&j.episode_id===episode.value));
function sid(row:any,index:number){return row.segment_id||`SEG${String(index+1).padStart(4,'0')}`;}
function status(row:any,index:number){const id=sid(row,index),board=activeStoryboard.value;if(board?.prompt_expansion_status?.[id]==='ready')return '已完成';const job=jobs.value.find((j:any)=>['QUEUED','RUNNING'].includes(j.status)&&(!j.segment_ids?.length||j.segment_ids.includes(id)));if(job)return '生成中';if(board?.prompt_expansion_status?.[id]==='stale'||board?.input_stale||board?.style_stale||board?.prompt_expansion?.[id])return '已过期';const last=jobs.value.filter((j:any)=>!j.segment_ids?.length||j.segment_ids.includes(id)).sort((a:any,b:any)=>(b.created_at||0)-(a.created_at||0))[0];if(last&&['FAILED','UNKNOWN','NEEDS_USER_ACTION'].includes(last.status))return '展开失败';return '待展开';}
const missing=computed(()=>rows.value.some((r:any,i:number)=>status(r,i)!=='已完成'));
function display(value:any):string {if(value==null)return '';if(typeof value==='string'||typeof value==='number')return String(value);if(Array.isArray(value))return value.map(display).filter(Boolean).join('、');return Object.values(value).map(display).filter(Boolean).join(' · ');}
</script>
<template>
<section v-if="activeStoryboard" class="panel">
 <div class="panel-head"><div><h3>{{ locked?'已锁定的分镜计划':'分镜详情' }}</h3><p v-if="locked" class="subtle">分镜计划已锁定，视频提示词按段展开。</p></div></div>
 <p v-if="locked && !flowKnown" class="subtle">自动流程状态暂不可用，请刷新项目后再操作。</p>
 <p v-if="locked && flow && flow.status==='PAUSED' && missing" class="subtle">自动流程已暂停，请在自动生产中处理并恢复。</p>
 <p v-if="!rows.length" class="subtle">暂无可显示的分镜段，可在编辑与版本记录中查看原结果。</p>
 <details v-for="(row,i) in rows" :key="sid(row,Number(i))"><summary>第 {{ Number(i)+1 }} 段 · {{ (row.segment||row).duration || 10 }} 秒<span v-if="locked"> · 视频提示词{{ status(row,Number(i)) }}</span></summary>
  <div v-for="(shot,n) in (row.segment||row).shots || []" :key="n" class="editor-box"><strong>镜头 {{ Number(n)+1 }} · {{ shot.start }}–{{ shot.end }} 秒 · {{ shot.shot_scale }}</strong>
   <p v-if="shot.description">画面：{{ shot.description }}</p><p v-if="shot.director_plan">导演计划：{{ shot.director_plan }}</p>
   <p v-if="(activeStoryboard.director_dialogue?.[sid(row,Number(i))]?.[Number(n)] || shot.dialogue)?.length">对白：<span v-for="(line,k) in (activeStoryboard.director_dialogue?.[sid(row,Number(i))]?.[Number(n)] || shot.dialogue)" :key="k">{{ display(line.speaker || line.speaker_name || line.speaker_ref) }} {{ display(line.text || line.turn_ref) }}<span v-if="Number(k)<(activeStoryboard.director_dialogue?.[sid(row,Number(i))]?.[Number(n)] || shot.dialogue).length-1">；</span></span></p>
   <p v-if="!locked && shot.video_direction">视频提示词：{{ shot.video_direction }}</p>
   <p v-if="locked && status(row,Number(i))==='已完成' && activeStoryboard.prompt_expansion?.[sid(row,Number(i))]?.result?.shots?.find((x:any)=>x.shot_index===Number(n)+1)?.video_direction">视频提示词：{{ activeStoryboard.prompt_expansion[sid(row,Number(i))].result.shots.find((x:any)=>x.shot_index===Number(n)+1).video_direction }}</p>
   <template v-if="locked && status(row,Number(i))==='已完成'">
    <p v-for="label in activeStoryboard.prompt_expansion?.[sid(row,Number(i))]?.result?.shot_text_directory?.[String(Number(n)+1)] || []" :key="label.id" class="subtle">画面原字（仅在物件上显示）　{{ label.text }}</p>
   </template>
  </div>
  <template v-if="locked && status(row,Number(i))==='已完成'"><p v-if="activeStoryboard.prompt_expansion[sid(row,Number(i))].result.summary">段落概述：{{ activeStoryboard.prompt_expansion[sid(row,Number(i))].result.summary }}</p><p v-if="activeStoryboard.prompt_expansion[sid(row,Number(i))].result.retention_analysis">参考一致性：{{ activeStoryboard.prompt_expansion[sid(row,Number(i))].result.retention_analysis }}</p><p v-if="activeStoryboard.prompt_expansion[sid(row,Number(i))].result.overall_soundscape">声音：{{ activeStoryboard.prompt_expansion[sid(row,Number(i))].result.overall_soundscape }}</p></template>
 </details>
</section>
</template>
