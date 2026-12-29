<script setup lang="ts">
import PageSection from './PageSection.vue'
import SkeletonLines from './SkeletonLines.vue'

// The sizes of a usual run, so that the page moves little when the answer arrives.
const STEPS = ['code', 'model', 'code', 'model', 'code', 'model', 'code']
</script>

<template>
  <div class="title" aria-hidden="true">
    <SkeletonLines :widths="['90px']" />
    <span class="skeleton heading"></span>
    <SkeletonLines :widths="['340px', '460px']" />
  </div>
  <div class="panel sheet">
    <PageSection name="steps" title="Steps">
      <div class="timeline" aria-hidden="true">
        <div class="track">
          <span v-for="(kind, n) in STEPS" :key="n" class="visit" :class="{ first: n === 0, last: n === STEPS.length - 1 }" :style="{ gridColumn: n + 1 }"><span class="node skeleton" :data-kind="kind"></span><span class="skeleton" style="width: 48px"></span></span>
        </div>
      </div>
    </PageSection>
    <PageSection name="step" title="Step"><SkeletonLines :widths="['70%', '55%']" /></PageSection>
    <PageSection name="result" title="Result"><SkeletonLines :widths="['92%', '70%']" /></PageSection>
    <PageSection name="changes" title="What it changed"><SkeletonLines :widths="['100%', '100%', '100%']" /></PageSection>
  </div>
</template>
