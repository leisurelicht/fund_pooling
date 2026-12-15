<script setup lang="ts">
import { computed } from 'vue'
import type { ColumnDef } from '@/composables/useColumnSettings'
import type { PositionTotals } from '@/types/portfolio'
import { assetDetailLocation } from '@/router/assetDetail'
import { missingReason, totalOmissions, type PositionSection } from './positionDisplay'
import PositionCardFigures from './PositionCardFigures.vue'

const props = defineProps<{
  columns: ColumnDef[]
  sections: PositionSection[]
  totals: PositionTotals | null
  showSkeleton: boolean
}>()

const visible = computed(() => new Set(props.columns.map(col => col.key)))
const figures = computed(() => ({
  showValue: visible.value.has('market_value'),
  showRate: visible.value.has('holding_gain_pct'),
}))
</script>

<template>
  <section class="pc" :aria-label="showSkeleton ? '正在加载持仓' : '持仓明细'">
    <template v-if="showSkeleton">
      <div v-for="n in 3" :key="n" class="pc__card pc__skeleton" aria-hidden="true" />
    </template>
    <template v-else>
      <template v-for="{ group, rows } in sections" :key="group?.channel_id ?? 'all'">
        <h3 v-if="group" class="pc__channel">{{ group.channel_name }}</h3>
        <RouterLink
          v-for="row in rows"
          :key="`${row.asset_code}-${row.venue}`"
          class="pc__card"
          :class="{ 'pc__card--closed': Number(row.shares) === 0 }"
          :to="assetDetailLocation(row.asset_code)"
          :aria-label="visible.has('asset_name') ? undefined : `查看${row.asset_name}详情`"
        >
          <span>
            <strong v-if="visible.has('asset_name')" class="pc__name">{{ row.asset_name }}</strong>
            <span v-if="visible.has('venue')" class="pc__capsule" :class="`pc__capsule--${row.venue}`">
              {{ row.venue === 'exchange' ? '场内' : '场外' }}
            </span>
            <span v-if="Number(row.shares) === 0" class="pc__note">已清仓</span>
            <span
              v-else-if="(figures.showRate && row.holding_gain_pct === null) || (figures.showValue && row.market_value === null)"
              class="pc__note"
            >
              {{ missingReason(row, figures.showRate ? 'holding_gain_pct' : 'market_value') }}
            </span>
          </span>
          <PositionCardFigures v-bind="figures" :position="row" />
        </RouterLink>
        <div v-if="group" class="pc__card pc__subtotal">
          <strong>
            渠道小计 {{ group.subtotal.count }} 只
            <span v-for="note in totalOmissions(group.subtotal)" :key="note" class="pc__note">{{ note }}</span>
          </strong>
          <PositionCardFigures v-bind="figures" :position="group.subtotal" />
        </div>
      </template>
      <div v-if="totals" class="pc__card pc__total">
        <strong>
          合计 {{ totals.count }} 只
          <span v-for="note in totalOmissions(totals)" :key="note" class="pc__note">{{ note }}</span>
        </strong>
        <PositionCardFigures v-bind="figures" :position="totals" />
      </div>
    </template>
  </section>
</template>

<style scoped>
.pc {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 8px;
  overflow-wrap: anywhere;
  font-size: 13px;
  color: var(--text-strong);
}

.pc__channel {
  margin: 4px 0 0;
  font-size: 14px;
}

.pc__card {
  display: grid;
  grid-template-columns: minmax(0, 1fr) fit-content(55%);
  gap: 8px;
  align-items: center;
  padding: 14px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--surface);
  color: inherit;
  scroll-margin-block: 64px var(--mobile-footer-space);
}

a.pc__card:hover {
  text-decoration: none;
  border-color: var(--accent);
}
a.pc__card:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 1px;
}
.pc__card--closed { opacity: .65; }
.pc__name { font-weight: 600; }
.pc__name + .pc__capsule { margin-left: 6px; }
.pc__capsule {
  display: inline-block;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 500;
  white-space: nowrap;
}
.pc__capsule--exchange {
  color: var(--accent);
  background: var(--accent-soft);
}
.pc__capsule--otc {
  color: var(--ok);
  background: var(--ok-soft);
}
.pc__note {
  display: block;
  font-size: 12px;
  font-weight: 400;
  color: var(--text-muted);
}
.pc__subtotal, .pc__total { background: var(--surface-muted); }
.pc__subtotal .pc__note, .pc__total .pc__note { color: var(--warning); }
.pc__skeleton { min-height: 74px; }
.pc__skeleton::before, .pc__skeleton::after {
  content: '';
  height: 12px;
  border-radius: 4px;
  background: var(--border);
}
.pc__skeleton::after { width: 72px; }
</style>
