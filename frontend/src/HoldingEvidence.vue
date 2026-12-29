<script setup lang="ts">
import { amount, holding, type Point } from './holdings'

defineProps<{point:Point, title:string}>()
</script>

<template>
  <article>
    <h3>{{ title }} · {{ point.periodEnd }}</h3>
    <p>{{ holding(point) }}{{ point.sharesText !== null ? ' 份' : '' }}</p>
    <template v-if="point.evidence">
      <p>报告期 {{ point.evidence.start }} 至 {{ point.periodEnd }}</p>
      <p>公告 {{ point.evidence.published ?? point.evidence.announced }}
        · {{ point.evidence.precision === 'date' ? '仅日期' : '上海时间' }}
        · {{ point.evidence.correction ? '更正件' : '原版' }}</p>
      <p>{{ point.evidence.source === 'mirror' ? '转载件' : '官方来源' }} · {{ point.evidence.platform }}
        <a v-if="point.evidence.url" :href="point.evidence.url" target="_blank" rel="noopener noreferrer">
          {{ point.evidence.notice }} ↗</a>
        <span v-else>{{ point.evidence.notice }}</span>
      </p>
      <p v-if="point.evidence.first">{{ point.evidence.section }} · 第 {{ point.evidence.first }}–{{ point.evidence.last }} 页</p>
      <p v-if="point.state === 'listed'">原表名次 {{ point.rank ?? '未列' }} · 占比
        {{ point.percentText === null ? '未列' : amount(point.percentText) + '%' }} · {{ point.basis ?? '分母未列' }}</p>
      <small>SHA-256 {{ point.evidence.digest }}</small>
    </template>
    <p v-else>无唯一可核对的原文</p>
  </article>
</template>

<style scoped>
article{padding:16px 20px;background:#f1f6f8;border-left:3px solid #608598;overflow-wrap:anywhere}
h3{margin:0 0 12px;font-size:15px}p{margin:5px 0;line-height:1.55}small{display:block;color:#506977;margin-top:12px}
</style>
