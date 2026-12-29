<script setup lang="ts">
import {computed,onActivated,onMounted,ref} from 'vue';
import {editing,commandLine,publishEditingSettings,type EditSettings,type EditSkill} from '../editing';
const state=ref<EditSettings|null>(null),busy=ref(false),message=ref(''),error=ref(''),remove=ref(''),preview=ref('');
const form=ref(false),key=ref(''),name=ref(''),content=ref(''),archive=ref(''),fileName=ref(''),reading=ref(false);
const selected=computed(()=>state.value?.skills.find(s=>s.id===state.value?.selected));
const activePreview=computed(()=>state.value?.skills.find(s=>s.id===preview.value));
const delItem=computed(()=>state.value?.skills.find(s=>s.id===remove.value));
function useState(value:EditSettings){state.value=value;publishEditingSettings(value)}
async function load(){
 if(busy.value)return;
 busy.value=true;error.value='';
 try{useState(await editing<EditSettings>('settings'))}catch(e){error.value=(e as Error).message}finally{busy.value=false}
}
onMounted(load);onActivated(()=>{if(!form.value&&!remove.value)void load()});
async function change(action:string,fields:Record<string,unknown>,success:string){
 if(!state.value||busy.value||reading.value)return;
 busy.value=true;message.value='';error.value='';
 try{
  useState(await editing<EditSettings>('settings',{action,revision:state.value.revision,...fields}));
  message.value=success;remove.value='';preview.value='';
  if(action==='save'||action==='upload')closeForm();
 }catch(e){error.value=(e as Error).message}finally{busy.value=false}
}
function closeForm(){form.value=false;key.value='';name.value='';content.value='';archive.value='';fileName.value=''}
function edit(s?:EditSkill){
 closeForm();error.value='';message.value='';remove.value='';preview.value='';
 key.value=s&&!s.builtin?s.id:'';name.value=s?(s.builtin?'我的精剪方案':s.name):'';content.value=s?.content||'';form.value=true;
}
async function choose(e:Event){
 const el=e.target as HTMLInputElement,f=el.files?.[0];if(!f)return;
 reading.value=true;error.value='';archive.value='';fileName.value='';content.value='';
 try{
  if(!/\.(txt|md|json|zip)$/i.test(f.name))throw Error('请上传 MD、TXT、JSON 或 ZIP。');
  if(f.size>6*1024*1024)throw Error('请上传小于 6 MB 的文件。');
  if(/\.zip$/i.test(f.name)){
   archive.value=await new Promise<string>((resolve,reject)=>{
    const reader=new FileReader();reader.onload=()=>resolve(String(reader.result).split(',')[1]);
    reader.onerror=()=>reject(Error('压缩包读取失败。'));reader.readAsDataURL(f);
   });
  }else{
   if(f.size>128*1024)throw Error('剪辑说明最大为 128 KB。');
   content.value=new TextDecoder('utf-8',{fatal:true}).decode(await f.arrayBuffer());
  }
  fileName.value=f.name;
  if(!key.value){
   const declared=content.value.match(/^---\s*\r?\n[\s\S]{0,1000}?^name:\s*([^\r\n]+)/m)?.[1].trim();
   const label=(declared||f.name.replace(/\.[^.]+$/,'')).slice(0,76);
   let next=label,i=1;
   while(state.value?.skills.some(s=>s.name===next))next=label+' '+(++i);
   name.value=next;
  }
 }catch(err){error.value=(err as Error).message}
 finally{reading.value=false;el.value=''}
}
function save(){
 void change('save',{id:key.value||undefined,name:name.value.trim(),...(archive.value?{archive:archive.value}:{content:content.value}),select:true},'剪辑 Skill 已保存并启用。')
}
async function copyCli(){
 try{await navigator.clipboard.writeText(commandLine('projects'));message.value='已复制项目查询命令。'}catch{error.value='请手动复制下方命令。'}
}
</script>
<template>
<section class="panel edit-config" aria-label="自动剪辑设置">
 <div class="panel-head"><div><h3>自动剪辑与 Skill</h3><p class="subtle">当前使用 <strong>{{selected?.name||'正在读取'}}</strong> · 适用于本机所有项目</p></div>
  <div class="buttons"><button class="ghost" :disabled="busy" @click="load">重新检测</button>
  
  <button class="primary" :disabled="busy||form||!state" @click="edit()">＋ 添加剪辑 Skill</button></div>
 </div>
 <div v-if="state" class="connection">
  <div><span class="chip" :class="state.detected?'good':'warn'">{{state.detected?'已检测到独立 Codex CLI':'未检测到 Codex CLI'}}</span>
   <span class="subtle"> {{state.detected?'开始剪辑时使用本机 Codex 的登录和额度。':'登录后重新检测，或用其他 Agent 接入。'}}</span></div>
  <label class="toggle"><input type="checkbox" :checked="state.cli_mode" :disabled="busy" @change="change('cli_mode',{enabled:!state.cli_mode},'命令行入口显示设置已保存。')"> 无 Codex CLI 时也显示自动剪辑入口</label>
  <details><summary>查看 CLI 连接方式</summary><p v-if="state.agent_path">Codex 程序 · {{state.agent_path}}</p>
   <p>保持工作台运行，将 PowerShell 命令交给本机 Agent。</p>
   <code>{{commandLine('projects')}}</code> <button class="ghost" @click="copyCli">复制命令</button>
  </details>
 </div>
 <p v-if="message" class="media-notice" role="status">{{message}}</p>
 <p v-if="error" class="inline-error" role="alert">{{error}}</p>
 <div v-for="s in state?.skills" :key="s.id" class="edit-entry" :class="{selected:s.id===state?.selected}">
  <div><strong>{{s.name}}</strong> <span v-if="s.builtin" class="chip">内置默认</span> <span v-if="state?.selected===s.id" class="chip good">正在使用</span></div>
  <div class="buttons">
   <button class="ghost" @click="preview=preview===s.id?'':s.id">{{preview===s.id?'收起':'查看'}}</button>
   <button class="ghost" :disabled="busy||form" @click="edit(s)">{{s.builtin?'复制编辑':'编辑'}}</button>
   <button v-if="state?.selected!==s.id" :disabled="busy||form" @click="change('select',{id:s.id},'已切换剪辑 Skill。')">选用</button>
   <button v-if="!s.builtin" class="ghost danger" :disabled="busy||form" @click="remove=s.id;message=''">删除</button>
  </div>
 </div>
 <pre v-if="activePreview">{{activePreview.content}}</pre>
 <div v-if="delItem" class="confirm" role="alert">
  <span>删除“{{delItem.name}}”？{{delItem.id===state?.selected?'将自动恢复默认方案。':''}}已开始的任务和成片会保留。</span>
  <div class="buttons"><button :disabled="busy" @click="remove=''">取消</button><button class="danger" :disabled="busy" @click="change('delete',{id:delItem.id},'已删除自定义剪辑 Skill。')">确认删除</button></div>
 </div>
 <form v-if="form" class="edit-form" @submit.prevent="save">
  <div class="grid two"><label>方案名称<input v-model="name" maxlength="80" placeholder="例如 快节奏短剧" required></label>
  <label>从文件导入<input type="file" accept=".md,.txt,.json,.zip" :disabled="reading||busy" @change="choose"></label></div>
  <p class="subtle">支持 UTF-8 的 MD、TXT、JSON 或单个 SKILL.md 的 ZIP。仅读取文字。</p>
  <p v-if="archive">{{fileName}} · 保存后可预览 SKILL.md。</p>
  <label v-else>剪辑说明<textarea v-model="content" rows="8" placeholder="粘贴或直接编写剪辑要求，例如保留全部对白，缩短首尾空白，原速输出。"></textarea></label>
  <div class="buttons"><button type="submit" class="primary" :disabled="reading||busy||!name.trim()||(!content.trim()&&!archive)">保存并选用</button>
   <button type="button" :disabled="busy||reading" @click="closeForm">取消</button></div>
 </form>
</section>
</template>
<style scoped>
.edit-config{overflow-wrap:anywhere}
.edit-config h3,.edit-config p{margin:4px 0 8px}
.edit-config .panel-head,.edit-entry,.confirm{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px}
.buttons,.toggle{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.connection,.edit-form,.confirm{padding:14px 16px;margin:12px 0;background:#eaf0ed;border-radius:10px}
.connection details{padding:6px 0 0;margin:0;background:transparent;border:0}
.toggle{font-size:13px;margin:10px 0 2px;color:#415b59}
.toggle input{width:auto}
.edit-entry{padding:12px 10px;border-bottom:1px solid var(--line)}
.edit-entry.selected{background:#e6f2ed;border-radius:8px}
.edit-config pre{white-space:pre-wrap;max-height:290px;overflow:auto;padding:16px;background:#f5f7f4}
.edit-config code{white-space:pre-wrap;font-size:12px}
.edit-form textarea{width:100%;min-height:148px;line-height:1.6}
.edit-form .buttons{justify-content:flex-end;margin-top:12px}
.confirm{background:#fff3e9}.danger{color:#993c30}
</style>
