<script setup lang="ts">
import { computed, nextTick, onMounted, useTemplateRef, watch } from 'vue'
import type { Step } from '../api'
import { duration } from '../runs'
import { kindName, type Round, type Timeline, type Visit } from '../timeline'

/** `selected` is from 1. */
const props = defineProps<{ timeline: Timeline; selected: number; isOver: boolean }>()
defineEmits<{ select: [number: number] }>()

// Each state has its own shape too, for who does not see the colors.
const SHAPES: Record<Step['state'], string> = {
  done: 'M3 8.5l3.5 3.5L13 4.5',
  running: 'M8 2a6 6 0 1 1-6 6',
  waiting: 'M8 5a2 2 0 1 0 0-.01M3.5 14c.6-3 2.2-4.5 4.5-4.5s3.9 1.5 4.5 4.5',
  failed: 'M8 2.5v6.5M8 12.4v.6',
  stopped: 'M4.5 4.5h7v7h-7z',
  cancelled: 'M4 4l8 8M12 4l-8 8',
}
const kinds = computed(() => [...new Set(props.timeline.visits.map(({ kind }) => kind))].filter(Boolean))
const isLast = (n: number) => n === props.timeline.visits.length - 1

function note({ step, kind }: Visit): string {
  if (step.state === 'waiting') return 'waits for you'
  if (step.state !== 'done') return step.state
  return kind === 'person' ? 'you' : duration({ seconds: step.seconds, calls: 1 })
}
const roundName = ({ number, after }: Round) => `Round ${number}${after ? `, after ${after}` : ''}`
/** What the page shows with a shape or a color, or above the step. */
const hidden = ({ step, kind, round }: Visit) =>
  [round === null ? '' : `round ${round}`, kindName(kind), step.state === 'done' ? 'done' : ''].filter(Boolean).join(', ')

// A long run does not fit in the screen, and only this part moves to show the open step.
const box = useTemplateRef<HTMLElement>('box')
async function show() {
  await nextTick()
  const chosen = box.value?.querySelector<HTMLElement>('[aria-pressed=true]')
  if (!box.value || !chosen) return
  const [frame, place] = [box.value.getBoundingClientRect(), chosen.getBoundingClientRect()]
  if (place.left < frame.left) box.value.scrollLeft -= frame.left - place.left
  else if (place.right > frame.right) box.value.scrollLeft += place.right - frame.right
}
onMounted(show)
watch(() => props.selected, show)
</script>

<template>
  <div ref="box" class="timeline">
    <div class="track">
      <span v-for="round in timeline.rounds" :key="round.from" class="round" :style="{ gridColumn: `${round.from + 1} / span ${round.length}` }" aria-hidden="true">{{ roundName(round) }}</span>
      <ol>
        <li v-for="(visit, n) in timeline.visits" :key="n" :style="{ gridColumn: n + 1 }">
          <button
            class="visit"
            :class="{ first: n === 0, last: isLast(n), open: isLast(n) && !isOver }"
            :data-state="visit.step.state"
            :aria-pressed="n + 1 === selected"
            :aria-current="isLast(n) && !isOver ? 'step' : undefined"
            @click="$emit('select', n + 1)"
          >
            <span class="node" :data-kind="visit.kind"><svg viewBox="0 0 16 16"><path :d="SHAPES[visit.step.state]" /></svg></span>
            <strong>{{ visit.step.step }}<span class="sr">, </span></strong>
            <span class="note">{{ note(visit) }}<span class="sr">, {{ hidden(visit) }}</span></span>
          </button>
        </li>
      </ol>
    </div>
  </div>
  <p class="legend muted" aria-hidden="true"><span v-for="kind in kinds" :key="kind"><span class="node" :data-kind="kind"></span>{{ kindName(kind) }}</span></p>
</template>
