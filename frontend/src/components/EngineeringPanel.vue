<script setup>
import { computed, inject, onBeforeUnmount, ref, watch } from 'vue';
const props = defineProps({ token: String, view: String });
const directory = inject('employeeDirectory');
const visible = computed(() => ['engineering','skills','knowledge'].includes(props.view));
const chats = computed(() => Object.entries(directory.value.chats || {}));
const chat = ref('');
const skills = ref([]), executions = ref([]), documents = ref([]), metrics = ref(null);
const selected = ref(null), error = ref(''), notice = ref(''), busy = ref(false);
const skillId = ref(''), version = ref(1), goal = ref('');
const skill = computed(() => skills.value.find(s => s.id === skillId.value));
const skillVersion = computed(() => skill.value?.versions.find(v => v.version === Number(version.value)));
const skillForm = ref(null), documentForm = ref(null), reviewText = ref('');
const statusNames = {pending:'排队中',running:'执行中',succeeded:'执行成功',failed:'执行失败',needs_attention:'待人工处理'};
const verdictNames = {accepted:'已验收',rejected:'需改进'};
let generation = 0, timer, request = null;
const formatTime = v => v ? new Date(v).toLocaleString('zh-CN', {timeZone:'Asia/Shanghai',hour12:false}) : '—';
const percent = n => n === null || n === undefined ? '暂无样本' : `${(n*100).toFixed(1)}%`;
async function api(path, options={}) {
  const r = await fetch('/api/v1/engineering'+path, {...options,headers:{Authorization:`Bearer ${props.token}`,'Content-Type':'application/json'},signal:AbortSignal.timeout(20000)});
  const value = await r.json();
  if (!r.ok) throw new Error(value.detail?.message || (typeof value.detail === 'string' ? value.detail : `请求未通过校验（${r.status}）`));
  return value;
}
async function refresh() {
  if (!props.token || !visible.value) return;
  const seq = generation;
  try {
    const [s,e,m,d] = await Promise.all([api('/skills'),api('/executions'),api('/metrics'),chat.value ? api('/knowledge?chat_id='+encodeURIComponent(chat.value)) : []]);
    if (seq !== generation) return;
    skills.value=s; executions.value=e; metrics.value=m; documents.value=d;
    if (!skillId.value && s.length) {skillId.value=s[0].id; version.value=s[0].published_version || s[0].revision;}
    if (selected.value) {
      const detail = await api('/executions/'+selected.value.run_id);
      if (seq === generation) selected.value=detail;
    }
    error.value='';
  } catch(e) {if(seq===generation) error.value=e.message;}
}
async function action(fn) {
  if(busy.value) return;
  busy.value=true; error.value=''; notice.value='';
  try {await fn(); await refresh();} catch(e) {error.value=e.message;} finally {busy.value=false;}
}
function chooseSkill() { version.value=skill.value?.published_version || skill.value?.revision || 1; request=null; }
async function execute(retry=null) {
  await action(async()=>{
    const data={skill_id:retry?.skill_id || skillId.value,version:retry?.skill_version || Number(version.value),chat_id:retry?.chat_id || chat.value,goal:retry?.goal || goal.value,retry_of:retry?.run_id || null};
    const key=JSON.stringify(data);
    if(!request || request.key!==key) request={key,id:crypto.randomUUID()};
    const result=await api('/executions',{method:'POST',body:JSON.stringify({...data,request_id:request.id})});
    selected.value=await api('/executions/'+result.run_id);
    notice.value=result.reused?'已复用上次提交的执行。':'任务已提交，后台 Worker 将自动执行。';
  });
}
async function openExecution(id) {await action(async()=>{selected.value=await api('/executions/'+id);reviewText.value='';});}
function newSkill() {skillForm.value={slug:'',name:'',description:'',prompt:'',sectionsText:'范围与依据\n分析结论\n下一步行动',expected_revision:0};}
function editSkill(s) {const v=s.versions[0]; skillForm.value={slug:s.slug,name:v.name,description:v.description,prompt:v.prompt,sectionsText:v.sections.join('\n'),expected_revision:s.revision};}
async function saveSkill() {await action(async()=>{const {sectionsText,...data}=skillForm.value;await api('/skills',{method:'POST',body:JSON.stringify({...data,sections:sectionsText.split('\n').filter(x=>x.trim())})});skillForm.value=null;notice.value='已创建不可变的新版本，旧执行仍使用原版本。';});}
async function publish(s,v) {await action(async()=>{await api(`/skills/${s.id}/publish`,{method:'POST',body:JSON.stringify({expected_revision:s.revision,expected_published_version:s.published_version,version:v})});notice.value=`已发布 v${v}。`;});}
function newDocument() {documentForm.value={id:crypto.randomUUID(),chat_id:chat.value,title:'',content:'',state:'active',expected_revision:0};}
async function editDocument(d) {await action(async()=>{const x=await api('/knowledge/'+d.id);documentForm.value={id:x.id,chat_id:x.chat_id,title:x.title,content:x.content,state:x.state,expected_revision:x.revision};});}
async function importFile(event) {
  const file=event.target.files?.[0]; if(!file)return;
  if(!/\.(md|txt)$/i.test(file.name) || file.size>240000){error.value='仅支持不超过 240 KB 的 Markdown 或文本文件。';return;}
  if(!documentForm.value)newDocument();
  documentForm.value.title=file.name; documentForm.value.content=await file.text(); event.target.value='';
}
async function saveDocument() {await action(async()=>{const {id,...data}=documentForm.value;await api('/knowledge/'+id,{method:'PUT',body:JSON.stringify(data)});documentForm.value=null;notice.value='知识版本已保存，将在下一次执行中检索使用。';});}
async function review(verdict) {await action(async()=>{await api(`/executions/${selected.value.run_id}/reviews`,{method:'POST',body:JSON.stringify({verdict,feedback:reviewText.value,expected_revision:selected.value.review_revision})});notice.value='反馈已记录，可据此改进下一个 Skill 版本。';reviewText.value='';});}
function download() {
  const x=selected.value, a=x.result.artifact;
  const lines=[`# ${a.title}`,'',a.summary,'',`证据快照：${x.snapshot.captured_at}`,`Skill 版本：v${x.skill_version}`];
  for(const s of a.sections)lines.push('',`## ${s.heading}`,'',s.content,'',`来源：${s.source_ids.join('、')}`);
  lines.push('','## 待核实事项','',...a.uncertainties.map(t=>'- '+t));
  const url=URL.createObjectURL(new Blob([lines.join('\n')],{type:'text/markdown;charset=utf-8'}));
  const link=document.createElement('a');link.href=url;link.download=`${a.title.replace(/[\\/:*?"<>|]/g,'_')}.md`;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
watch(chats, value=>{if(!chat.value && value.length)chat.value=value[0][0];},{immediate:true});
watch(()=>[props.token,props.view,chat.value],()=>{generation++;clearInterval(timer);if(visible.value && props.token){refresh();timer=setInterval(refresh,8000);}},{immediate:true});
watch(()=>props.token,()=>{selected.value=null;skills.value=[];executions.value=[];metrics.value=null;documents.value=[];skillForm.value=null;documentForm.value=null;request=null;});
onBeforeUnmount(()=>{generation++;clearInterval(timer);});
</script>

<template>
  <div v-if="visible" class="eng-workspace">
    <p v-if="error" role="alert" class="employee-error">{{error}}</p>
    <p v-if="notice" role="status" class="eng-notice">{{notice}}</p>
    <div class="eng-toolbar"><label>当前项目 <select v-model="chat" aria-label="当前项目"><option value="" disabled>选择项目</option><option v-for="[id,name] in chats" :value="id" :key="id">{{name}}</option></select></label><button :disabled="busy" @click="refresh">刷新实际数据</button></div>
    <template v-if="view==='engineering'">
      <section class="eng-metrics">
        <article><span>近 7 天执行</span><strong>{{metrics?.total ?? '—'}}</strong><small>包含重试产生的新执行</small></article>
        <article><span>执行成功率</span><strong>{{percent(metrics?.success_rate)}}</strong><small>成功 / 已结束 {{metrics?.terminal_count ?? 0}} 次</small></article>
        <article><span>人工验收通过</span><strong>{{metrics?.accepted ?? 0}} / {{metrics?.reviewed ?? 0}}</strong><small>执行成功不等于质量通过</small></article>
        <article><span>执行耗时 P95</span><strong>{{metrics?.p95_execution_seconds?.toFixed(1) ?? '—'}} <small>秒</small></strong><small>实际开始到结束，不含排队</small></article>
      </section>
      <section class="employee-panel eng-section">
        <h2>让数字员工完成一次研发工作</h2><p class="employee-muted">选择 Skill，基于当前项目的真实证据生成产物；审核通过后再发布复用。</p>
        <form @submit.prevent="execute()" class="eng-form">
          <div class="eng-row"><label>Skill<select v-model="skillId" @change="chooseSkill" required><option v-for="s in skills" :key="s.id" :value="s.id">{{s.versions[0].name}}</option></select></label><label>版本<select v-model="version"><option v-for="v in skill?.versions || []" :key="v.version" :value="v.version">v{{v.version}} · {{skill.published_version===v.version?'已发布':'待验证'}}</option></select></label></div>
          <p class="employee-muted">{{skillVersion?.description}}</p>
          <label>具体工作要求<textarea v-model="goal" minlength="5" maxlength="4000" rows="3" required placeholder="例如：为本项目的飞书私聊接收设计测试方案，重点检查重复消息、权限撤销和服务重启。" /></label>
          <div><button class="employee-primary" :disabled="busy || !chat || !skillId">提交后台执行</button></div>
        </form>
      </section>
      <div class="eng-columns">
        <section class="employee-panel eng-section"><h2>执行记录</h2><p v-if="!executions.length" class="employee-muted">暂无执行。提交真实任务后，状态与产物会自动更新。</p>
          <button class="eng-run" v-for="r in executions" :key="r.run_id" :class="{active:selected?.run_id===r.run_id}" @click="openExecution(r.run_id)"><span><b>{{r.name}}</b><small>v{{r.skill_version}} · {{formatTime(r.created_at)}}</small></span><span class="eng-badge" :class="r.status">{{statusNames[r.status]}}</span><p>{{r.goal}}</p><small>{{verdictNames[r.verdict] || '尚未验收'}}{{r.retry_of?' · 失败重试':''}}</small></button>
        </section>
        <section v-if="selected" class="employee-panel eng-section eng-result">
          <div class="eng-row"><h2>{{selected.name}} · 执行详情</h2><button v-if="selected.result?.artifact" @click="download">导出 Markdown</button></div>
          <p>{{statusNames[selected.status]}} · v{{selected.skill_version}} · {{selected.duration_seconds?.toFixed(1) ?? '—'}} 秒</p>
          <p class="employee-muted">快照时间：{{formatTime(selected.snapshot.captured_at)}}。后续消息与知识更新不会改写本次依据。</p>
          <p v-if="selected.snapshot.stale" class="employee-warning">部分同步来源较旧，请核实产物中的时效限制。</p>
          <p v-if="selected.error" class="employee-error">{{selected.error}}</p>
          <button v-if="['failed','needs_attention'].includes(selected.status)" :disabled="busy" @click="execute(selected)">保留失败记录，重新读取证据执行</button>
          <template v-if="selected.result?.artifact">
            <h3>{{selected.result.artifact.title}}</h3><p class="eng-prose">{{selected.result.artifact.summary}}</p>
            <article v-for="s in selected.result.artifact.sections" :key="s.heading" class="eng-artifact"><h3>{{s.heading}}</h3><p class="eng-prose">{{s.content}}</p><details><summary>核对 {{s.source_ids.length}} 条引用</summary><div v-for="key in s.source_ids" :key="key" class="eng-citation"><b>{{selected.snapshot.sources[key]?.title || (key.startsWith('task:')?'飞书任务':key.startsWith('duty:')?'项目职责':'群消息原文')}}</b><pre>{{selected.snapshot.sources[key]?.text || JSON.stringify(selected.snapshot.sources[key],null,2)}}</pre><small>{{key}}</small></div></details></article>
            <div v-if="selected.result.artifact.uncertainties.length" class="employee-warning"><b>待核实事项</b><ul><li v-for="u in selected.result.artifact.uncertainties" :key="u">{{u}}</li></ul></div>
            <p class="employee-muted">自动校验通过：章节完整、引用存在。语义正确性与业务可用性需要人工验收。</p>
            <form @submit.prevent="review('accepted')" class="eng-form"><label>验收意见<textarea v-model="reviewText" minlength="5" maxlength="3000" rows="3" required placeholder="写清哪些内容可用，或哪些证据、测试步骤还需要补充。" /></label><div class="eng-actions"><button class="employee-primary" :disabled="busy || reviewText.trim().length<5">验收通过</button><button type="button" :disabled="busy || reviewText.trim().length<5" @click="review('rejected')">退回改进</button></div></form>
          </template>
          <details><summary>模型与工具执行步骤（{{selected.steps.length}}）</summary><ol><li v-for="s in selected.steps" :key="s.sequence"><b>第 {{s.round}} 轮 · {{s.type}} {{s.tool || ''}}</b><pre>{{JSON.stringify(s,null,2)}}</pre></li></ol></details>
          <details v-if="selected.review_history.length"><summary>验收历史</summary><p v-for="r in selected.review_history" :key="r.revision">{{formatTime(r.created_at)}} · {{verdictNames[r.verdict]}}：{{r.feedback}}</p></details>
          <details><summary>执行标识与证据摘要</summary><code>{{selected.run_id}}</code><p>执行版本 {{selected.execution_version}} · 检查点 {{selected.phase || '尚未生成'}}</p><code>{{selected.snapshot.source_hash}}</code></details>
        </section>
        <section v-else class="employee-panel eng-section eng-empty"><h2>查看工作产物</h2><p>选择一条执行记录，核对引用、工具轨迹和审核历史。</p></section>
      </div>
    </template>
    <template v-if="view==='skills'">
      <div class="eng-row"><p>先试运行并验收，再将指定版本设为默认。修改会创建新版本。</p><button class="employee-primary" @click="newSkill">新建 Skill</button></div>
      <form v-if="skillForm" class="employee-panel eng-section eng-form" @submit.prevent="saveSkill">
        <h2>{{skillForm.expected_revision?'改进下一个版本':'创建 Skill'}}</h2><div class="eng-row"><label>名称<input v-model="skillForm.name" required minlength="2" maxlength="120" /></label><label>标识<input v-model="skillForm.slug" :disabled="skillForm.expected_revision>0" pattern="[a-z][a-z0-9-]{2,79}" required placeholder="release-readiness" /></label></div>
        <label>适用场景<input v-model="skillForm.description" required minlength="5" maxlength="500" /></label>
        <label>Prompt<textarea v-model="skillForm.prompt" required minlength="20" maxlength="10000" rows="8" /></label>
        <label>产物章节（每行一个，2—8 个）<textarea v-model="skillForm.sectionsText" required rows="4" /></label>
        <p class="employee-muted">工具权限固定为读取项目事实、检索当前项目知识、提交待审产物；Prompt 不能扩展权限。</p>
        <div class="eng-actions"><button class="employee-primary" :disabled="busy">保存新版本</button><button type="button" @click="skillForm=null">取消</button></div>
      </form>
      <section class="eng-skill-grid"><article class="employee-panel eng-section" v-for="s in skills" :key="s.id"><div class="eng-row"><h2>{{s.versions[0].name}}</h2><span class="eng-badge">{{s.published_version ? `已发布 v${s.published_version}` : '待验证'}}</span></div><p>{{s.versions[0].description}}</p><button @click="editSkill(s)">编辑新版本</button><details v-for="v in s.versions" :key="v.version"><summary>v{{v.version}} · {{formatTime(v.created_at)}}</summary><p class="eng-prose">{{v.prompt}}</p><p>章节：{{v.sections.join(' / ')}}</p><small>{{metrics?.versions.find(x=>x.skill_id===s.id && x.version===v.version)?.runs ?? 0}} 次真实执行 · {{metrics?.versions.find(x=>x.skill_id===s.id && x.version===v.version)?.accepted ?? 0}} 次验收通过（近 7 天）</small><div><button :disabled="busy || s.published_version===v.version" @click="publish(s,v.version)">发布此版本</button></div></details></article></section>
    </template>
    <template v-if="view==='knowledge'">
      <div class="eng-row"><p>仅检索当前项目的有效文档。保存时保留历史版本，运行时冻结命中的片段。</p><button class="employee-primary" :disabled="!chat" @click="newDocument">新增知识</button></div>
      <form v-if="documentForm" class="employee-panel eng-section eng-form" @submit.prevent="saveDocument"><h2>{{documentForm.expected_revision?'更新知识版本':'新增项目知识'}}</h2><label>从本地导入 Markdown / 文本<input type="file" accept=".md,.txt" @change="importFile" /></label><label>标题<input v-model="documentForm.title" required minlength="2" maxlength="200" /></label><label>正文<textarea v-model="documentForm.content" required minlength="20" maxlength="80000" rows="12" /></label><label>检索状态<select v-model="documentForm.state"><option value="active">有效，可用于新执行</option><option value="archived">归档，保留历史但不再检索</option></select></label><div class="eng-actions"><button class="employee-primary" :disabled="busy">保存知识版本</button><button type="button" @click="documentForm=null">取消</button></div></form>
      <section class="employee-panel eng-section"><p v-if="!documents.length">当前项目暂无知识文档。</p><button class="eng-document" v-for="d in documents" :key="d.id" @click="editDocument(d)"><b>{{d.title}}</b><span>v{{d.revision}} · {{d.characters}} 字符 · {{d.state==='active'?'有效':'已归档'}}</span><small>{{formatTime(d.updated_at)}}</small></button></section>
      <p class="employee-muted">当前为可解释的关键词片段检索；不会把文件交给模型执行，也不会下载文档中的外部链接。</p>
    </template>
  </div>
</template>

<style scoped>
.eng-workspace { display:grid; gap:20px; }
.eng-toolbar,.eng-row,.eng-actions { display:flex; align-items:center; justify-content:space-between; gap:14px; flex-wrap:wrap; }
.eng-toolbar label { display:flex; gap:12px; align-items:center; }
.eng-section { padding:24px; min-width:0; }
.eng-section h2 { margin:0 0 14px; font-size:18px; }
.eng-section h3 { font-size:16px; }
.eng-metrics { display:grid; grid-template-columns:repeat(4,1fr); gap:14px; }
.eng-metrics article { padding:22px; background:var(--surface); border:1px solid var(--border); border-radius:14px; display:grid; gap:8px; }
.eng-metrics span,.eng-metrics small { color:var(--muted); font-size:12px; }
.eng-metrics strong { font-size:28px; color:var(--text); }
.eng-form { display:grid; gap:16px; }
.eng-form label { display:grid; gap:7px; font-weight:600; font-size:13px; }
.eng-form .eng-row label { flex:1; }
.eng-workspace input,.eng-workspace textarea,.eng-workspace select { box-sizing:border-box; border:1px solid var(--border); border-radius:8px; padding:10px; font:inherit; color:var(--text); background:var(--surface-raised); max-width:100%; }
.eng-workspace textarea { resize:vertical; width:100%; line-height:1.7; }
.eng-workspace button { cursor:pointer; }
.eng-workspace button:disabled { opacity:.5; cursor:not-allowed; }
.eng-columns { display:grid; grid-template-columns:minmax(260px,.7fr) minmax(400px,1.5fr); gap:18px; align-items:start; }
.eng-run { display:block; text-align:left; width:100%; border:1px solid var(--border); background:var(--surface-raised); border-radius:10px; padding:16px; margin:12px 0; color:var(--text); }
.eng-run.active { background:var(--dot-soft); border-color:var(--accent); color:var(--text); }
.eng-run span:first-child { display:grid; gap:6px; }
.eng-run p { line-height:1.6; margin:12px 0; display:-webkit-box; -webkit-line-clamp:3; -webkit-box-orient:vertical; overflow:hidden; }
.eng-run small,.eng-document small { color:var(--muted); }
.eng-badge { display:inline-block; background:var(--surface-raised); color:var(--text); border-radius:20px; padding:5px 10px; font-size:12px; margin:8px 0; }
.eng-badge.succeeded { background:#e7efe6; color:#365642; }
.eng-badge.failed,.eng-badge.needs_attention { background:#f6e7dd; color:#893b28; }
.eng-badge.running { background:#e9eaee; color:#464c59; }
.eng-prose { white-space:pre-wrap; line-height:1.85; overflow-wrap:anywhere; }
.eng-artifact { border-top:1px solid var(--border); padding:15px 0; }
.eng-workspace details { margin-top:16px; }
.eng-workspace summary { cursor:pointer; color:var(--accent); font-size:13px; }
.eng-workspace pre { white-space:pre-wrap; overflow-wrap:anywhere; font-size:12px; line-height:1.7; background:var(--surface-raised); color:var(--text); padding:12px; max-height:360px; overflow:auto; }
.eng-citation { border-left:3px solid var(--accent); padding-left:12px; margin:15px 0; }
.eng-citation small,.eng-workspace code { overflow-wrap:anywhere; font-size:11px; color:var(--muted); }
.eng-skill-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:18px; }
.eng-document { border:0; border-bottom:1px solid var(--border); background:var(--surface); color:var(--text); display:grid; gap:9px; padding:20px 12px; width:100%; text-align:left; }
.eng-document span { color:var(--muted); font-size:13px; }
.eng-notice { background:#e7efe6; color:#365642; padding:13px 16px; border-radius:10px; }
.eng-empty { color:var(--muted); min-height:200px; }
.eng-result>details { padding-top:12px; border-top:1px solid var(--border); }
@media(max-width:1100px) { .eng-columns { grid-template-columns:1fr; } .eng-metrics { grid-template-columns:repeat(2,1fr); } }
@media(max-width:700px) { .eng-skill-grid { grid-template-columns:1fr; } .eng-section { padding:16px; } }
</style>
