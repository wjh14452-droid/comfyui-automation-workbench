<script setup lang="ts">
import type {ExportVariant} from '../approved-export';
defineProps<{disabled:boolean}>();
const variant=defineModel<ExportVariant>({required:true});
</script>
<template>
 <label class="export-choice">导出版本
  <select v-model="variant" :disabled="disabled" aria-label="导出版本">
   <option value="prefer_clean">优先去字幕（默认）</option>
   <option value="original">仅导出原片</option>
  </select>
 </label>
</template>
<style scoped>
.export-choice{display:inline-flex;align-items:center;gap:10px;margin:0;white-space:nowrap}
.export-choice select{margin:0;width:auto;max-width:100%;min-height:36px}
</style>
