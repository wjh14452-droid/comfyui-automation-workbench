<script setup lang="ts">
import {computed} from 'vue';
import {summarize,type ProgressRow} from '../subtitleProgress';
const props=defineProps<{rows:ProgressRow[];batch:boolean;offline?:boolean}>();
const current=computed(()=>summarize(props.rows,props.batch));
const lines=computed(()=>[
  {name:'字幕检测',...current.value.detect},
  {name:'去字幕',...current.value.erase}
]);
</script>
<template>
  <div class="subtitle-meters" :class="{offline}" aria-label="字幕任务进度">
    <div class="meter-title">
      <strong>{{ current.title }}</strong>
      <span v-if="offline">连接中断，显示上次进度</span>
      <span v-else>{{ current.text }}</span>
    </div>
    <div class="meter-grid">
      <div v-for="line in lines" :key="line.name" class="meter-stage" :data-kind="line.kind">
        <div class="meter-head"><span>{{ line.name }}</span><strong>{{ line.label }}</strong></div>
        <div class="meter-track" role="progressbar" :aria-label="line.name+'进度'" :aria-valuenow="line.value"
          aria-valuemin="0" aria-valuemax="100" :aria-valuetext="line.label">
          <div :style="{width:line.value+'%'}"></div>
        </div>
      </div>
    </div>
  </div>
</template>
<style scoped>
.subtitle-meters{background:#f5f9f8;border:1px solid #d5e5e1;border-radius:10px;padding:10px 14px 13px;margin:9px 0 2px;line-height:1.45;font-size:13px}
.meter-title,.meter-head{display:flex;align-items:baseline;gap:6px 12px}
.meter-title{color:#50645e;flex-wrap:wrap;overflow-wrap:anywhere}
.meter-title strong{color:#183e38;font-size:14px}
.meter-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px 24px;margin-top:7px}
.meter-stage{--fill:#2876b3;--ink:#185885}
.meter-stage+.meter-stage{--fill:#148061;--ink:#12654c}
.meter-head{justify-content:space-between;margin-bottom:5px;color:#344941}
.meter-head strong{color:var(--ink);font-variant-numeric:tabular-nums;font-weight:600}
.meter-track{height:8px;border-radius:5px;background:#dfe9e6;overflow:hidden}
.meter-track div{height:100%;border-radius:inherit;background:var(--fill);transition:width .3s ease-out}
.meter-stage[data-kind="idle"]{--ink:#596e68}
.meter-stage[data-kind="error"]{--ink:#964618;--fill:#c66729}
.offline{filter:grayscale(.85)}
@media(max-width:560px){.meter-grid{grid-template-columns:1fr}.subtitle-meters{padding:9px 11px}.meter-title{gap:3px 8px}}
@media(prefers-reduced-motion:reduce){.meter-track div{transition:none}}
</style>
