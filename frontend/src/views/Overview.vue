<script setup lang="ts">
import {computed} from 'vue';
import { displayId } from '../display-id';
import { useFlow } from '../context';
import type { Obj } from '../session';
const {project,episodes,assets,jobList,missing,episodeLabel,label,navigate,currentJob}=useFlow();
const recentJobs=computed(()=>[...jobList.value].sort((a:Obj,b:Obj)=>Number(b.created_at||0)-Number(a.created_at||0)).slice(0,4));
function usageText(value:unknown){if(!value||typeof value!=='object')return '暂无用量记录';const row=value as Record<string,unknown>;const names:Record<string,string>={input_tokens:'输入词元',prompt_tokens:'输入词元',output_tokens:'输出词元',completion_tokens:'输出词元',total_tokens:'总词元',cost:'费用',total_cost:'费用',requests:'请求数'};const parts=Object.entries(row).filter(([key,v])=>key in names&&typeof v==='number').map(([key,v])=>`${names[key]} ${v}`);return parts.length?parts.join(' · '):'用量已记录';}
function errorText(value:unknown):string{if(typeof value==='string')return value;if(value&&typeof value==='object'){const row=value as Record<string,unknown>;return typeof row.message==='string'?row.message:typeof row.detail==='string'?row.detail:'任务未完成，请核对输入或接口设置。';}return '';}</script>
<template><div v-if="!project" class="panel empty">还没有项目，请新建项目导入剧本。</div><template v-else>
 <div class="overview-grid"><div class="metric"><small>集数</small><strong>{{ episodes.length }}</strong></div><div class="metric"><small>资产</small><strong>{{ assets.length }}</strong></div><div class="metric"><small>技术检查</small><strong>{{ project.validation?.ready?'已就绪':'待处理' }}</strong></div><div class="metric"><small>任务</small><strong>{{ project.job_count ?? jobList.length }}</strong></div></div>
 <div class="section-title"><div><h2>制作流程</h2></div></div><div class="steps project-stages"><div v-for="(s,i) in project.steps || []" :key="s.id" class="step"><div class="step-head"><b>{{ String(Number(i)+1).padStart(2,'0') }}</b><span class="status">{{ s.id==='storyboard'?({done:'已完成',in_progress:'部分完成',pending:'待处理'} as Record<string,string>)[s.status] || label(s.status):label(s.status) }}</span></div><strong>{{ s.title }}</strong><p v-if="s.id==='storyboard' && s.detail && s.ready">{{ s.detail }}</p><p v-if="!s.ready && s.id!=='media_not_integrated'" class="inline-error">{{ missing(s.id) }}</p></div></div>
  <details v-if="project.seed_notes?.length"><summary>导入记录</summary><div v-for="(note,i) in project.seed_notes" :key="i">{{ note.message || note }}</div></details><div v-if="currentJob" class="job-banner"><span>当前任务：{{ label(currentJob.kind) }} {{ episodeLabel(currentJob.episode_id) }}</span><strong>{{ currentJob.stage==='expansion_complete_with_notes'?'已完成 · 有提示':currentJob.stage==='expansion_partial'?'部分展开完成':currentJob.stage==='planning_partial'?'规划待补缺':label(currentJob.status) }}</strong><span v-if="currentJob.stage==='retained_historical' || (currentJob.status==='SUCCEEDED' && currentJob.published===false)">结果已保存为历史记录；当前资料已变化，需重新生成。</span><span v-if="currentJob.stage">{{ label(currentJob.stage) }}</span><span v-if="currentJob.usage">用量 {{ usageText(currentJob.usage) }}</span><span v-if="currentJob.error">{{ errorText(currentJob.error) }}</span></div>
<section v-if="recentJobs.length" class="panel recent-tasks"><div class="panel-head"><div><h3>最近任务</h3></div><button class="link" @click="navigate('任务后台')">查看全部任务 →</button></div><div v-for="j in recentJobs" :key="j.id" class="check-row"><div><strong>{{ label(j.kind) }}</strong><small>{{ episodeLabel(j.episode_id || '') }} · 任务 {{ displayId(j.id) }}</small></div><span class="chip" :class="j.stage==='expansion_partial'?'warn':j.status==='SUCCEEDED'?'good':['FAILED','UNKNOWN'].includes(j.status)?'warn':''">{{ j.stage==='expansion_complete_with_notes'?'已完成 · 有提示':j.stage==='expansion_partial'?'部分展开完成':label(j.status) }}</span></div></section></template></template>



<style scoped>
.project-stages{grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
.project-stages .step{display:grid;grid-template-columns:auto 1fr auto;gap:4px 12px;align-items:center;padding:16px}
.project-stages .step-head{display:contents}
.project-stages b{grid-column:1;grid-row:1;font-size:14px}
.project-stages strong{grid-column:2;grid-row:1}
.project-stages .status{grid-column:3;grid-row:1}
.project-stages p{grid-column:2/-1;margin:0}
@media(max-width:1100px){.project-stages{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:750px){.project-stages{grid-template-columns:1fr}.project-stages .step{padding:12px}}
</style>
