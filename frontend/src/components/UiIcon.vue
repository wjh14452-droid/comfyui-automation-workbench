<script setup lang="ts">
defineProps<{name:string}>();
</script>
<template>
<svg class="ui-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
 <template v-if="name==='总览'"><path d="M3 10.5 12 3l9 7.5V20H4v-9.5Z"/><path d="M9 20v-6h6v6"/></template>
 <template v-else-if="name==='项目管理'"><path d="M3 6.5h6l2 2h10v10.5H3z"/></template>
 <template v-else-if="name==='项目 Agent'"><path d="M20 15V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v13l4-3h10a2 2 0 0 0 2-1zM8 9h8M8 12h5"/></template>
 <template v-else-if="name==='剧本流程'"><path d="M5 3h10l4 4v14H5z"/><path d="M15 3v5h4M8 12h8M8 16h8"/></template>
 <template v-else-if="name==='资产库'"><path d="m12 3 8 4.5v9L12 21l-8-4.5v-9L12 3Z"/><path d="m4 7.5 8 4.5 8-4.5M12 12v9"/></template>
 <template v-else-if="name==='制作视频'"><rect x="3" y="5" width="18" height="14" rx="3"/><path d="m10 9 5 3-5 3z"/></template>
 <template v-else-if="name==='自动剪辑'"><circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="m8.2 8.2 11 11M8.2 15.8 19.6 4.4"/></template>
 <template v-else-if="name==='自由画布'"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/></template>
 <template v-else-if="name==='任务后台'"><rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/></template>
 <template v-else-if="name==='设置'"><path d="m10 3-.5 2-1.6.7-1.8-1-2 2 1 1.8L4.5 10l-2 .5v3l2 .5.7 1.6-1 1.8 2 2 1.8-1 1.6.7.5 2h3l.5-2 1.6-.7 1.8 1 2-2-1-1.8.7-1.6 2-.5v-3l-2-.5-.7-1.6 1-1.8-2-2-1.8 1-1.6-.7-.5-2z"/><circle cx="11.5" cy="12" r="3"/></template>
 <template v-else><path d="M7 18H5a3.5 3.5 0 0 1-.3-7A7 7 0 0 1 18 9a4.5 4.5 0 0 1 1 9h-2M12 21V12m-3 3 3-3 3 3"/></template>
</svg>
</template>
