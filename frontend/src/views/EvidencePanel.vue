<template>
  <section class="evidence-panel" data-testid="evidence-panel">
    <header class="evidence-head">
      <h3>{{ title }}</h3>
      <p class="page-desc">{{ hint }}</p>
    </header>
    <form class="filter-bar" @submit.prevent="query">
      <label class="filter-item">
        <span>{{ idLabel }}</span>
        <input v-model="recordId" data-testid="evidence-record-id" placeholder="输入记录 id" />
      </label>
      <button
        v-for="item in queries"
        :key="item.path"
        class="btn"
        type="button"
        :data-testid="`evidence-${item.key}`"
        @click="run(item)"
      >
        {{ item.label }}
      </button>
    </form>
    <pre v-if="result" class="evidence-result" data-testid="evidence-result">{{ result }}</pre>
    <p v-if="error" class="error-text">{{ error }}</p>
  </section>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'

import { fetchJson } from '@/api/client'

type Query = { key: string; label: string; path: (id: string) => string }

const props = defineProps<{ moduleKey: string }>()

const recordId = ref('')
const result = ref('')
const error = ref('')

const allQueries: Record<string, Query[]> = {
  evidence_grant: [
    { key: 'check', label: '核查授权书', path: (id) => `/api/evidence/grant/${id}/check` },
    { key: 'ledger', label: '授权台账', path: (id) => `/api/evidence/grant/${id}/ledger` },
  ],
  evidence_request: [
    { key: 'chain', label: '证据申请链', path: (id) => `/api/evidence/discharge/${id}/chain` },
  ],
  evidence_receipt: [
    { key: 'trace', label: '凭证追溯', path: (id) => `/api/evidence/receipt/${id}/trace` },
  ],
}

const meta: Record<string, { title: string; hint: string; idLabel: string }> = {
  evidence_grant: {
    title: '授权核查',
    hint: '输入授权书 id，核查当前是否仍可办理本批取证，并查看申请与凭证台账。',
    idLabel: '授权书 id',
  },
  evidence_request: {
    title: '证据申请链',
    hint: '输入卸货单 id，核对同一批证据前后衔接的取证申请、对应授权和已出具凭证。',
    idLabel: '卸货单 id',
  },
  evidence_receipt: {
    title: '凭证追溯',
    hint: '输入凭证 id，追回实际使用的授权、卸货单和关联申请（授权收回不影响追溯）。',
    idLabel: '凭证 id',
  },
}

const queries = computed(() => allQueries[props.moduleKey] ?? [])
const title = computed(() => meta[props.moduleKey]?.title ?? '限域取证')
const hint = computed(() => meta[props.moduleKey]?.hint ?? '')
const idLabel = computed(() => meta[props.moduleKey]?.idLabel ?? '记录 id')

async function run(item: Query) {
  error.value = ''
  result.value = ''
  const id = recordId.value.trim()
  if (!id) {
    error.value = '请先输入记录 id'
    return
  }
  try {
    const payload = await fetchJson<Record<string, unknown>>(item.path(id))
    result.value = JSON.stringify(payload, null, 2)
  } catch (err) {
    error.value = err instanceof Error ? err.message : '查证失败'
  }
}

function query() {
  const first = queries.value[0]
  if (first) void run(first)
}
</script>

<style scoped>
.evidence-panel {
  margin-top: 24px;
  padding-top: 16px;
  border-top: 1px dashed #d8dee8;
}
.evidence-head h3 {
  margin: 0 0 4px;
  font-size: 15px;
}
.evidence-result {
  max-height: 320px;
  overflow: auto;
  padding: 12px;
  background: #f7f9fc;
  border: 1px solid #e3e9f2;
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-all;
}
</style>
