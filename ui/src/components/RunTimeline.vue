<script setup lang="ts">
import { computed, nextTick, onMounted, useTemplateRef, watch } from 'vue'
import type { Step } from '../api'
import { useCarousel } from '../carousel'
import { duration } from '../runs'
import { kindName, type Round, type Timeline, type Visit } from '../timeline'

/** `selected` is from 1. */
const props = defineProps<{ timeline: Timeline; selected: number; isOver: boolean }>()
const emit = defineEmits<{ select: [number: number] }>()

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

const box = useTemplateRef<HTMLElement>('box')
const buttons = () => [...(box.value?.querySelectorAll<HTMLElement>('button.visit') ?? [])]
const { view, look, move, center, show, press, stopClick, follow } = useCarousel(box, buttons)
follow(() => props.timeline.visits.length)
const seen = computed(() => view.seen.filter(Boolean).length)

async function showSelected(isAtOnce: boolean) {
  await nextTick()
  const chosen = buttons()[props.selected - 1]
  if (chosen) show(chosen, isAtOnce)
}
onMounted(() => showSelected(true))
watch(() => props.selected, () => showSelected(false))

const KEYS: Record<string, -1 | 1> = { ArrowLeft: -1, ArrowRight: 1 }
function onKey(event: KeyboardEvent) {
  const by = KEYS[event.key]
  if (!by || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
  const now = buttons().indexOf(document.activeElement as HTMLElement)
  const next = buttons()[now + by]
  if (now < 0) return
  event.preventDefault()
  if (!next) return
  next.focus({ preventScroll: true })
  emit('select', now + by + 1)
}
</script>

<template>
  <div v-if="view.isLong" class="move">
    <span class="muted">{{ seen }} of {{ timeline.visits.length }} steps on the screen</span>
    <button class="btn" :aria-disabled="!view.hasBefore" aria-label="Earlier steps" @click="move(-1)"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M10 3L5 8l5 5" /></svg></button>
    <button class="btn" :aria-disabled="!view.hasAfter" aria-label="Later steps" @click="move(1)"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6 3l5 5-5 5" /></svg></button>
  </div>
  <div class="frame" :class="{ before: view.hasBefore, after: view.hasAfter }">
    <div ref="box" class="timeline" :class="{ long: view.isLong }" @scroll.passive="look" @pointerdown="press" @click.capture="stopClick" @keydown="onKey" @dragstart.prevent>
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
  </div>
  <!-- Only a shortcut for the mouse: the keyboard has the steps themselves. -->
  <div v-if="view.isLong" class="little" aria-hidden="true">
    <button v-for="(isSeen, n) in view.seen" :key="n" tabindex="-1" :class="{ seen: isSeen }" @click="center(buttons()[n]!)"><i></i></button>
  </div>
  <p class="legend muted" aria-hidden="true"><span v-for="kind in kinds" :key="kind"><span class="node" :data-kind="kind"></span>{{ kindName(kind) }}</span></p>
</template>
