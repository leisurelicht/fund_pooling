<script setup lang="ts">
import { computed, inject, ref, useTemplateRef } from 'vue'
import { useMobile } from '@/composables/useMobile'
import { openEntryKey } from '@/composables/useRecordEntry'
import type { usePositions } from '@/composables/usePositions'
import { useColumnSettings, useColumnSync } from '@/composables/useColumnSettings'
import EmptyState from '@/components/shared/EmptyState.vue'
import ErrorBanner from '@/components/shared/ErrorBanner.vue'
import type { PositionEmptyReason } from '@/types/portfolio'
import ColumnSettings from './ColumnSettings.vue'
import PositionTable from './PositionTable.vue'
import PositionCards from './PositionCards.vue'
import type { PositionSection } from './positionDisplay'

const mobile = useMobile()
const openEntry = inject(openEntryKey)
const toolbar = useTemplateRef<HTMLElement>('toolbar')
const props = defineProps<{ state: ReturnType<typeof usePositions> }>()
const tableScroller = useTemplateRef<HTMLElement>('tableScroller')
defineExpose({ tableScroller })
const {
  positions,
  channelGroups,
  pageSize,
  totals,
  loading,
  error,
  sortColumn,
  sortDir,
  currentPage,
  totalCount,
  emptyReason,
  hasMore,
  includeZero,
  groupBy,
  setSort,
  setPage,
  setIncludeZero,
  setGroupBy,
  retry,
} = props.state

useColumnSync()
const { visibleColumns: selectedColumns } = useColumnSettings(mobile)
const visibleColumns = computed(() => groupBy.value === 'channel'
  ? selectedColumns.value.filter(col => col.key !== 'channel_name')
  : selectedColumns.value)

/** 列设置面板开关。 */
const colsOpen = ref(false)
const showEmptyGuide = ref(true)
const emptyMessages: Record<PositionEmptyReason, string> = {
  no_transactions: '还没有交易记录，记第一笔吧。',
  no_active_channel: '先创建可用渠道，再录入初始持仓。',
  closed_hidden: '勾选「显示已清仓」可查看零份额持仓。',
  in_transit: '申购款仍在途，份额确认后会显示在这里。',
  no_settled_shares: '已有交易记录，当前没有已确认的持仓份额。',
}
const emptyGuide = computed(() => emptyReason.value && emptyMessages[emptyReason.value])
const showSkeleton = computed(() => loading.value && !totals.value)

const sections = computed<PositionSection[]>(() => channelGroups.value.length
  ? channelGroups.value.map(group => ({
      group,
      rows: positions.value.filter(row => row.channel_id === group.channel_id),
    }))
  : [{ group: null, rows: positions.value }])

const totalPages = computed(() => Math.max(1, Math.ceil(totalCount.value / pageSize.value)))

// 仅在主动翻页后定位到新列表或失败重试入口，避免轮询或详情返回时干扰滚动。
async function changePage(page: number) {
  await setPage(page)
  if (mobile.value && toolbar.value && toolbar.value.getBoundingClientRect().top < 0) {
    toolbar.value.scrollIntoView({ block: 'start' })
  }
}
</script>

<template>
  <div class="pt" :aria-busy="loading">
    <!-- ================================================================ -->
    <!-- 工具栏                                                           -->
    <!-- ================================================================ -->
    <div ref="toolbar" class="pt__toolbar">
      <div class="pt__toolbar-left">
        <button
          class="pt__toggle"
          :class="{ 'pt__toggle--active': groupBy === 'asset' }"
          :disabled="loading"
          :aria-pressed="groupBy === 'asset'"
          type="button"
          @click="setGroupBy('asset')"
        >
          按资产
        </button>
        <button
          class="pt__toggle"
          :class="{ 'pt__toggle--active': groupBy === 'channel' }"
          :disabled="loading"
          :aria-pressed="groupBy === 'channel'"
          type="button"
          @click="setGroupBy('channel')"
        >
          按渠道
        </button>
      </div>
      <div class="pt__toolbar-right">
        <label class="pt__checkbox-label">
          <input
            type="checkbox"
            class="pt__checkbox"
            :checked="includeZero"
            :disabled="loading"
            @click.prevent="setIncludeZero(!includeZero)"
          />
          显示已清仓
        </label>
        <button class="pt__btn" type="button" aria-haspopup="dialog" :aria-expanded="colsOpen" @click="colsOpen = !colsOpen">
          列设置
        </button>
        <button v-if="mobile" class="pt__btn pt__entry" type="button" aria-haspopup="dialog" @click="openEntry">
          记一笔
        </button>
      </div>
    </div>

    <!-- ================================================================ -->
    <!-- 错误提示                                                         -->
    <!-- ================================================================ -->
    <ErrorBanner :message="error" @dismiss="error = null">
      <button type="button" class="pt__inline-btn" @click="retry">重试</button>
    </ErrorBanner>

    <!-- ================================================================ -->
    <!-- 空状态                                                           -->
    <!-- ================================================================ -->
    <EmptyState
      v-if="totals && positions.length === 0"
      title="暂无持仓"
      :description="showEmptyGuide ? emptyGuide : undefined"
    >
      <button v-if="showEmptyGuide && emptyGuide" type="button" class="pt__inline-btn" @click="showEmptyGuide = false">关闭引导</button>
    </EmptyState>
    <EmptyState v-if="!loading && !totals && !error" title="持仓尚未加载">
      <button type="button" class="pt__inline-btn" @click="retry">重新加载</button>
    </EmptyState>

    <!-- ================================================================ -->
    <!-- 断点切换只替换展示层，数据与筛选、分页及请求状态始终共用。 -->
    <!-- ================================================================ -->
    <template v-if="showSkeleton || positions.length">
      <EmptyState
        v-if="!visibleColumns.length"
        title="请选择要显示的列"
        :description="mobile ? '请在列设置中开启资产、场所、市值或收益率。' : '打开列设置后即可选择。'"
      />
      <PositionCards
        v-else-if="mobile"
        :sections="sections"
        :totals="totals"
        :columns="visibleColumns"
        :show-skeleton="showSkeleton"
      />
      <div v-else ref="tableScroller" class="pt__table-wrap">
        <PositionTable
          :sections="sections"
          :totals="totals"
          :visible-columns="visibleColumns"
          :sort-column="sortColumn"
          :sort-dir="sortDir"
          :loading="loading"
          :show-skeleton="showSkeleton"
          @sort="setSort"
        />
      </div>
    </template>

    <!-- ================================================================ -->
    <!-- 分页                                                             -->
    <!-- ================================================================ -->
    <div v-if="totalPages > 1 && visibleColumns.length" class="pt__pagination">
      <button
        class="pt__page-btn"
        type="button"
        :disabled="loading || currentPage <= 1"
        @click="changePage(currentPage - 1)"
      >
        ← 上一页
      </button>
      <span class="pt__page-info">
        {{ currentPage }} / {{ totalPages }}
      </span>
      <button
        class="pt__page-btn"
        type="button"
        :disabled="loading || !hasMore"
        @click="changePage(currentPage + 1)"
      >
        下一页 →
      </button>
    </div>

    <!-- ================================================================ -->
    <!-- 列设置面板                                                       -->
    <!-- ================================================================ -->
    <ColumnSettings :open="colsOpen" @close="colsOpen = false" />
  </div>
</template>

<style scoped>
/* ------------------------------------------------------------------ */
/* 容器                                                               */
/* ------------------------------------------------------------------ */

.pt {
  position: relative;
}

/* ------------------------------------------------------------------ */
/* 工具栏                                                             */
/* ------------------------------------------------------------------ */

.pt__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 12px;
  gap: 12px;
  flex-wrap: wrap;
}

.pt__toolbar-left {
  display: flex;
  padding: 4px;
  border-radius: 11px;
  background: var(--surface-muted);
  border: 1px solid var(--border);
}

.pt__toggle {
  padding: 7px 16px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  font-size: 14px;
  color: var(--text-muted);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
}

.pt__toggle:hover { color: var(--accent); }

.pt__toggle--active {
  background: var(--surface);
  color: var(--accent);
  box-shadow: var(--shadow);
  font-weight: 600;
}

.pt__toolbar-right {
  display: flex;
  align-items: center;
  gap: 10px;
}

.pt__checkbox-label {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 14px;
  color: var(--text-muted);
  cursor: pointer;
  user-select: none;
}

.pt__checkbox {
  width: 16px;
  height: 16px;
  accent-color: var(--accent);
  cursor: pointer;
}

.pt__btn {
  padding: 7px 16px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--surface);
  font-size: 14px;
  color: var(--text);
  cursor: pointer;
  transition: background 0.15s ease;
}

.pt__btn:hover:not(:disabled) {
  background: var(--surface-muted);
}

.pt__btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.pt__inline-btn {
  padding: 2px 6px;
  border: none;
  background: transparent;
  color: inherit;
  text-decoration: underline;
  cursor: pointer;
}

/* ------------------------------------------------------------------ */
/* 表格容器                                                           */
/* ------------------------------------------------------------------ */

.pt__table-wrap {
  overflow-x: auto;
  border: 1px solid var(--border);
  border-radius: 14px;
  box-shadow: var(--shadow);
  max-height: calc(100vh - 320px);
  overflow-y: auto;
}

/* ------------------------------------------------------------------ */
/* 分页                                                               */
/* ------------------------------------------------------------------ */

.pt__pagination {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 16px;
  margin-top: 14px;
}

.pt__page-btn {
  padding: 7px 16px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--surface);
  font-size: 14px;
  color: var(--text);
  cursor: pointer;
}

.pt__page-btn:hover:not(:disabled) {
  background: var(--surface-muted);
}

.pt__page-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.pt__page-info {
  font-size: 14px;
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
}

@media (max-width: 768px) {
  .pt__toolbar {
    gap: 8px;
    scroll-margin-top: 64px;
  }

  .pt__toolbar-right {
    flex-wrap: wrap;
    gap: 8px;
  }

  .pt__btn,
  .pt__page-btn {
    padding: 8px 12px;
  }

  .pt__entry {
    color: var(--accent);
    font-weight: 600;
  }

  .pt__pagination {
    flex-wrap: wrap;
    gap: 8px 12px;
  }
}
</style>
