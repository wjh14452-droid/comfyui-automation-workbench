<script setup lang="ts">
import { computed, ref } from 'vue';
import type { CatalogCandidateReview } from '../workbench-api';

const props = defineProps<{ review: CatalogCandidateReview; disabled: boolean }>();
const emit = defineEmits<{ save: [choices: Record<string, number>] }>();
const choices = ref<Record<string, number>>({});
const ready = computed(() => props.review.input_current && props.review.conflicts.length > 0
  && props.review.conflicts.every(asset => props.review.valid_indices.includes(choices.value[asset.asset_id])));

function chooseAll(index: number) {
  choices.value = Object.fromEntries(props.review.conflicts.map(asset => [asset.asset_id, index]));
}
</script>

<template>
  <section class="revision-edits">
    <h4>确认资产目录差异</h4>
    <p>{{ review.valid_indices.length }} / {{ review.root_count }} 份通过校验 · {{ review.conflicts.length }} 项有差异</p>
    <p v-for="item in review.invalid" :key="item.index">第 {{ item.index }} 份 · {{ item.error }}</p>
    <template v-if="review.input_current && review.conflicts.length">
      <div class="actions left">
        <button v-for="index in review.valid_indices" :key="index" class="ghost" :disabled="disabled"
          @click="chooseAll(index)">差异项选用第 {{ index }} 份</button>
        <button :disabled="disabled || !ready" @click="emit('save', choices)">保存所选目录（0 API）</button>
      </div>
      <details v-for="asset in review.conflicts" :key="asset.asset_id">
        <summary>{{ asset.asset_id }} · {{ asset.name }} · {{ choices[asset.asset_id] ? `第 ${choices[asset.asset_id]} 份` : '待选' }}</summary>
        <label>保留版本
          <select v-model="choices[asset.asset_id]" :disabled="disabled">
            <option disabled :value="undefined">选择版本</option>
            <option v-for="variant in asset.variants" :key="variant.index" :value="variant.index">
              第 {{ variant.index }} 份{{ variant.present ? '' : '（未列该资产）' }}
            </option>
          </select>
        </label>
        <div v-for="variant in asset.variants" :key="variant.index">
          <strong>第 {{ variant.index }} 份</strong>
          <pre v-if="variant.present">{{ JSON.stringify(variant.changes, null, 2) }}</pre>
          <p v-else>未列该资产</p>
        </div>
      </details>
    </template>
  </section>
</template>

<style scoped>
pre { white-space: pre-wrap; overflow-wrap: anywhere; }
details { margin-block: 0.5rem; }
</style>
