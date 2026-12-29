<script setup lang="ts">
import {computed} from 'vue';
const props=defineProps<{episodes:Record<string,{total:number;finished:number;approved:number}>;episodeCount:number;queue?:{worker_available?:boolean;disconnected?:number;paused?:boolean;queued?:number;running?:number;failed?:number;unknown?:number;unknown_details?:Array<{episode_id:string;segment_id:string;reason:string}>};loaded:boolean;error?:boolean}>();
const counts=computed(()=>Object.values(props.episodes).reduce((n,e)=>({total:n.total+Math.max(0,e.total),finished:n.finished+Math.min(e.total,Math.max(0,e.finished)),approved:n.approved+Math.min(e.total,Math.max(0,e.approved))}),{total:0,finished:0,approved:0}));
const percent=computed(()=>counts.value.total?Math.floor(100*counts.value.finished/counts.value.total):0);
const pendingPlan=computed(()=>Math.max(0,props.episodeCount-Object.keys(props.episodes).length));
const label=computed(()=>{
 if(!props.loaded)return '读取制作进度…';
 const q=props.queue;
 if(q?.paused)return '队列已暂停';
 if(props.error)return '进度待刷新';
 if(q?.worker_available===false&&(q.queued||q.disconnected))return '任务后台离线';
 if(q?.disconnected&&!q.running)return '等待核对中断任务';
 if(q?.running)return '正在生成';
 if(q?.queued)return '排队中';
 return counts.value.total&&counts.value.finished===counts.value.total&&!pendingPlan.value?'已全部保存':'待生成';
});
</script>
<template>
 <section class="project-video-progress" aria-label="全剧视频制作进度" :aria-busy="!loaded">
  <div class="progress-heading"><strong>全剧视频制作进度</strong><span>{{ label }}</span><strong v-if="loaded&&counts.total">{{ percent }}%</strong></div>
  <progress v-if="loaded" :value="counts.finished" :max="counts.total||1" aria-label="已保存视频段数"></progress><progress v-else aria-label="读取制作进度"></progress>
  <div v-if="loaded" class="progress-counts"><span>已保存 {{ counts.finished }} / {{ counts.total }} 段</span><span>已确认 {{ counts.approved }} 段</span><span v-if="!error">生成中 {{ queue?.running||0 }}</span><span v-if="queue?.disconnected" class="needs-attention">失联待核对 {{ queue.disconnected }}</span><span>排队 {{ queue?.queued||0 }}</span><span v-if="queue?.failed" class="needs-attention">失败 {{ queue.failed }}</span><span v-if="queue?.unknown" class="needs-attention">待确认结果 {{ queue.unknown }}</span><span v-if="pendingPlan">另 {{ pendingPlan }} 集尚无分镜，未计入总段数</span><span v-if="error" class="needs-attention">进度刷新暂未成功，保留上次结果</span></div>
  <small v-else-if="error">暂未读取到进度，稍后自动重试。</small>
  <div v-if="loaded && queue?.unknown" class="needs-attention pending-results" role="status">
   <div v-for="row in queue.unknown_details" :key="row.episode_id+row.segment_id">
    {{ row.episode_id.replace(/^EP0*(\d+)$/, '第$1集') }} · {{ row.segment_id }} · {{ row.reason }}
   </div>
   <small v-if="queue.unknown_details && queue.unknown > queue.unknown_details.length">另有 {{ queue.unknown - queue.unknown_details.length }} 段，请查看任务记录。</small>
   <small>生成结果尚未核实，已保留原任务。请先查看任务记录，避免重复生成。</small>
  </div>
 </section>
</template>
<style scoped>
.pending-results{margin-top:8px;line-height:1.6;overflow-wrap:anywhere}
.project-video-progress{padding:18px 22px;border:1px solid var(--line,#c5d5d2);border-radius:16px;margin-bottom:18px;background:var(--panel,#f3f6f2)}
.progress-heading,.progress-counts{display:flex;align-items:center;gap:18px;flex-wrap:wrap}.progress-heading>strong:last-child{margin-left:auto}.progress-heading{margin-bottom:12px}.progress-counts{margin-top:10px;color:#52615c;font-size:14px}
progress{display:block;width:100%;height:15px;border:0;border-radius:9px;overflow:hidden;accent-color:#d4ae48;background:#e1e7e4}progress::-webkit-progress-bar{background:#e1e7e4;border-radius:9px}progress::-webkit-progress-value{background:#d4ae48;border-radius:9px;transition:width .3s}progress::-moz-progress-bar{background:#d4ae48;border-radius:9px}.needs-attention{color:#996900}
</style>
