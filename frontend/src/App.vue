<script setup>
import { ref, computed, onMounted, nextTick } from 'vue'
import axios from 'axios'

const API_BASE = 'http://127.0.0.1:8000'
const api = axios.create({ baseURL: API_BASE })

// 岗位列表
const jobs = ref([])
const total = ref(0)
const page = ref(1)
const keyword = ref('')
const onlyReal = ref(true)
const loading = ref(false)
const statusFilter = ref('')
const lowQualityMode = ref(false)
const STATUS_OPTIONS = ['新推荐', '已投递', '笔试', '一面', '二面', '三面', '被拒', 'Offer']

function switchStatus(s) {
  statusFilter.value = s
  lowQualityMode.value = false
  page.value = 1
  loadJobs()
}

function switchLowQuality() {
  lowQualityMode.value = true
  statusFilter.value = ''
  page.value = 1
  loadJobs()
}

// 注意：模板里多语句内联事件必须写 loadJobs()，否则只会取函数引用而不调用
function searchNow() {
  page.value = 1
  loadJobs()
}

function toggleReal() {
  page.value = 1
  loadJobs()
}

function gotoPage(p) {
  if (p < 1) return
  page.value = p
  loadJobs()
}

// 画像
const profileText = ref('')
const profile = ref(null)
const generating = ref(false)
const showProfile = ref(false)
const resumeFile = ref(null)

function onResumePick(e) {
  resumeFile.value = e.target.files && e.target.files[0]
}

// 详情浮层
const selectedJob = ref(null)
const advice = ref('')
const adviceJson = ref(null)
const loadingAdvice = ref(false)
const detailVisible = ref(false)
const detailLoading = ref(false)

async function loadJobs() {
  loading.value = true
  try {
    const params = { keyword: keyword.value, page: page.value }
    if (onlyReal.value) params.real = 1
    if (lowQualityMode.value) params.low_quality = 1
    else if (statusFilter.value) params.status = statusFilter.value
    const res = await api.get('/api/jobs', { params })
    jobs.value = res.data.items
    total.value = res.data.total
  } catch (e) {
    alert('加载岗位失败: ' + e.message)
  } finally {
    loading.value = false
  }
}

async function loadProfile() {
  try {
    const res = await api.get('/api/profile')
    profile.value = res.data
  } catch (e) { console.error(e) }
}

async function generateProfile() {
  if (!profileText.value.trim() && !resumeFile.value) return
  generating.value = true
  try {
    if (resumeFile.value) {
      // 走简历上传接口
      const fd = new FormData()
      fd.append('file', resumeFile.value)
      fd.append('text', profileText.value)
      await api.post('/api/profile/generate/upload', fd, {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
    } else {
      // 纯文本描述
      const fd = new FormData()
      fd.append('text', profileText.value)
      await api.post('/api/profile/generate', fd, {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
    }
    resumeFile.value = null
    await loadProfile()
    alert('画像已生成！')
  } catch (e) { alert('生成失败: ' + e.message) }
  finally { generating.value = false }
}

async function openDetail(job) {
  selectedJob.value = job
  advice.value = ''
  adviceJson.value = null
  detailVisible.value = true
  detailLoading.value = true
  // 列表里不含 JD / 匹配评语 / 投递时间，点开时拉一次详情
  try {
    const res = await api.get(`/api/jobs/${job.id}`)
    // 防止快速切换岗位时旧请求覆盖新弹窗
    if (!res.data.error && selectedJob.value && selectedJob.value.id === job.id) {
      selectedJob.value = { ...job, ...res.data }
    }
  } catch (e) { console.error(e) }
  finally { detailLoading.value = false }
}

function parseAdviceJson(text) {
  if (!text) return null
  let s = String(text).trim()
  // 去掉可能被包在 ```json ... ``` 里的情况
  const fence = s.match(/^```(?:json)?\s*([\s\S]*?)\s*```$/i)
  if (fence) s = fence[1].trim()
  try {
    const obj = JSON.parse(s)
    return obj && typeof obj === 'object' ? obj : null
  } catch (e) {
    return null
  }
}

async function genAdvice() {
  if (!selectedJob.value) return
  loadingAdvice.value = true
  try {
    const res = await api.post(`/api/jobs/${selectedJob.value.id}/interview-advice`)
    advice.value = res.data.advice
    adviceJson.value = parseAdviceJson(res.data.advice)
  } catch (e) { alert('生成建议失败: ' + e.message) }
  finally { loadingAdvice.value = false }
}

async function updateStatus(job, status) {
  try {
    await api.post(`/api/jobs/${job.id}/status`, { status })
    job.status = status
    if (selectedJob.value && selectedJob.value.id === job.id) {
      selectedJob.value.status = status
      if (status === '已投递' && !selectedJob.value.applied_at) {
        selectedJob.value.applied_at = new Date().toISOString()
      }
    }
    // 当前在某个状态筛选页签下，状态变了就刷新列表（该行应移出当前页签）
    if (statusFilter.value && statusFilter.value !== status) {
      loadJobs()
    }
  } catch (e) { alert('更新失败: ' + e.message) }
}

// ── 岗位 JD 清洗与结构化渲染（类似 Boss 直聘的职位描述排版）──
const JD_HEADINGS = [
  '岗位职责', '工作职责', '职位描述', '职位详情', '职位要求', '任职要求', '岗位要求',
  '任职资格', '工作内容', '岗位介绍', '加分项', '优先条件', '福利待遇', '薪资福利', '公司介绍', '关于我们',
]
const JD_NOISE = new Set(['校园招聘', '首页', '职位列表', '登录', '分享', '申请职位', '热招职位', '职位详情', '返回', '社会招聘'])
const JD_FOOTER = new Set(['职位信息', '最新职位', '友情链接', '社会招聘'])

function normalizeHeading(line) {
  return String(line || '')
    .replace(/^[【\[]+|[】\]]+$/g, '')
    .replace(/[:：]\s*$/, '')
    .trim()
}

function buildJdBlocks(raw) {
  if (!raw) return []
  const text = String(raw)
    .replace(/\r\n?/g, '\n')
    .replace(/[\u00a0\u3000]/g, ' ')
    .replace(/[ \t]+/g, ' ')
  let lines = text.split('\n').map(s => s.trim()).filter(Boolean)
  if (!lines.length) return []

  // T1/T2 提取的简短摘要：直接按段落展示
  if (text.trim().length < 80 && lines.length <= 2) {
    return [{ type: 'para', text: lines.join(' ') }]
  }

  const isNoise = (s) => {
    if (JD_NOISE.has(s)) return true
    if (/^首页\s*[\/>〉]/.test(s)) return true
    if (/^发布于\s*\d{4}[-/.]\d{1,2}[-/.]\d{1,2}/.test(s)) return true
    if (/^(全职|实习|兼职)\s*[|｜]/.test(s)) return true
    if (['职位名称', '薪资范围', '职位性质', '职能类型', '所属部门', '工作地点', '发布日期'].includes(s)) return true
    return false
  }

  // 1) 正文起点：优先「职位描述」之后，否则从第一个职责/要求类标题开始
  let start = -1
  for (let i = 0; i < lines.length; i++) {
    if (normalizeHeading(lines[i]) === '职位描述') { start = i + 1; break }
  }
  if (start === -1) {
    for (let i = 0; i < lines.length; i++) {
      if (JD_HEADINGS.includes(normalizeHeading(lines[i]))) { start = i; break }
    }
  }
  if (start === -1) start = 0

  // 2) 正文终点：Moka 页面底部的「职位信息 / 最新职位 / 备案号」等
  let end = lines.length
  for (let i = start; i < lines.length; i++) {
    if (JD_FOOTER.has(normalizeHeading(lines[i]))) { end = i; break }
    if (/ICP备|公网安备/.test(lines[i])) { end = i; break }
  }
  lines = lines.slice(start, end)

  // 3) 逐行转 block（标题 / 编号条目 / 段落），丢弃噪音与连续重复行
  const blocks = []
  let prev = ''
  for (const line of lines) {
    if (line === prev) continue
    if (isNoise(line)) { prev = line; continue }
    if (/^[-=_—·\s]{3,}$/.test(line)) continue

    const h = normalizeHeading(line)
    if (JD_HEADINGS.includes(h)) {
      blocks.push({ type: 'heading', text: h })
      prev = line
      continue
    }
    const m = line.match(/^(\d{1,2})\s*[、.．)）]\s*(.+)$/) || line.match(/^[（(](\d{1,2})[)）]\s*(.+)$/)
    if (m) {
      blocks.push({ type: 'item', num: m[1], text: m[2].replace(/^[-–—\s]+/, '') })
      prev = line
      continue
    }
    const bm = line.match(/^[•·●○■□▪▫\-–—*]\s*(.+)$/)
    if (bm) {
      blocks.push({ type: 'item', num: '•', text: bm[1] })
      prev = line
      continue
    }
    blocks.push({ type: 'para', text: line })
    prev = line
  }
  return blocks
}

const jdBlocks = computed(() => buildJdBlocks(selectedJob.value?.jd || ''))

// 地点列表过长（如「郑州市,开封市,洛阳市,...」几十个城市）时压缩展示，避免撑爆列表行
function shortLoc(loc) {
  if (!loc) return ''
  const text = String(loc).trim()
  if (text.length <= 24) return text
  const parts = text.split(/[,，、/|]+/).map(s => s.trim()).filter(Boolean)
  if (parts.length <= 2) return text
  return `${parts.slice(0, 2).join('/')} 等${parts.length}地`
}

// 聊天消息轻量 Markdown 渲染（先转义 HTML 再替换，避免 XSS）
function escapeHtml(s) {
  return String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
}

function formatChat(text) {
  let s = escapeHtml(text || '')
  s = s.replace(/```[\s\S]*?```/g, m => m.replace(/```\w*\n?/g, ''))
  s = s.replace(/`([^`\n]+)`/g, '<code>$1</code>')
  s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>')
  s = s.replace(/^#{1,6}\s+(.+)$/gm, '<strong>$1</strong>')
  s = s.replace(/^\s*[-*]\s+/gm, '• ')
  return s
}

// 聊天智能体（求职管家）
const WELCOME_MSG = '你好！我是你的求职管家 🗂️\n可以问我：80分以上还没投的岗位有哪些？帮我统计投递进度、这周哪些岗位截止。\n也可以让我改投递状态（我会先向你确认再执行）。\n会话会自动保存，右上角可切换历史对话。'
const chatOpen = ref(true)
const chatMessages = ref([{ role: 'assistant', content: WELCOME_MSG }])
const chatInput = ref('')
const chatSending = ref(false)
const chatSessionId = ref('')
const chatSessions = ref([])
const chatBody = ref(null)
const CHAT_SUGGESTIONS = [
  '80分以上还没投的岗位有哪些？',
  '帮我统计一下投递进度',
  '这周有哪些岗位截止？',
  '帮我准备 id=14579 的面试',
]
const TOOL_LABELS = {
  query_jobs: '查询岗位',
  job_stats: '统计投递进度',
  list_deadlines: '查询近期截止岗位',
  update_job_status: '更新投递状态',
  get_interview_advice: '生成面试准备建议',
  save_interview_note: '保存面试记录',
  get_interview_notes: '查询面试记录',
  update_profile: '更新我的画像',
  remember: '写入长期记忆',
  list_memories: '读取长期记忆',
  read_profile: '读取我的画像',
  get_job_detail: '读取岗位详情',
  search_web: '搜索网络资料',
}
function toolLabel(name) {
  return TOOL_LABELS[name] || name
}

function applyChatStep(assistant, ev) {
  if (!Array.isArray(assistant.steps)) assistant.steps = []
  const name = ev.name || ''
  if (ev.stage === 'start') {
    const running = assistant.steps.find(s => s.name === name && s.stage === 'running')
    if (running) return
    assistant.steps.push({ name, label: toolLabel(name), stage: 'running' })
  } else {
    let target = null
    for (let i = assistant.steps.length - 1; i >= 0; i--) {
      if (assistant.steps[i].name === name && assistant.steps[i].stage === 'running') {
        target = assistant.steps[i]
        break
      }
    }
    if (target) target.stage = ev.stage === 'error' ? 'error' : 'done'
    else assistant.steps.push({ name, label: toolLabel(name), stage: ev.stage === 'error' ? 'error' : 'done' })
  }
}

function refreshAfterChatTools(tools) {
  const usedTools = tools || []
  if (usedTools.includes('update_job_status') || usedTools.includes('save_interview_note')) {
    loadJobs()
  }
  if (usedTools.includes('update_profile')) {
    loadProfile()
  }
}

async function scrollChatToBottom() {
  await nextTick()
  if (chatBody.value) chatBody.value.scrollTop = chatBody.value.scrollHeight
}

async function loadChatSessions(restoreLatest = false) {
  try {
    const res = await api.get('/api/chat/sessions')
    chatSessions.value = res.data.sessions || []
    // 首次打开页面时，自动恢复最近一次会话的历史记录
    if (restoreLatest && chatSessions.value.length && !chatSessionId.value) {
      await switchSession(chatSessions.value[0].id)
    }
  } catch (e) { console.error(e) }
}

async function switchSession(id) {
  if (!id) return
  chatSessionId.value = id
  try {
    const res = await api.get(`/api/chat/sessions/${id}/messages`)
    const msgs = (res.data.messages || []).map(m => ({
      role: m.role, content: m.content, tools: m.tools || [],
    }))
    chatMessages.value = msgs.length ? msgs : [{ role: 'assistant', content: WELCOME_MSG }]
    scrollChatToBottom()
  } catch (e) { console.error(e) }
}

async function newChat() {
  try {
    const res = await api.post('/api/chat/sessions')
    chatSessionId.value = res.data.id
    chatSessions.value.unshift({ ...res.data, message_count: 0 })
    chatMessages.value = [{ role: 'assistant', content: WELCOME_MSG }]
    chatInput.value = ''
  } catch (e) { alert('新建会话失败: ' + e.message) }
}

async function sendChat(text) {
  const msg = (text || '').trim()
  if (!msg || chatSending.value) return
  chatMessages.value.push({ role: 'user', content: msg })
  chatMessages.value.push({ role: 'assistant', content: '', tools: [], steps: [], streaming: true })
  const assistant = chatMessages.value[chatMessages.value.length - 1]
  chatInput.value = ''
  chatSending.value = true
  scrollChatToBottom()
  try {
    const res = await fetch(`${API_BASE}/api/chat/stream`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: msg, session_id: chatSessionId.value }),
    })
    if (!res.ok || !res.body) {
      throw new Error(`HTTP ${res.status}`)
    }
    const reader = res.body.getReader()
    const decoder = new TextDecoder('utf-8')
    let buf = ''
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      buf += decoder.decode(value, { stream: true })
      let idx
      while ((idx = buf.indexOf('\n\n')) !== -1) {
        const frame = buf.slice(0, idx)
        buf = buf.slice(idx + 2)
        for (const line of frame.split('\n')) {
          if (!line.startsWith('data:')) continue
          const payload = line.slice(5).trim()
          if (!payload) continue
          let ev
          try { ev = JSON.parse(payload) } catch { continue }
          if (ev.type === 'session' && ev.session_id) {
            chatSessionId.value = ev.session_id
          } else if (ev.type === 'step') {
            applyChatStep(assistant, ev)
            scrollChatToBottom()
          } else if (ev.type === 'token') {
            assistant.content += ev.delta || ''
            scrollChatToBottom()
          } else if (ev.type === 'done') {
            assistant.content = ev.reply || assistant.content
            assistant.tools = ev.tools_used || []
            assistant.streaming = false
            assistant.steps.forEach(s => { if (s.stage === 'running') s.stage = 'done' })
            refreshAfterChatTools(assistant.tools)
          } else if (ev.type === 'error') {
            assistant.content = (assistant.content ? assistant.content + '\n\n' : '') + '出错了：' + ev.message
            assistant.streaming = false
          }
        }
      }
    }
    assistant.streaming = false
    if (!assistant.content && !assistant.steps.length) {
      assistant.content = '（没有收到回复，请重试）'
    }
    loadChatSessions()  // 刷新会话列表（标题/排序）
  } catch (e) {
    assistant.streaming = false
    assistant.content = (assistant.content ? assistant.content + '\n\n' : '') + '请求失败：' + e.message
  } finally {
    chatSending.value = false
    scrollChatToBottom()
  }
}

function sendChatInput() {
  sendChat(chatInput.value)
}

onMounted(() => { loadJobs(); loadProfile(); loadChatSessions(true); scrollChatToBottom() })
</script>

<template>
  <div class="app" :class="{ 'chat-open': chatOpen }">
    <!-- 顶部通栏 header -->
    <header class="topbar">
      <div class="topbar-left">
        <h1>📋 求职智能体</h1>
        <span class="stat">共 {{ total }} 个岗位</span>
      </div>
      <div class="topbar-actions">
        <button class="btn-chat" @click="chatOpen = !chatOpen">
          {{ chatOpen ? '💬 收起管家' : '💬 求职管家' }}
        </button>
        <button class="btn-profile" @click="showProfile = !showProfile">
          {{ profile && profile.skills ? '👤 我的画像' : '＋ 设置画像' }}
        </button>
        <button class="btn-refresh" @click="loadJobs" :disabled="loading">
          {{ loading ? '加载中...' : '🔄 刷新' }}
        </button>
      </div>
    </header>

    <!-- 画像面板（可折叠，覆盖在主区上方） -->
    <div v-if="showProfile" class="profile-panel">
      <h2>我的画像</h2>
      <textarea v-model="profileText" rows="3"
        placeholder="用大白话描述你自己，如：我会Java和Python，有Spring Boot项目经验，想找AI应用开发实习"></textarea>
      <div class="resume-row">
        <label class="resume-label">
          📎 上传简历（PDF / Word / TXT，可选）
          <input type="file" accept=".pdf,.doc,.docx,.txt" @change="onResumePick" />
        </label>
        <span v-if="resumeFile" class="resume-name">已选：{{ resumeFile.name }}</span>
      </div>
      <button @click="generateProfile" :disabled="generating">
        {{ generating ? 'AI 生成中...' : '🤖 AI 生成画像' }}
      </button>
      <div v-if="profile && profile.skills" class="profile-result">
        <p v-if="profile.summary"><strong>总结：</strong>{{ profile.summary }}</p>
        <p><strong>技能：</strong>{{ profile.skills }}</p>
        <p><strong>方向：</strong>{{ profile.directions }}</p>
        <p v-if="profile.preferred_locations"><strong>期望城市：</strong>{{ profile.preferred_locations }}</p>
        <p v-if="profile.experience_level"><strong>经验层级：</strong>{{ profile.experience_level }}</p>
        <p><strong>关键词：</strong>{{ profile.keywords }}</p>
        <p v-if="profile.hard_exclusions"><strong>绝对不投：</strong>{{ profile.hard_exclusions }}</p>
        <p v-if="profile.soft_exclusions"><strong>不优先：</strong>{{ profile.soft_exclusions }}</p>
        <p v-if="!profile.hard_exclusions && !profile.soft_exclusions"><strong>排除项：</strong>{{ profile.exclusions }}</p>
      </div>
    </div>

    <!-- 搜索栏 -->
    <div class="search-bar">
      <input v-model="keyword" placeholder="搜索公司 / 岗位 / 地点..."
        @keyup.enter="searchNow" />
      <button class="btn-search" @click="searchNow">搜索</button>
      <label class="real-toggle">
        <input type="checkbox" v-model="onlyReal" @change="toggleReal" />
        只看真实岗位（Moka官网 / 网页解析）
      </label>
      <span v-if="onlyReal" class="recent-hint">默认仅展示近 2 个月发布的岗位</span>
    </div>

    <!-- 投递状态筛选 -->
    <div class="status-tabs">
      <button :class="['status-tab', { active: statusFilter === '' && !lowQualityMode }]" @click="switchStatus('')">全部</button>
      <button v-for="s in STATUS_OPTIONS" :key="s"
        :class="['status-tab', { active: statusFilter === s && !lowQualityMode }]" @click="switchStatus(s)">{{ s }}</button>
      <span class="tab-divider"></span>
      <button :class="['status-tab', 'lowq-tab', { active: lowQualityMode }]" @click="switchLowQuality">⚠️ 劣质岗位</button>
    </div>
    <div v-if="lowQualityMode" class="lowq-banner">
      ⚠️ 劣质岗位：JD 过简（少于 80 字）且要求研究生及以上学历，已单独归类，不混入普通岗位列表。
    </div>

    <!-- 岗位列表（占满宽度） -->
    <main class="job-list">
      <div v-for="job in jobs" :key="job.id" class="job-row" @click="openDetail(job)">
        <div class="row-main">
          <div class="row-company">{{ job.company }}</div>
          <div class="row-title">{{ job.title }}<span v-if="job.is_low_quality" class="lowq-tag">劣质</span></div>
        </div>
        <div class="row-meta">
          <span v-if="job.location" :title="job.location">📍 {{ shortLoc(job.location) }}</span>
          <span v-if="job.publish_date">📅 {{ job.publish_date }}</span>
          <span v-if="job.deadline">⏰ {{ job.deadline }}</span>
        </div>
        <div class="row-right">
          <span v-if="job.match_score != null" class="score">{{ job.match_score }}分</span>
          <select :value="job.status" @change="updateStatus(job, $event.target.value)" @click.stop>
            <option>新推荐</option><option>已投递</option><option>笔试</option>
            <option>一面</option><option>二面</option><option>三面</option>
            <option>被拒</option><option>Offer</option>
          </select>
        </div>
      </div>
      <div v-if="jobs.length === 0" class="empty">没有匹配的岗位</div>

      <!-- 翻页 -->
      <div class="pager" v-if="total > 0">
        <button :disabled="page <= 1" @click="gotoPage(page - 1)">← 上一页</button>
        <span class="pager-info">第 {{ page }} 页 / 共 {{ Math.ceil(total / 50) }} 页（共 {{ total }} 条）</span>
        <button :disabled="page * 50 >= total" @click="gotoPage(page + 1)">下一页 →</button>
      </div>
    </main>

    <!-- 详情浮层 -->
    <div v-if="detailVisible" class="modal-mask" @click.self="detailVisible = false">
      <div class="modal">
        <button class="modal-close" @click="detailVisible = false">✕</button>
        <template v-if="selectedJob">
          <h2>{{ selectedJob.company }}</h2>
          <p class="m-title">{{ selectedJob.title }}</p>
          <div class="m-meta">
            <span v-if="selectedJob.location">📍 {{ selectedJob.location }}</span>
            <span v-if="selectedJob.publish_date">📅 {{ selectedJob.publish_date }}</span>
            <span v-if="selectedJob.deadline">⏰ {{ selectedJob.deadline }}</span>
            <span v-if="selectedJob.applied_at">📨 投递于 {{ selectedJob.applied_at.slice(0, 10) }}</span>
            <span>来源：{{ selectedJob.source }}</span>
          </div>
          <div v-if="selectedJob.match_score != null" class="m-reason">
            <span class="m-score">{{ selectedJob.match_score }} 分</span>
            <span class="m-reason-text">{{ selectedJob.match_reason || '（暂无评语）' }}</span>
          </div>
          <div v-if="selectedJob.is_low_quality" class="lowq-warn">
            ⚠️ 劣质岗位：{{ selectedJob.low_quality_reason || 'JD 过简且要求研究生及以上学历' }}
          </div>
          <div v-if="detailLoading" class="m-loading">加载职位详情中...</div>
          <div v-else class="jd-box">
            <div class="jd-box-title">职位描述</div>
            <template v-if="jdBlocks.length">
              <template v-for="(b, bi) in jdBlocks" :key="bi">
                <h4 v-if="b.type === 'heading'" class="jd-heading">{{ b.text }}</h4>
                <div v-else-if="b.type === 'item'" class="jd-item">
                  <span class="jd-num">{{ b.num }}</span>
                  <span class="jd-item-text">{{ b.text }}</span>
                </div>
                <p v-else class="jd-para">{{ b.text }}</p>
              </template>
            </template>
            <p v-else class="jd-empty">（暂无 JD）</p>
          </div>
          <div class="m-actions">
            <a class="apply-link" :href="selectedJob.url" target="_blank">🔗 去网申</a>
            <button class="advice-btn" @click="genAdvice" :disabled="loadingAdvice">
              {{ loadingAdvice ? 'AI 分析中...' : '🤖 生成面试准备建议' }}
            </button>
          </div>
          <div v-if="advice" class="advice-result">
            <h3>面试准备建议</h3>
            <!-- 结构化卡片渲染 -->
            <div v-if="adviceJson" class="advice-cards">
              <div v-for="(items, key) in adviceJson" :key="key" class="advice-card">
                <h4>{{ key }}</h4>
                <ul v-if="Array.isArray(items)">
                  <li v-for="(it, i) in items" :key="i">{{ it }}</li>
                </ul>
                <p v-else>{{ items }}</p>
              </div>
            </div>
            <!-- 兜底：非 JSON 时原样展示 -->
            <pre v-else>{{ advice }}</pre>
          </div>
        </template>
      </div>
    </div>

    <!-- 右侧聊天智能体面板 -->
    <aside v-if="chatOpen" class="chat-panel">
      <div class="chat-header">
        <span>💬 求职管家</span>
        <div class="chat-header-actions">
          <button class="chat-new" @click="newChat" title="开启新对话">＋ 新对话</button>
          <button class="chat-close" @click="chatOpen = false">✕</button>
        </div>
      </div>
      <div v-if="chatSessions.length" class="chat-session-bar">
        <select v-model="chatSessionId" @change="switchSession(chatSessionId)">
          <option v-for="s in chatSessions" :key="s.id" :value="s.id">
            {{ s.title }}（{{ s.message_count }}）
          </option>
        </select>
      </div>
      <div class="chat-body" ref="chatBody">
        <div v-for="(m, i) in chatMessages" :key="i" :class="['chat-msg', m.role]">
          <div class="chat-bubble">
            <div v-if="m.steps && m.steps.length" class="chat-steps">
              <div v-for="(st, si) in m.steps" :key="si" :class="['chat-step', st.stage]">
                <span class="chat-step-icon">{{ st.stage === 'running' ? '⏳' : st.stage === 'error' ? '⚠️' : '✓' }}</span>
                <span class="chat-step-name">{{ st.label || toolLabel(st.name) }}</span>
                <span class="chat-step-state">{{ st.stage === 'running' ? '执行中…' : st.stage === 'error' ? '失败' : '完成' }}</span>
              </div>
            </div>
            <div v-if="m.content" class="chat-text" :class="{ 'chat-streaming': m.streaming }" v-html="formatChat(m.content)"></div>
            <div v-else-if="m.streaming" class="chat-thinking">思考中…</div>
            <div v-if="m.tools && m.tools.length" class="chat-tools">🔧 调用工具：{{ m.tools.join('、') }}</div>
          </div>
        </div>
      </div>
      <div class="chat-suggestions">
        <button v-for="s in CHAT_SUGGESTIONS" :key="s" :disabled="chatSending" @click="sendChat(s)">{{ s }}</button>
      </div>
      <div class="chat-input-row">
        <input v-model="chatInput" placeholder="问我任何求职管理问题..."
          @keyup.enter="sendChatInput" :disabled="chatSending" />
        <button @click="sendChatInput" :disabled="chatSending || !chatInput.trim()">发送</button>
      </div>
    </aside>
  </div>
</template>

<style>
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body, #app { min-height: 100%; }
html, body { background: #f0f2f5; }
body { font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif; color: #333; font-size: 15px; }
.app { min-height: 100vh; background: #f0f2f5; }

/* 顶部通栏 */
.topbar { background: linear-gradient(135deg, #1a73e8, #0d47a1); color: #fff; padding: 14px 28px; display: flex; justify-content: space-between; align-items: center; }
.topbar-left { display: flex; align-items: baseline; gap: 16px; }
.topbar h1 { font-size: 20px; font-weight: 600; }
.stat { font-size: 13px; opacity: 0.85; }
.topbar-actions { display: flex; gap: 10px; }
.topbar-actions button { border: none; padding: 8px 16px; border-radius: 6px; cursor: pointer; font-size: 14px; font-weight: 600; }
.btn-profile { background: rgba(255,255,255,0.2); color: #fff; }
.btn-refresh { background: #ffc107; color: #333; }

/* 画像面板 */
.profile-panel { background: #fff; margin: 16px 28px 0; padding: 18px 22px; border-radius: 10px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }
.profile-panel h2 { font-size: 16px; color: #1a73e8; margin-bottom: 10px; }
.profile-panel textarea { width: 100%; padding: 10px; border: 1px solid #ddd; border-radius: 8px; font-size: 14px; resize: vertical; }
.profile-panel button { margin-top: 10px; padding: 10px 18px; background: #673ab7; color: #fff; border: none; border-radius: 8px; cursor: pointer; font-size: 14px; }
.profile-panel .resume-row { margin-top: 10px; display: flex; align-items: center; gap: 12px; font-size: 13px; color: #666; }
.profile-panel .resume-label { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; padding: 6px 10px; border: 1px dashed #bbb; border-radius: 6px; }
.profile-panel .resume-label input { display: none; }
.profile-panel .resume-name { color: #1a73e8; font-size: 12px; }
.profile-result { margin-top: 12px; font-size: 14px; line-height: 1.8; color: #555; }

/* 搜索栏 */
.recent-hint { font-size: 12px; color: #8a8f99; }
.search-bar { display: flex; gap: 12px; align-items: center; padding: 16px 28px 8px; }
.search-bar input { flex: 1; max-width: 420px; padding: 10px 14px; border: 1px solid #ddd; border-radius: 8px; font-size: 14px; }
.btn-search { padding: 10px 22px; background: #1a73e8; color: #fff; border: none; border-radius: 8px; cursor: pointer; font-size: 14px; }
.real-toggle { display: flex; align-items: center; gap: 6px; font-size: 14px; color: #666; cursor: pointer; white-space: nowrap; }
.real-toggle input { width: 16px; height: 16px; cursor: pointer; }

/* 投递状态筛选 */
.status-tabs { display: flex; gap: 8px; flex-wrap: wrap; padding: 4px 28px 8px; }
.status-tab { padding: 5px 14px; border: 1px solid #d0d7de; background: #fff; border-radius: 16px; cursor: pointer; font-size: 13px; color: #555; }
.status-tab:hover { border-color: #1a73e8; color: #1a73e8; }
.status-tab.active { background: #1a73e8; border-color: #1a73e8; color: #fff; }
.tab-divider { width: 1px; height: 22px; background: #dfe5ee; align-self: center; margin: 0 4px; }
.status-tab.lowq-tab { color: #b45309; border-color: #f5d0a9; }
.status-tab.lowq-tab:hover { border-color: #d97706; color: #b45309; }
.status-tab.lowq-tab.active { background: #d97706; border-color: #d97706; color: #fff; }
.lowq-banner { margin: 0 28px 10px; padding: 10px 14px; background: #fff7ed; border: 1px solid #fed7aa; color: #9a3412; border-radius: 8px; font-size: 13px; }
.lowq-tag { display: inline-block; margin-left: 6px; padding: 1px 6px; border-radius: 4px; background: #fef3c7; color: #b45309; font-size: 11px; font-weight: 600; vertical-align: middle; }
.lowq-warn { margin: 12px 0 0; padding: 10px 14px; background: #fff7ed; border: 1px solid #fed7aa; color: #9a3412; border-radius: 8px; font-size: 13px; }

/* 岗位列表（占满） */
.job-list { padding: 8px 28px 40px; }
.job-row { display: flex; align-items: center; gap: 20px; background: #fff; border-radius: 10px; padding: 14px 18px; margin-bottom: 10px; box-shadow: 0 1px 3px rgba(0,0,0,0.06); cursor: pointer; transition: all 0.15s; }
.job-row:hover { box-shadow: 0 3px 10px rgba(26,115,232,0.15); border-left: 3px solid #1a73e8; }
.row-main { flex: 1; min-width: 160px; }
.row-company { font-weight: 600; font-size: 15px; line-height: 1.4; }
.row-title { font-size: 13px; color: #666; margin-top: 3px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.row-meta { display: flex; gap: 14px; font-size: 13px; color: #999; white-space: nowrap; flex: 0 1 auto; max-width: 46%; overflow: hidden; }
.row-meta span { overflow: hidden; text-overflow: ellipsis; }
.row-right { display: flex; align-items: center; gap: 12px; white-space: nowrap; flex-shrink: 0; }
.score { background: #4caf50; color: #fff; padding: 3px 10px; border-radius: 12px; font-size: 13px; }
.row-right select { padding: 5px 8px; border: 1px solid #ddd; border-radius: 6px; font-size: 13px; cursor: pointer; }
.empty { text-align: center; color: #ccc; padding: 60px 0; font-size: 15px; }

/* 详情浮层 */
.modal-mask { position: fixed; inset: 0; background: rgba(0,0,0,0.4); display: flex; justify-content: center; align-items: flex-start; padding: 40px 20px; z-index: 100; overflow-y: auto; }
.modal { background: #fff; border-radius: 12px; max-width: 720px; width: 100%; padding: 28px 32px; position: relative; }
.modal-close { position: absolute; top: 14px; right: 16px; border: none; background: none; font-size: 20px; cursor: pointer; color: #999; }
.modal h2 { font-size: 20px; color: #1a73e8; margin-bottom: 8px; }
.m-title { font-weight: 700; font-size: 18px; margin: 6px 0 10px; color: #222; }
.m-meta { display: flex; gap: 8px; margin: 8px 0 12px; flex-wrap: wrap; }
.m-meta span { background: #f2f5fa; color: #5a6b82; font-size: 12.5px; padding: 4px 10px; border-radius: 6px; }
.m-reason { display: flex; align-items: center; gap: 10px; background: #f1f8e9; border-radius: 8px; padding: 10px 14px; margin: 8px 0; }
.m-score { background: #4caf50; color: #fff; padding: 2px 10px; border-radius: 12px; font-size: 13px; font-weight: 600; white-space: nowrap; }
.m-reason-text { font-size: 14px; color: #33691e; }
.m-loading { font-size: 14px; color: #999; margin: 16px 0; padding: 26px; text-align: center; background: #f7f9fc; border-radius: 12px; }
/* 职位描述（Boss 直聘风格） */
.jd-box { background: #f7f9fc; border: 1px solid #e9eef5; border-radius: 12px; padding: 14px 18px 16px; margin: 14px 0 4px; max-height: 360px; overflow-y: auto; }
.jd-box-title { display: flex; align-items: center; gap: 8px; font-size: 15px; font-weight: 700; color: #222; margin-bottom: 4px; }
.jd-box-title::before { content: ''; width: 4px; height: 15px; background: #1a73e8; border-radius: 2px; }
.jd-heading { display: flex; align-items: center; gap: 6px; font-size: 14px; font-weight: 700; color: #222; margin: 14px 0 6px; }
.jd-heading::before { content: ''; width: 6px; height: 6px; border-radius: 50%; background: #1a73e8; }
.jd-item { display: flex; gap: 10px; margin: 7px 0; }
.jd-num { flex-shrink: 0; min-width: 20px; height: 20px; padding: 0 5px; margin-top: 2px; border-radius: 10px; background: #e8f0fe; color: #1a73e8; font-size: 12px; font-weight: 700; display: inline-flex; align-items: center; justify-content: center; }
.jd-item-text { font-size: 14px; color: #444; line-height: 1.85; }
.jd-para { font-size: 14px; color: #444; line-height: 1.85; margin: 6px 0; }
.jd-empty { font-size: 14px; color: #999; padding: 6px 0; }
.m-actions { display: flex; align-items: center; gap: 12px; margin-top: 14px; }
.apply-link { display: inline-flex; align-items: center; justify-content: center; background: #1a73e8; color: #fff; text-decoration: none; font-size: 14px; font-weight: 600; padding: 10px 22px; border-radius: 8px; white-space: nowrap; }
.apply-link:hover { background: #0d5bd4; }

/* 翻页 */
.pager { display: flex; align-items: center; justify-content: center; gap: 16px; padding: 20px 0; }
.pager button { padding: 8px 18px; border: 1px solid #d0d7de; background: #fff; border-radius: 6px; cursor: pointer; font-size: 14px; }
.pager button:disabled { opacity: 0.4; cursor: not-allowed; }
.pager-info { font-size: 13px; color: #666; }
.advice-btn { flex: 1; padding: 10px 18px; background: #ff7a45; color: #fff; border: none; border-radius: 8px; cursor: pointer; font-size: 14px; font-weight: 600; }
.advice-btn:hover { background: #f56a32; }
.advice-btn:disabled { opacity: 0.6; cursor: not-allowed; }
.advice-result { margin-top: 16px; }
.advice-result h3 { font-size: 16px; margin-bottom: 10px; }
.advice-result pre { white-space: pre-wrap; font-size: 14px; line-height: 1.7; background: #f9f9f9; padding: 16px; border-radius: 8px; }
.advice-cards { display: flex; flex-direction: column; gap: 12px; }
.advice-card { background: #fafafa; border-radius: 8px; padding: 12px 16px; border-left: 3px solid #ff5722; }
.advice-card h4 { font-size: 14px; color: #d84315; margin-bottom: 6px; }
.advice-card ul { padding-left: 18px; }
.advice-card li { font-size: 14px; line-height: 1.7; color: #444; margin-bottom: 4px; }
.advice-card p { font-size: 14px; line-height: 1.7; color: #444; }

/* 右侧聊天智能体面板 */
.app { transition: padding-right 0.2s; }
.app.chat-open { padding-right: 420px; }
.btn-chat { background: #00bcd4; color: #fff; }
.chat-panel { position: fixed; top: 0; right: 0; bottom: 0; width: 420px; background: #fff; box-shadow: -2px 0 12px rgba(0,0,0,0.12); display: flex; flex-direction: column; z-index: 90; }
.chat-header { display: flex; justify-content: space-between; align-items: center; padding: 16px 18px; background: linear-gradient(135deg, #00838f, #006064); color: #fff; font-size: 16px; font-weight: 600; }
.chat-header-actions { display: flex; align-items: center; gap: 10px; }
.chat-new { border: 1px solid rgba(255,255,255,0.55); background: rgba(255,255,255,0.12); color: #fff; font-size: 12px; padding: 4px 10px; border-radius: 6px; cursor: pointer; }
.chat-new:hover { background: rgba(255,255,255,0.25); }
.chat-close { border: none; background: none; color: #fff; font-size: 18px; cursor: pointer; }
.chat-session-bar { padding: 8px 12px; background: #eef5f6; border-bottom: 1px solid #dbe7e9; }
.chat-session-bar select { width: 100%; padding: 6px 8px; border: 1px solid #c8d6d9; border-radius: 6px; font-size: 12.5px; color: #335; background: #fff; }
.chat-body { flex: 1; overflow-y: auto; padding: 14px; background: #f5f7fa; display: flex; flex-direction: column; gap: 10px; }
.chat-msg { display: flex; }
.chat-msg.user { justify-content: flex-end; }
.chat-msg.assistant { justify-content: flex-start; }
.chat-bubble { max-width: 88%; padding: 9px 13px; border-radius: 10px; font-size: 13.5px; line-height: 1.65; }
.chat-msg.user .chat-bubble { background: #1a73e8; color: #fff; border-bottom-right-radius: 2px; }
.chat-msg.assistant .chat-bubble { background: #fff; color: #333; border: 1px solid #e5e7eb; border-bottom-left-radius: 2px; }
.chat-text { white-space: pre-wrap; word-break: break-word; }
.chat-text code { background: #f1f3f5; padding: 1px 4px; border-radius: 4px; font-size: 12.5px; }
.chat-streaming::after { content: '▍'; color: #00838f; animation: chat-blink 1s steps(2, start) infinite; }
@keyframes chat-blink { to { visibility: hidden; } }
.chat-thinking { color: #8a8f99; font-size: 12.5px; }
.chat-steps { margin-bottom: 8px; padding: 6px 8px; background: #f6f8fa; border: 1px solid #e5e7eb; border-radius: 8px; display: flex; flex-direction: column; gap: 4px; }
.chat-step { display: flex; align-items: center; gap: 6px; font-size: 12px; color: #555; line-height: 1.5; }
.chat-step.running { color: #006064; }
.chat-step.error { color: #d84315; }
.chat-step-icon { width: 14px; text-align: center; flex-shrink: 0; }
.chat-step-name { flex: 1; }
.chat-step-state { font-size: 11px; color: #8a8f99; flex-shrink: 0; }
.chat-step.running .chat-step-state { color: #00838f; }
.chat-tools { margin-top: 6px; font-size: 11.5px; color: #8a8f99; border-top: 1px dashed #e5e7eb; padding-top: 5px; }
.chat-suggestions { display: flex; flex-wrap: wrap; gap: 6px; padding: 8px 12px 0; background: #fff; }
.chat-suggestions button { padding: 4px 10px; font-size: 12px; border: 1px solid #c8d3e0; border-radius: 12px; background: #f8fafc; color: #335; cursor: pointer; }
.chat-suggestions button:hover { border-color: #00838f; color: #00838f; }
.chat-suggestions button:disabled { opacity: 0.5; cursor: not-allowed; }
.chat-input-row { display: flex; gap: 8px; padding: 10px 12px 14px; background: #fff; }
.chat-input-row input { flex: 1; padding: 9px 12px; border: 1px solid #d0d7de; border-radius: 8px; font-size: 13.5px; }
.chat-input-row button { padding: 9px 16px; background: #00838f; color: #fff; border: none; border-radius: 8px; cursor: pointer; font-size: 13.5px; }
.chat-input-row button:disabled { opacity: 0.5; cursor: not-allowed; }
</style>
