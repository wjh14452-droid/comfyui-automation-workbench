<script setup lang="ts">
import type { DraftProgress } from '../draft-progress';
defineProps<{ progress: DraftProgress; paused?: boolean }>();
</script>
<template>
 <div class="draft-progress" aria-live="polite">
  <div class="panel-head"><h3>{{ progress.title || '制作稿整理' }}</h3><span class="chip" :class="progress.complete?'good':progress.no_progress_reason?'warn':''">{{ paused?'已暂停':progress.complete?'已通过':progress.label || '处理中' }}</span></div>
  <p v-if="progress.total_lines">本轮已检查 {{ progress.checked_lines || 0 }} / {{ progress.total_lines }} 行<span v-if="progress.round"> · 第 {{ progress.round }} 轮</span></p>
  <progress v-if="progress.total_lines" :max="progress.total_lines" :value="progress.checked_lines || 0" aria-label="本轮检查进度" style="width:100%" />
  <p>待处理 {{ progress.pending_issues || 0 }} 项 · 已修改 {{ progress.changed_lines || 0 }} 行 · 确认保留 {{ progress.unchanged_lines || 0 }} 行<span v-if="progress.repeated_issues"> · 重复问题 {{ progress.repeated_issues }} 项</span></p>
  <p v-if="progress.no_progress_reason" class="inline-error">{{ progress.no_progress_reason }}</p>
 </div>
</template>
