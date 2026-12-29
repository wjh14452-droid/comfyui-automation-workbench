<script setup lang="ts">
import {useFlow} from '../context';
const {project,episode,activeStoryboard,busy,pendingJobs,anyDirty,storyboardEdit,parsedStoryboardEdit,storyboardHistory,beginStoryboardEdit,changeStoryboard,changeStoryboardShot,closeStoryboardEdit,saveStoryboardEdit,recoverStoryboard,label,result,jobDetails}=useFlow();
function shots(row:any){return (row.segment||row).shots||[];}
</script>
<template>
<section class="panel" data-testid="storyboard-editor">
 <div class="panel-head"><div><h3>分镜编辑与版本记录</h3></div><button v-if="activeStoryboard&&!storyboardEdit" :disabled="busy||!!pendingJobs||anyDirty" @click="beginStoryboardEdit()">编辑当前分镜</button></div>
 <div v-if="storyboardEdit" class="editor-box">
  <h4>编辑 {{ storyboardEdit.episodeId }} · 来源 {{ storyboardEdit.sourceJobId }}</h4>
  <p>基于项目版本 {{ storyboardEdit.baseVersion }}；保存后生成本地新版本。原 API 输出可在下方历史记录中查看。</p>
  <template v-if="parsedStoryboardEdit?.segments?.length">
   <details v-for="(row,index) in parsedStoryboardEdit.segments" :key="index"><summary>第 {{ Number(index)+1 }} 段 · {{ (row.segment||row).duration }} 秒</summary>
    <div v-for="(shot,shotIndex) in shots(row)" :key="shotIndex" class="editor-box"><strong>镜头 {{ Number(shotIndex)+1 }}</strong>
     <label>画面描述<textarea :disabled="busy" :value="shot.description" rows="3" @input="changeStoryboardShot(Number(index),Number(shotIndex),'description',($event.target as HTMLTextAreaElement).value)"></textarea></label>
     <label v-if="'director_plan' in shot">导演计划<textarea :disabled="busy" :value="shot.director_plan" rows="3" @input="changeStoryboardShot(Number(index),Number(shotIndex),'director_plan',($event.target as HTMLTextAreaElement).value)"></textarea></label><label v-else>视频调度<textarea :disabled="busy" :value="shot.video_direction" rows="3" @input="changeStoryboardShot(Number(index),Number(shotIndex),'video_direction',($event.target as HTMLTextAreaElement).value)"></textarea></label>
     <label>景别<input :disabled="busy" :value="shot.shot_scale" @input="changeStoryboardShot(Number(index),Number(shotIndex),'shot_scale',($event.target as HTMLInputElement).value)"></label>
    </div>
   </details>
  </template>
  <details :open="!parsedStoryboardEdit"><summary>完整分镜 JSON 编辑（含对白、时间与引用）</summary><label>分镜 JSON<textarea :disabled="busy" :value="storyboardEdit.content" rows="18" @input="changeStoryboard(($event.target as HTMLTextAreaElement).value)"></textarea></label></details>
  <p v-if="!parsedStoryboardEdit" class="inline-error">当前 JSON 尚未完整，内容保留供人工修订；不会自动补写或请求 API。</p>
  <div class="actions"><span :class="storyboardEdit.dirty?'dirty':'subtle'">{{ storyboardEdit.dirty?'未保存':'尚未修改' }}</span><button :disabled="busy" @click="closeStoryboardEdit">关闭编辑</button><button class="primary" :disabled="busy||!storyboardEdit.dirty||!!pendingJobs" @click="saveStoryboardEdit">保存分镜新版本（不调用 API）</button></div>
 </div>
 <p v-if="!storyboardHistory.length" class="subtle">本集暂无分镜任务。</p>
 <div v-for="j in storyboardHistory" :key="j.id" class="job-row">
  <div><strong>{{ label(j.kind) }} · {{ label(j.status) }}</strong><small>{{ j.id }} · {{ j.published?'已发布':'未发布到当前项目' }}</small><small v-if="j.source_job_id">来源任务 {{ j.source_job_id }}</small><p v-if="j.handling?.message">{{ j.handling.message }}</p><p v-if="j.error" class="inline-error">{{ j.error }}</p></div>
  <div class="actions"><button @click="result(j.id)">{{ jobDetails[j.id]?'收起版本回执':'查看版本回执' }}</button><button v-if="(jobDetails[j.id]?.job?.handling||j.handling)?.can_recover_storyboard" :disabled="busy||anyDirty||!!pendingJobs" @click="recoverStoryboard(j)">从原响应本地恢复（0 API）</button><button v-if="(jobDetails[j.id]?.job?.handling||j.handling)?.can_edit_storyboard||j.source_job_id" :disabled="busy||anyDirty||!!pendingJobs" @click="beginStoryboardEdit(j)">人工修订此版本（0 API）</button></div>
  <div v-if="jobDetails[j.id]" class="job-evidence"><p>状态：{{ label(j.status) }} · {{ j.published ? '已发布' : '未发布' }}</p><p v-if="j.handling?.message">{{ j.handling.message }}</p><p v-if="j.error" class="inline-error">失败原因：{{ j.error }}</p></div>
 </div>
</section>
</template>

