<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import {
  api, ApiError, exportAnalyses, type AnalysisDetail, type AnalysisSummary, type Anchor, type Commit, type DrawerFocus,
  type FileChange, type FlowComparison, type FlowStep, type MaintenanceNote, type RepoRefs, type RepoTopology, type ReviewRecord,
} from '../api'
import TopologyCanvas from './TopologyCanvas.vue'

const props = defineProps<{
  projectId: number
  canWrite: boolean
  currentUserId?: number
  memberCount?: number
  notes?: MaintenanceNote[]
  llmConfigured: boolean
  commits: Commit[]
  refsData?: RepoRefs | null
  canFetch?: boolean
  analyses: AnalysisSummary[]
  presetCompare?: { base: string; head: string; title: string; taskType?: 'commit_compare' | 'pull_request' } | null
  initialTaskId?: number | null
}>()

const emit = defineEmits<{
  inspect: [focus: DrawerFocus]
  openAnchor: [anchor: Anchor, revision: string]
  analysesChanged: []
  refsUpdated: [value: RepoRefs]
  notesChanged: []
  openArchitecture: [detail: AnalysisDetail]
  presetConsumed: []
  selectTask: [id: number | null]
}>()

const verdictLabel = { approved: '通过', attention: '需关注', needs_work: '需修改' }
const testLabel = { not_run: '未执行', passed: '测试通过', failed: '未通过', blocked: '受阻' }
const fileLabel = { added: '新增', modified: '修改', deleted: '删除', renamed: '重命名', untracked: '未跟踪' }
const commitHash = /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/i

const screen = ref<'list' | 'create' | 'detail'>('list')
const tab = ref<'impact' | 'files' | 'reviews'>('impact')
const current = ref<AnalysisDetail | null>(null)
const selectedId = ref<number | null>(null)
const loading = ref(false)
const saving = ref(false)
const fetching = ref(false)
const fetchNote = ref('')
const error = ref('')
const reviewing = ref(false)
const draftType = ref<'pull_request' | 'commit_compare'>('pull_request')
const converted = ref<number[]>([])
const expandedFile = ref('')
watch(() => props.notes, () => { converted.value = [] })
let requestVersion = 0
onBeforeUnmount(() => { requestVersion++ })

const form = reactive({ title: '', base_ref: '', head_ref: '', user_prompt: '' })
const reviewForm = reactive({
  verdict: 'approved' as ReviewRecord['verdict'],
  comment: '',
  test_status: 'not_run' as ReviewRecord['test_status'],
  test_notes: '',
})

const prs = computed(() => props.analyses.filter(item => item.task_type === 'pull_request'))
const historical = computed(() => props.analyses.filter(item => item.task_type !== 'pull_request'))
const isPr = computed(() => current.value?.task_type === 'pull_request')
const requiresPeer = computed(() => isPr.value && current.value?.created_by === props.currentUserId && (props.memberCount ?? 0) >= 2)
const canReview = computed(() => props.canWrite && !requiresPeer.value)
const branches = computed(() => props.refsData?.branches.filter(branch => branch.name !== 'WORKTREE') ?? [])
const remoteBranches = computed(() => props.refsData?.remote_branches ?? [])
const revisions = computed(() => new Map([
  ...branches.value.map(branch => [branch.name, branch.sha] as const),
  ...remoteBranches.value.map(branch => [branch.name, branch.sha] as const),
  ...props.commits.map(commit => [commit.sha, commit.sha] as const),
]))
const presetRevisions = ref<string[]>([])
const extraRevisions = computed(() => presetRevisions.value.filter(value => !revisions.value.has(value)))
const sameRevision = computed(() => Boolean(form.base_ref && form.head_ref &&
  (revisions.value.get(form.base_ref) ?? form.base_ref) === (revisions.value.get(form.head_ref) ?? form.head_ref)))
const canCreate = computed(() => props.canWrite &&
  Boolean(form.title.trim() && form.base_ref && form.head_ref) && !sameRevision.value)
const files = computed(() => current.value?.result.fileChanges ?? [])
const filesByPath = computed(() => new Map(files.value.map(file => [file.path, file])))
const architecture = computed(() => {
  const impact = current.value?.result.architectureImpact
  return Array.isArray(impact) ? impact : []
})
const impact = computed(() => {
  const result = current.value?.result
  const legacy = result?.architectureImpact
  return result?.impactTopology ?? (legacy && !Array.isArray(legacy) ? {
    changedL1: legacy.changedModules, affectedL1: legacy.affectedModules,
    changedL2: [], affectedL2: [], changedFiles: files.value.map(file => file.path),
  } : undefined)
})
const hasImpact = computed(() => Boolean(impact.value &&
  (impact.value.changedL1.length || impact.value.affectedL1.length || impact.value.changedL2.length || impact.value.affectedL2.length)))
const impactLevel = ref<'L1' | 'L2'>('L1')
const impactSelection = ref('')
const topologies = ref<RepoTopology[]>([])
watch([() => props.projectId, () => current.value?.head_sha, () => current.value?.base_sha, hasImpact],
  async ([project, head, base, visible], _, onCleanup) => {
    let active = true
    onCleanup(() => { active = false })
    topologies.value = []
    if (!visible || !head) return
    const snapshots = await Promise.all([...new Set([head, base].filter(Boolean))].map(revision =>
      api<RepoTopology>(`/projects/${project}/topology?revision=${encodeURIComponent(revision!)}`).catch(() => null)))
    if (active) topologies.value = snapshots.filter((snapshot): snapshot is RepoTopology => Boolean(snapshot))
  })

const impactGraph = computed(() => {
  const change = impact.value
  if (!change) return { nodes: [], edges: [] }
  const l1 = impactLevel.value === 'L1'
  const changed = new Set(l1 ? change.changedL1 : change.changedL2)
  const affected = new Set(l1 ? change.affectedL1 : change.affectedL2)
  const details = new Map<string, { title: string; description: string; paths: Set<string> }>()
  const edges = new Map<string, RepoTopology['l1']['edges'][number]>()
  for (const snapshot of topologies.value) {
    const graphs = l1 ? [snapshot.l1] : Object.values(snapshot.l2)
    for (const graph of graphs) {
      for (const edge of graph.edges) edges.set(JSON.stringify([edge.from, edge.to]), edge)
      for (const node of graph.nodes) {
        const item = details.get(node.id) ?? { title: node.title, description: node.description, paths: new Set<string>() }
        const paths = 'filePaths' in node ? node.filePaths : snapshot.l2[node.id]?.nodes.flatMap(sub => sub.filePaths) ?? []
        for (const path of paths) item.paths.add(path)
        details.set(node.id, item)
      }
    }
  }
  return {
    nodes: [...new Set([...changed, ...affected])].map(id => {
      const node = details.get(id)
      const related = files.value.filter(file => node?.paths.has(file.path) || Boolean(file.oldPath && node?.paths.has(file.oldPath)))
      return {
        id, title: node?.title || id, subtitle: node?.description || '', related,
        status: changed.has(id) ? 'changed' as const : 'affected' as const,
        metricsText: `${related.length} 个改动文件`,
      }
    }),
    edges: [...edges.values()].map(edge => ({ ...edge, label: `调用 ×${edge.weight}` })),
  }
})
const relatedFiles = computed(() => impactGraph.value.nodes.find(node => node.id === impactSelection.value)?.related ?? [])
const reviewFormValid = computed(() => Boolean(reviewForm.comment.trim()) &&
  (reviewForm.test_status === 'not_run' || Boolean(reviewForm.test_notes.trim())))

function stateLabel(item: AnalysisSummary) {
  return item.latest_verdict ? verdictLabel[item.latest_verdict] : '待审阅'
}

function dateLabel(time: number) {
  return new Date(time * 1000).toLocaleDateString('zh-CN')
}

function refLabel(revision: string) {
  return commitHash.test(revision) ? revision.slice(0, 7) : revision
}

const exportStart = ref('')
const exportEnd = ref('')

async function downloadExport() {
  error.value = ''
  try {
    const blob = await exportAnalyses(props.projectId, exportStart.value, exportEnd.value)
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = `impacttrace-reviews-${exportStart.value || 'all'}-${exportEnd.value || 'all'}.md`
    link.click()
    URL.revokeObjectURL(link.href)
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '导出失败，请重试。'
  }
}

function resetReview() {
  reviewing.value = false
  Object.assign(reviewForm, { verdict: 'approved', comment: '', test_status: 'not_run', test_notes: '' })
}

function navigate(next: typeof screen.value, id: number | null, notify = true) {
  requestVersion++
  screen.value = next
  selectedId.value = id
  current.value = null
  loading.value = false
  saving.value = false
  fetching.value = false
  fetchNote.value = ''
  error.value = ''
  resetReview()
  converted.value = []
  expandedFile.value = ''
  impactLevel.value = 'L1'; impactSelection.value = ''
  if (notify) emit('selectTask', id)
}

function startDraft(preset?: NonNullable<typeof props.presetCompare>) {
  if (!props.canWrite) return
  navigate('create', null)
  draftType.value = preset?.taskType ?? 'pull_request'
  if (draftType.value === 'commit_compare') {
    Object.assign(form, { base_ref: 'HEAD', head_ref: 'WORKTREE', title: preset?.title ?? '工作区变动预审', user_prompt: '' })
    return
  }
  const allowed = (value: string) => revisions.value.has(value) || commitHash.test(value)
  const base = preset && allowed(preset.base) ? preset.base : ''
  const head = preset && allowed(preset.head) ? preset.head : ''
  presetRevisions.value = Array.from(new Set([base, head].filter(Boolean)))
  Object.assign(form, { base_ref: base, head_ref: head, title: preset?.title ?? '', user_prompt: '' })
  fillDefaultBase()
}

async function fetchOrigin() {
  if (!props.canFetch || fetching.value) return
  const request = requestVersion
  fetching.value = true
  fetchNote.value = ''
  error.value = ''
  try {
    const result = await api<RepoRefs>(`/projects/${props.projectId}/git/fetch`, 'POST')
    if (request !== requestVersion) return
    emit('refsUpdated', result)
    const fetched = new Set(result.remote_branches?.map(branch => branch.name))
    if (remoteBranches.value.some(b => b.name === form.head_ref) && !fetched.has(form.head_ref)) form.head_ref = ''
    if (remoteBranches.value.some(b => b.name === form.base_ref) && !fetched.has(form.base_ref)) form.base_ref = ''
    fetchNote.value = `已读取 ${fetched.size} 个远端分支。`
  } catch (err) {
    if (request === requestVersion) error.value = err instanceof Error ? err.message : '同步远端分支失败'
  } finally {
    if (request === requestVersion) fetching.value = false
  }
}

function fillDefaultBase() {
  if (screen.value !== 'create' || form.base_ref) return
  if (props.canFetch && !form.head_ref) {
    const target = remoteBranches.value.find(branch => ['origin/main', 'origin/master'].includes(branch.name))
    if (target) { form.base_ref = target.name; return }
  }
  const head = form.head_ref || props.refsData?.current_branch
  const headSha = revisions.value.get(head ?? '') ?? head
  const candidates = branches.value.filter(branch => branch.name !== head && branch.sha !== headSha)
  form.base_ref = (candidates.find(branch => branch.name === 'main' || branch.name === 'master') ?? candidates[0])?.name || ''
}

watch(() => props.refsData, fillDefaultBase)

async function openAnalysis(taskId: number, notify = true) {
  navigate('detail', taskId, notify)
  const request = requestVersion
  tab.value = 'impact'
  loading.value = true
  try {
    const detail = await api<AnalysisDetail>(`/projects/${props.projectId}/analyses/${taskId}`)
    if (request === requestVersion) current.value = detail
  } catch (err) {
    if (request === requestVersion) error.value = err instanceof Error ? err.message : '读取失败'
  } finally {
    if (request === requestVersion) loading.value = false
  }
}

watch([() => props.projectId, () => props.initialTaskId], ([project, task], previous) => {
  if (previous?.[0] !== project || task !== selectedId.value) {
    if (task != null) void openAnalysis(task, false)
    else navigate('list', null, false)
  }
}, { immediate: true })

watch(() => props.presetCompare, preset => {
  if (!preset) return
  startDraft(preset)
  emit('presetConsumed')
}, { immediate: true })

async function createPr() {
  if (!canCreate.value || saving.value || fetching.value) return
  const request = requestVersion
  saving.value = true
  error.value = ''
  try {
    const created = await api<AnalysisDetail>(`/projects/${props.projectId}/analyses`, 'POST', {
      task_type: draftType.value,
      title: form.title.trim(),
      base_ref: form.base_ref,
      head_ref: form.head_ref,
      user_prompt: form.user_prompt.trim(),
    })
    if (request !== requestVersion) return
    navigate('detail', created.id)
    current.value = created
    tab.value = 'impact'
    emit('analysesChanged')
  } catch (err) {
    if (request === requestVersion) error.value = err instanceof Error ? err.message : '创建审阅任务失败。'
  } finally {
    if (request === requestVersion) saving.value = false
  }
}

async function explainWithAi() {
  if (!current.value || saving.value || !props.canWrite || !props.llmConfigured) return
  const request = requestVersion
  saving.value = true
  error.value = ''
  try {
    const updated = await api<AnalysisDetail>(`/projects/${props.projectId}/analyses/${current.value.id}/explain`, 'POST')
    if (request === requestVersion) { current.value = updated; converted.value = [] }
  } catch (err) {
    if (request === requestVersion) error.value = err instanceof Error ? err.message : 'AI 解读失败'
  } finally {
    if (request === requestVersion) saving.value = false
  }
}

async function submitReview() {
  const detail = current.value
  if (!detail || !canReview.value || !reviewFormValid.value || saving.value) return
  const request = requestVersion
  saving.value = true
  error.value = ''
  try {
    const record = await api<ReviewRecord>(`/projects/${props.projectId}/analyses/${detail.id}/reviews`, 'POST', {
      ...reviewForm,
      comment: reviewForm.comment.trim(),
      test_notes: reviewForm.test_status === 'not_run' ? '' : reviewForm.test_notes.trim(),
    })
    if (request !== requestVersion) return
    current.value = {
      ...detail,
      latest_verdict: record.verdict,
      review_count: detail.review_count + 1,
      reviews: [record, ...detail.reviews],
    }
    resetReview()
    emit('analysesChanged')
  } catch (err) {
    if (request === requestVersion) {
      error.value = err instanceof ApiError && err.status === 403 ? `无法签署。 ${err.message}`
        : err instanceof Error ? err.message : '提交审阅失败。'
    }
  } finally {
    if (request === requestVersion) saving.value = false
  }
}

function openSource(anchor: Anchor, side?: 'base' | 'head') {
  if (!current.value) return
  const revision = (side ?? anchor.revision) === 'base' ? current.value.base_sha : current.value.head_sha
  emit('openAnchor', anchor, revision)
}

function firstDiffLine(diff: string, side: 'base' | 'head') {
  const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/m.exec(diff)
  return Math.max(1, Number(hunk?.[side === 'base' ? 1 : 2] ?? 1))
}

function openFile(file: FileChange, side: 'base' | 'head' = file.status === 'deleted' ? 'base' : 'head') {
  const path = side === 'base' ? file.oldPath || file.path : file.path
  openSource({ path, line: firstDiffLine(file.diff, side), label: path }, side)
}

function inspectFlowStep(flow: FlowComparison, step: FlowStep, side: 'base' | 'head') {
  if (!current.value) return
  emit('inspect', {
    title: `${flow.plainTitle} · ${side === 'base' ? '旧版' : '新版'}步骤 ${step.stepNo}`,
    subtitle: step.what,
    howPlain: `${step.why}\n\n${step.howPlain}`,
    targetType: 'flow',
    targetKey: flow.path,
    revision: side === 'base' ? current.value.base_sha : current.value.head_sha,
    anchors: step.anchors,
    filePath: step.anchors[0]?.path || flow.path, taskId: current.value.id,
  })
}

function inspectTask() {
  if (!current.value) return
  emit('inspect', {
    title: current.value.title, subtitle: '审阅任务批注', howPlain: '',
    targetType: 'pr', targetKey: `task-${current.value.id}`, revision: current.value.head_sha, anchors: [], taskId: current.value.id,
  })
}

function inspectDiff(file: FileChange, side: 'base' | 'head' = file.status === 'deleted' ? 'base' : 'head', line?: number) {
  if (!current.value) return
  const path = side === 'base' ? file.oldPath || file.path : file.path
  emit('inspect', {
    title: line ? `${path} · 第 ${line} 行` : path, subtitle: '文件差异批注', howPlain: '',
    targetType: line ? 'line' : 'file', targetKey: line ? `${path}::${line}` : path,
    revision: side === 'base' ? current.value.base_sha : current.value.head_sha,
    anchors: file.binary ? [] : [{ path, line: line ?? firstDiffLine(file.diff, side), label: path }],
    filePath: path, lineNumber: line ?? 0, taskId: current.value.id,
  })
}

function diffRows(diff: string) {
  let base = 0, head = 0
  return diff.replace(/\r?\n$/, '').split('\n').map(text => {
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(text)
    if (hunk) {
      base = Number(hunk[1]); head = Number(hunk[2])
      return { text, kind: 'hunk' }
    }
    if (base && text.startsWith('-')) return { text, kind: 'del', side: 'base' as const, line: base++ }
    if (head && text.startsWith('+')) return { text, kind: 'add', side: 'head' as const, line: head++ }
    if (base && head && text.startsWith(' ')) {
      base++
      return { text, kind: '', side: 'head' as const, line: head++ }
    }
    return { text, kind: 'meta' }
  })
}

type Risk = AnalysisDetail['result']['plainSummary']['riskPoints'][number]
function riskAlreadyNoted(point: Risk, index: number) {
  const anchor = point.anchors[0]
  return converted.value.includes(index) || props.notes?.some(note => note.task_id === current.value?.id &&
    note.kind === 'issue' && note.title === point.title.slice(0, 200) &&
    (note.file_path || '') === (anchor?.path || '') && (note.line_number || 0) === (anchor?.line || 0))
}

async function noteRisk(point: Risk, index: number) {
  if (!props.canWrite || !current.value || saving.value || riskAlreadyNoted(point, index)) return
  const request = requestVersion
  const anchor = point.anchors[0]
  saving.value = true; error.value = ''
  try {
    await api(`/projects/${props.projectId}/notes`, 'POST', {
      kind: 'issue', target_type: anchor ? 'line' : 'symbol',
      target_key: anchor ? `${anchor.path}::${anchor.line}`.slice(0, 300) : `task-${current.value.id}`,
      target_label: point.title.slice(0, 200), title: point.title.slice(0, 200), content: (point.detail || point.title).slice(0, 4000),
      file_path: anchor?.path ?? '', line_number: anchor?.line ?? 0, task_id: current.value.id,
    })
    emit('notesChanged')
    if (request === requestVersion) converted.value.push(index)
  } catch (cause) {
    if (request === requestVersion) error.value = cause instanceof Error ? cause.message : '转换批注失败。'
  } finally {
    if (request === requestVersion) saving.value = false
  }
}
</script>

<template>
  <div class="pr-view">
    <div v-if="error" class="alert-bar err" role="alert">{{ error }}</div>

    <template v-if="screen === 'list'">
      <header class="row-between pr-heading">
        <h2>合并请求</h2>
        <button v-if="canWrite" type="button" class="btn btn-primary" @click="startDraft()">新建合并请求</button>
      </header>
      <section class="pr-export row-gap" aria-label="导出审阅记录">
        <span class="muted">导出审阅记录</span>
        <label>起始 <input v-model="exportStart" type="date" aria-label="导出起始日期" /></label>
        <label>结束 <input v-model="exportEnd" type="date" aria-label="导出结束日期" /></label>
        <button type="button" class="btn btn-sm" @click="downloadExport">导出 Markdown</button>
        <span class="muted">不填日期则导出全部</span>
      </section>
      <section class="pr-inbox" aria-label="合并请求列表">
        <div class="pr-inbox-heading row-gap">
          <strong>{{ prs.filter(item => item.latest_verdict !== 'approved').length }} 待处理</strong>
          <span class="muted">{{ prs.length }} 个合并请求</span>
        </div>
        <div v-if="!prs.length" class="empty-box">
          {{ canWrite ? '从已提交的分支或提交发起合并请求。' : '暂无合并请求' }}
        </div>
        <ul v-else class="pr-list">
          <li v-for="item in prs" :key="item.id">
            <button type="button" class="pr-list-item" @click="openAnalysis(item.id)">
              <div>
                <strong>{{ item.title }}</strong>
                <div class="pr-meta">
                  <span>#{{ item.id }}</span>
                  <code>{{ refLabel(item.head_ref) }}</code>
                  <span aria-label="合入">→</span>
                  <code>{{ refLabel(item.base_ref) }}</code>
                  <span>{{ dateLabel(item.created_at) }}</span>
                </div>
              </div>
              <span class="badge">{{ stateLabel(item) }}</span>
            </button>
          </li>
        </ul>
      </section>
      <details v-if="historical.length" class="pr-history">
        <summary>工作区预审与历史分析 · {{ historical.length }}</summary>
        <ul class="pr-list">
          <li v-for="item in historical" :key="item.id">
            <button type="button" class="pr-list-item" @click="openAnalysis(item.id)">
              <strong>{{ item.title }}</strong>
              <span class="muted">{{ item.task_type === 'ai_change' ? 'AI 任务记录' : '版本对比' }} · {{ dateLabel(item.created_at) }}</span>
            </button>
          </li>
        </ul>
      </details>
    </template>

    <template v-else-if="screen === 'create'">
      <button type="button" class="pr-back" :disabled="saving" @click="navigate('list', null)">← 返回合并请求</button>
      <header class="pr-heading">
        <h2>{{ draftType === 'pull_request' ? '发起合并请求' : '工作区变动预审' }}</h2>
        <p class="muted">选择要合入的分支或提交。工作区改动须先暂存并提交。</p>
        <div v-if="canFetch && draftType === 'pull_request'" class="row-gap">
          <button type="button" class="btn btn-sm" :disabled="saving || fetching" @click="fetchOrigin">{{ fetching ? '正在同步…' : '同步远端分支' }}</button>
          <span class="muted" role="status">{{ fetchNote || '已推送到 origin 的提交可以在这里同步。' }}</span>
        </div>
      </header>
      <form class="pr-form stack-md" @submit.prevent="createPr">
        <p v-if="draftType === 'commit_compare'" class="pr-meta">基准 <code>HEAD</code><span>→</span> 待审版本 <code>WORKTREE</code></p>
        <div v-else class="pr-form-refs">
          <label>
            合入目标
            <select v-model="form.base_ref" name="baseRef" required :disabled="saving">
              <option value="" disabled>选择基准分支或提交</option>
              <optgroup v-if="remoteBranches.length" label="远端分支">
                <option v-for="branch in remoteBranches" :key="branch.name" :value="branch.name">{{ branch.name }} · {{ branch.short_sha }}</option>
              </optgroup>
              <optgroup v-if="branches.length" label="分支">
                <option v-for="branch in branches" :key="branch.name" :value="branch.name">{{ branch.name }} · {{ branch.short_sha }}</option>
              </optgroup>
              <optgroup label="提交">
                <option v-for="commit in commits" :key="commit.sha" :value="commit.sha">{{ commit.short_sha }} · {{ commit.subject }}</option>
                <option v-for="revision in extraRevisions" :key="revision" :value="revision">{{ revision.slice(0, 12) }}</option>
              </optgroup>
            </select>
          </label>
          <label>
            待审代码
            <select v-model="form.head_ref" name="headRef" required :disabled="saving">
              <option value="" disabled>选择要提交审阅的分支或提交</option>
              <optgroup v-if="remoteBranches.length" label="远端分支">
                <option v-for="branch in remoteBranches" :key="branch.name" :value="branch.name">{{ branch.name }} · {{ branch.short_sha }}</option>
              </optgroup>
              <optgroup v-if="branches.length" label="分支">
                <option v-for="branch in branches" :key="branch.name" :value="branch.name">{{ branch.name }} · {{ branch.short_sha }}</option>
              </optgroup>
              <optgroup label="提交">
                <option v-for="commit in commits" :key="commit.sha" :value="commit.sha">{{ commit.short_sha }} · {{ commit.subject }}</option>
                <option v-for="revision in extraRevisions" :key="revision" :value="revision">{{ revision.slice(0, 12) }}</option>
              </optgroup>
            </select>
          </label>
        </div>
        <p v-if="sameRevision" class="muted">合入目标和待审代码指向同一个提交，请调整其中一项。</p>
        <label>
          标题
          <input v-model="form.title" name="analysisTitle" required maxlength="200" :disabled="saving" />
        </label>
        <label>
          变更说明（可选）
          <textarea v-model="form.user_prompt" name="userPrompt" rows="4" maxlength="4000" :disabled="saving" placeholder="为什么改动？审阅时需要关注什么？"></textarea>
        </label>
        <div class="pr-form-actions">
          <button type="submit" class="btn btn-primary" :disabled="saving || fetching || !canCreate">{{ saving ? '正在分析…' : draftType === 'pull_request' ? '创建合并请求' : '开始工作区预审' }}</button>
        </div>
      </form>
    </template>

    <template v-else>
      <button type="button" class="pr-back" :disabled="saving" @click="navigate('list', null)">← 返回合并请求</button>
      <p v-if="loading" class="muted" role="status">正在加载…</p>
      <button v-if="!loading && !current && selectedId != null" type="button" class="btn btn-sm" @click="openAnalysis(selectedId)">重新加载</button>
      <template v-if="current">
        <header class="pr-heading pr-detail-heading">
          <h2>{{ current.title }} <span class="muted">#{{ current.id }}</span></h2>
          <div class="pr-meta">
            <span class="badge">{{ isPr ? stateLabel(current) : current.head_ref === 'WORKTREE' ? '工作区预审' : '历史版本分析' }}</span>
            <code :title="isPr ? current.head_sha : current.base_sha">{{ refLabel(isPr ? current.head_ref : current.base_ref) }}</code>
            <span>→</span>
            <code :title="isPr ? current.base_tip_sha || current.base_sha : current.head_sha">{{ refLabel(isPr ? current.base_ref : current.head_ref) }}</code>
            <span>{{ dateLabel(current.created_at) }}</span>
          </div>
          <p v-if="current.user_prompt" class="pr-description">{{ current.user_prompt }}</p>
        </header>
        <nav class="pr-tabs" aria-label="变更详情">
          <button type="button" :aria-pressed="tab === 'impact'" @click="tab = 'impact'">架构影响</button>
          <button type="button" :aria-pressed="tab === 'files'" @click="tab = 'files'">文件差异 <span>{{ files.length }}</span></button>
          <button type="button" :aria-pressed="tab === 'reviews'" @click="tab = 'reviews'">审阅记录 <span>{{ current.reviews.length }}</span></button>
          <button type="button" class="btn btn-sm" @click="inspectTask">任务批注</button>
          <button v-if="canReview" type="button" class="btn btn-primary btn-sm pr-review-action" @click="tab = 'reviews'; reviewing = true">审阅签署</button>
        </nav>
        <p v-if="requiresPeer" class="alert-bar">多人协作仓库需由其他协作者审阅签署</p>

        <section v-if="tab === 'impact'" class="pr-section stack-md">
          <div class="row-between">
            <h3>{{ current.result.plainSummary.headline }}</h3>
            <button v-if="isPr" type="button" class="btn btn-sm" @click="emit('openArchitecture', current)">在整体架构中查看</button>
          </div>
          <p>{{ current.result.plainSummary.beforeVsAfter }}</p>
          <p v-if="current.status === 'partial' || current.result.diagnostics.parseErrorFiles" class="muted">
            部分文件无法纳入静态分析，请结合文件差异核对影响。
          </p>
          <section v-if="hasImpact" class="stack-sm" aria-label="变更影响拓扑">
            <div class="row-between">
              <h4>变更影响拓扑</h4>
              <div class="row-gap">
                <button type="button" class="btn btn-sm" :aria-pressed="impactLevel === 'L1'" @click="impactLevel = 'L1'; impactSelection = ''">模块层级 L1</button>
                <button type="button" class="btn btn-sm" :aria-pressed="impactLevel === 'L2'" @click="impactLevel = 'L2'; impactSelection = ''">子域层级 L2</button>
              </div>
            </div>
            <TopologyCanvas :nodes="impactGraph.nodes" :edges="impactGraph.edges" :selected-id="impactSelection" @select="impactSelection = $event" />
            <div v-if="impactSelection" class="row-gap">
              <strong>关联改动文件</strong>
              <button v-for="file in relatedFiles" :key="file.path" type="button" class="code-chip"
                @click="tab = 'files'; expandedFile = file.path">{{ file.path }}</button>
              <span v-if="!relatedFiles.length" class="muted">当前节点无对应的文件差异。</span>
            </div>
          </section>
          <div v-if="architecture.length" class="pr-module-list">
            <article v-for="module in architecture" :key="module.moduleId" class="pr-module">
              <h4>{{ module.title }}</h4>
              <div v-if="module.files.length" class="row-gap">
                <template v-for="path in module.files" :key="path">
                  <button v-if="filesByPath.has(path) && !filesByPath.get(path)?.binary" type="button" class="code-chip" @click="openFile(filesByPath.get(path)!)">
                    {{ path }}<span v-if="filesByPath.get(path)?.status === 'deleted'"> · 旧版</span>
                  </button>
                  <code v-else>{{ path }}</code>
                </template>
              </div>
              <div v-if="module.callers.length" class="pr-callers">
                <p class="muted">静态分析找到的调用候选</p>
                <div v-for="caller in module.callers" :key="caller.id" class="pr-caller">
                  <strong>{{ caller.plainName }}</strong>
                  <span class="muted">{{ caller.chain }}</span>
                  <button type="button" class="code-chip" @click="openSource(caller.anchor)">
                    {{ caller.anchor.path }}:{{ caller.anchor.line }} · {{ caller.anchor.revision === 'base' ? '旧版' : '新版' }}
                  </button>
                </div>
              </div>
            </article>
          </div>
          <p v-else-if="isPr && !hasImpact" class="muted">静态分析未识别到可归入架构的模块变更，可在「文件差异」中查看改动。</p>
          <div v-if="!architecture.length && current.result.impactRadius.length" class="pr-callers">
            <h4>静态分析找到的调用候选</h4>
            <div v-for="caller in current.result.impactRadius" :key="caller.id" class="pr-caller">
              <strong>{{ caller.plainName }}</strong>
              <span class="muted">{{ caller.chain }}</span>
              <button type="button" class="code-chip" @click="openSource(caller.anchor)">
                {{ caller.anchor.path }}:{{ caller.anchor.line }} · {{ caller.anchor.revision === 'base' ? '旧版' : '新版' }}
              </button>
            </div>
          </div>
          <details v-if="current.result.flowComparisons.length" class="pr-history">
            <summary>流程前后对照 · {{ current.result.flowComparisons.length }}</summary>
            <article v-for="flow in current.result.flowComparisons" :key="flow.id" class="pr-module">
              <h4>{{ flow.plainTitle }}</h4>
              <div class="pr-form-refs">
                <div>
                  <strong>旧版</strong>
                  <button v-for="step in flow.beforeSteps" :key="step.stepNo" type="button" class="pr-step" @click="inspectFlowStep(flow, step, 'base')">
                    <span v-if="step.changeTag === 'deleted' || step.changeTag === 'modified'" class="badge badge-red">{{ step.changeTag === 'deleted' ? '移除' : '修改前' }}</span>
                    {{ step.what }}
                  </button>
                </div>
                <div>
                  <strong>新版</strong>
                  <button v-for="step in flow.afterSteps" :key="step.stepNo" type="button" class="pr-step" @click="inspectFlowStep(flow, step, 'head')">
                    <span v-if="step.changeTag === 'added' || step.changeTag === 'modified'" class="badge" :class="step.changeTag === 'added' ? 'badge-green' : 'badge-amber'">{{ step.changeTag === 'added' ? '新增' : '修改后' }}</span>
                    {{ step.what }}
                  </button>
                </div>
              </div>
            </article>
          </details>
          <div v-if="current.result.plainSummary.riskPoints.length" class="stack-sm">
            <h4>预审核对清单</h4>
            <ul class="pr-risks">
              <li v-for="(point, index) in current.result.plainSummary.riskPoints" :key="index">
                <strong>{{ point.title }}</strong>
                <p>{{ point.detail }}</p>
                <div class="row-gap">
                  <button
                    v-for="anchor in point.anchors" :key="anchor.path + ':' + anchor.line" type="button" class="code-chip"
                    @click="openSource(anchor, anchor.revision ?? (filesByPath.get(anchor.path)?.status === 'deleted' ? 'base' : 'head'))"
                  >{{ anchor.path }}:{{ anchor.line }}</button>
                  <button v-if="canWrite" type="button" class="btn btn-sm" :disabled="saving || riskAlreadyNoted(point, index)"
                    @click="noteRisk(point, index)">{{ riskAlreadyNoted(point, index) ? '已转为问题批注' : '转为问题批注' }}</button>
                </div>
              </li>
            </ul>
          </div>
          <div v-if="files.length && canWrite">
            <button v-if="llmConfigured" type="button" class="btn btn-sm" :disabled="saving" @click="explainWithAi">AI 深度解读</button>
            <p v-else class="muted">请联系系统管理员配置 AI</p>
          </div>
        </section>

        <section v-else-if="tab === 'files'" class="pr-section stack-md">
          <p class="pr-meta">
            <span>{{ isPr ? '共同祖先' : '基准' }} <code :title="current.base_sha">{{ current.base_sha.slice(0, 7) }}</code></span>
            <span>→</span>
            <span>待审版本 <code :title="current.head_sha">{{ current.head_sha === 'WORKTREE' ? 'WORKTREE' : current.head_sha.slice(0, 7) }}</code></span>
          </p>
          <p v-if="!files.length" class="muted">此版本没有可显示的文件差异。</p>
          <details v-for="file in files" :key="file.path" class="pr-diff" :open="expandedFile === file.path">
            <summary>
              <span class="pr-file-path"><span v-if="file.oldPath && file.oldPath !== file.path">{{ file.oldPath }} → </span>{{ file.path }}</span>
              <span class="badge">{{ fileLabel[file.status] }}</span>
              <span class="pr-additions">+{{ file.additions }}</span>
              <span class="pr-deletions">−{{ file.deletions }}</span>
            </summary>
            <div class="pr-diff-tools">
              <button v-if="!file.binary && file.status !== 'added' && file.status !== 'untracked'" type="button" class="btn btn-sm" @click="openFile(file, 'base')">查看旧版源码</button>
              <button v-if="!file.binary && file.status !== 'deleted'" type="button" class="btn btn-sm" @click="openFile(file, 'head')">查看新版源码</button>
              <button type="button" class="btn btn-sm" @click="inspectDiff(file)">{{ canWrite ? '批注此文件' : '查看文件批注' }}</button>
              <span v-if="file.binary" class="muted">二进制文件</span>
              <span v-else-if="file.diffTruncated" class="muted">差异过长，仅显示部分内容。</span>
              <span v-else-if="!file.diff" class="muted">没有可显示的文本差异。</span>
            </div>
            <div v-if="file.diff" class="pr-diff-scroll">
              <div v-for="(row, index) in diffRows(file.diff)" :key="index" class="diff-line" :class="row.kind">
                <button v-if="canWrite && row.line" type="button" class="line-add" :aria-label="`标注${row.side === 'base' ? '旧版' : '新版'}第 ${row.line} 行`"
                  @click="inspectDiff(file, row.side, row.line)">+</button>{{ row.text }}
              </div>
            </div>
          </details>
        </section>

        <section v-else class="pr-section stack-md">
          <form v-if="canReview && reviewing" class="pr-form stack-md" @submit.prevent="submitReview">
            <div class="pr-form-refs">
              <label>
                审阅结论
                <select v-model="reviewForm.verdict" name="reviewVerdict" :disabled="saving">
                  <option v-for="(label, verdict) in verdictLabel" :key="verdict" :value="verdict">{{ label }}</option>
                </select>
              </label>
              <label>
                测试结果
                <select v-model="reviewForm.test_status" name="testStatus" :disabled="saving">
                  <option v-for="(label, status) in testLabel" :key="status" :value="status">{{ label }}</option>
                </select>
              </label>
            </div>
            <label>
              审阅意见
              <textarea v-model="reviewForm.comment" name="reviewComment" rows="3" maxlength="4000" required :disabled="saving"></textarea>
            </label>
            <label v-if="reviewForm.test_status !== 'not_run'">
              测试说明
              <input v-model="reviewForm.test_notes" name="testNotes" maxlength="4000" required :disabled="saving" placeholder="命令或验证结果" />
            </label>
            <div class="pr-form-actions row-gap">
              <button type="button" class="btn" :disabled="saving" @click="resetReview">取消</button>
              <button type="submit" class="btn btn-primary" :disabled="saving || !reviewFormValid">{{ saving ? '正在提交…' : '提交审阅' }}</button>
            </div>
          </form>
          <p v-if="!current.reviews.length" class="muted">暂无审阅记录</p>
          <article v-for="review in current.reviews" :key="review.id" class="pr-review">
            <div class="row-gap">
              <strong>{{ review.author_username }}</strong>
              <span class="badge">{{ verdictLabel[review.verdict] }}</span>
              <span class="badge">{{ testLabel[review.test_status] }}</span>
              <small class="muted">{{ dateLabel(review.created_at) }}</small>
            </div>
            <p class="pr-description">{{ review.comment }}</p>
            <p v-if="review.test_notes" class="pr-description muted">{{ review.test_notes }}</p>
          </article>
        </section>
      </template>
    </template>
  </div>
</template>

<style scoped>
.pr-view { display: grid; gap: 16px; align-content: start; min-width: 0; }
.pr-view h2, .pr-view h3, .pr-view h4, .pr-view p { margin: 0; }
.pr-heading h2 { font-size: 1.6rem; overflow-wrap: anywhere; }
.pr-heading p { margin-top: 8px; }
.pr-detail-heading { display: grid; gap: 8px; }
.pr-heading h2 .muted { font-weight: 400; }
.pr-export { padding: 10px 0; border-top: 1px solid var(--border); border-bottom: 1px solid var(--border); font-size: 13px; }
.pr-export label { display: inline-flex; align-items: center; gap: 6px; }
.pr-export input[type="date"] { width: auto; padding: 3px 6px; font-size: 12px; }
.pr-inbox { border: 1px solid var(--border); border-radius: 7px; overflow: hidden; }
.pr-inbox-heading { padding: 12px 16px; background: var(--subtle); border-bottom: 1px solid var(--border); }
.pr-list { padding: 0; margin: 0; list-style: none; }
.pr-list li + li { border-top: 1px solid var(--border-soft); }
.pr-list-item { display: flex; align-items: center; justify-content: space-between; gap: 12px; width: 100%; padding: 11px 16px; border: 0; background: var(--surface); font: inherit; text-align: left; cursor: pointer; overflow-wrap: anywhere; }
.pr-list-item:hover { background: var(--subtle); }
.pr-list-item:hover strong { color: var(--accent); }
.pr-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 9px; color: var(--muted); font-size: .85rem; }
.pr-meta code { background: var(--blue-bg); color: var(--blue-fg); border-radius: 4px; padding: 1px 6px; overflow-wrap: anywhere; }
.pr-history { padding: 10px 0; border-top: 1px solid var(--border-soft); }
.pr-history > summary { color: var(--muted); cursor: pointer; }
.pr-history > ul { margin-top: 8px; }
.pr-history .pr-list-item { padding-inline: 10px; }
.pr-back { width: fit-content; padding: 0; border: 0; background: none; color: var(--accent); font: inherit; cursor: pointer; }
.pr-back:disabled { color: var(--muted); cursor: wait; }
.pr-form { width: min(100%, 760px); }
.pr-form-refs { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.pr-form label { display: grid; gap: 5px; }
.pr-form :is(input, textarea, select) { width: 100%; }
.pr-form textarea { resize: vertical; }
.pr-form-actions { display: flex; justify-content: end; }
.pr-tabs { display: flex; flex-wrap: wrap; align-items: center; column-gap: 12px; border-bottom: 1px solid var(--border); }
.pr-tabs > button:not(.btn) { padding: 9px 8px; border: 0; border-bottom: 2px solid transparent; background: none; color: var(--muted); font: inherit; cursor: pointer; }
.pr-tabs > button[aria-pressed="true"] { border-bottom-color: var(--accent); color: var(--primary); font-weight: 600; }
.pr-tabs > button > span { font-size: .85em; margin-inline-start: 3px; }
.pr-review-action { margin-inline-start: auto; }
.pr-section { min-width: 0; }
.pr-description { white-space: pre-wrap; overflow-wrap: anywhere; }
.pr-module-list, .pr-review { border-top: 1px solid var(--border-soft); }
.pr-module, .pr-review { display: grid; gap: 8px; padding: 12px 0; }
.pr-module + .pr-module { border-top: 1px solid var(--border-soft); }
.pr-step { display: block; border: 0; background: none; color: var(--accent); font: inherit; padding: 5px 0; text-align: left; cursor: pointer; }
.pr-callers { padding-left: 12px; border-left: 2px solid var(--border); }
.pr-caller { display: flex; flex-wrap: wrap; gap: 4px 9px; align-items: baseline; padding: 6px 0; overflow-wrap: anywhere; }
.pr-risks { display: grid; gap: 8px; list-style: none; padding: 0; margin: 0; }
.pr-risks li { display: grid; gap: 5px; padding: 10px 12px; background: var(--surface); border: 1px solid var(--border); border-radius: 8px; }
.pr-view .code-chip { max-width: 100%; overflow-wrap: anywhere; text-align: left; }
.pr-diff { border: 1px solid var(--border); border-radius: 6px; overflow: hidden; }
.pr-diff > summary { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; padding: 8px 12px; background: var(--subtle); cursor: pointer; }
.pr-diff > summary::before { content: '▸'; }
.pr-diff[open] > summary::before { content: '▾'; }
.pr-file-path { flex: 1 1 60%; overflow-wrap: anywhere; font: .88rem var(--mono); }
.pr-additions { color: var(--green-fg); }
.pr-deletions { color: var(--red-fg); }
.pr-diff-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; padding: 8px 12px; border-top: 1px solid var(--border); }
.pr-diff-tools:empty { display: none; }
.pr-diff-scroll { max-height: 480px; overflow: auto; border-top: 1px solid var(--border); font: 12px/1.55 var(--mono); }
.pr-diff-scroll .diff-line { min-width: max-content; }
@media (max-width: 600px) {
  .pr-form-refs { grid-template-columns: 1fr; }
  .pr-review-action { margin-inline-start: 0; }
}
</style>
