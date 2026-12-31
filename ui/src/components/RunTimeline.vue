<script setup lang="ts">
import { computed, nextTick, onMounted, useTemplateRef, watch } from 'vue'
import type { Step } from '../api'
import { useCarousel } from '../carousel'
import { duration, money } from '../runs'
import { kindName, type Round, shortName, type Team, type Timeline, type Visit } from '../timeline'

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
const teamName = ({ calls, seconds, cost }: Team) =>
  `called ${calls} ${calls === 1 ? 'agent' : 'agents'}, ${duration({ seconds, calls: 1 })}, ${money(cost)}`

/** The columns of some visits in a row, as CSS wants them. */
function columns({ from, length }: { from: number; length: number }): string {
  const own = props.timeline.visits.slice(from, from + length).map(({ column }) => column)
  return `${Math.min(...own)} / ${Math.max(...own) + 1}`
}
/** The next step on the same line. The ones of a team below it can be between them. */
function nextOf(n: number): Visit | undefined {
  const { visits } = props.timeline
  const next = visits.slice(n + 1).find(({ depth }) => depth <= visits[n]!.depth)
  return next?.depth === visits[n]!.depth ? next : undefined
}
/** How many more columns the line crosses until the next step on it, while the team works below. */
function reach(n: number): number {
  const { visits } = props.timeline
  const next = nextOf(n)
  return (next?.column ?? Math.max(...visits.map(({ column }) => column)) + 1) - visits[n]!.column - 1
}
/** The agent hangs from its supervisor, and its guardrails come after it. */
const isCalled = (n: number) => !!n && props.timeline.visits[n]!.calledBy === props.timeline.visits[n - 1]!.step.step
const isBoxed = (n: number) => props.timeline.teams.some(({ from, length }) => n >= from && n < from + length)
const isSupervisor = (n: number) => props.timeline.teams.some(({ from, length, supervisor }) => n >= from && n < from + length && supervisor === props.timeline.visits[n]!.step.step)
const isNested = computed(() => props.timeline.teams.some(({ depth }) => depth > 0))

/** What the page shows with a shape or a color, or around the step. */
const hidden = ({ step, kind, round, calledBy }: Visit, n: number) => {
  const team = props.timeline.teams.find(({ from }) => from === n)
  return [team && `supervisor, ${teamName(team)}`, calledBy && `in the team of ${calledBy}`, round === null ? '' : `round ${round}`, kindName(kind), step.state === 'done' ? 'done' : ''].filter(Boolean).join(', ')
}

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
      <div class="track" :class="{ nested: isNested }">
        <span v-for="round in timeline.rounds" :key="round.from" class="round" :style="{ gridColumn: columns(round) }" aria-hidden="true">{{ roundName(round) }}</span>
        <div v-for="team in timeline.teams" :key="team.from" class="team" :class="{ inner: team.depth }" :style="{ gridColumn: columns(team) }" aria-hidden="true">
          <p><span><strong>{{ team.supervisor.split('/').at(-1) }}</strong> {{ teamName(team) }}</span></p>
        </div>
        <ol>
          <li v-for="(visit, n) in timeline.visits" :key="n" :class="{ below: visit.depth, deep: visit.depth > 1, boxed: isBoxed(n) }" :style="{ gridColumn: visit.column, '--reach': reach(n) }">
            <button
              class="visit"
              :class="visit.depth ? { called: isCalled(n), leads: isSupervisor(n), last: !nextOf(n) } : { first: n === 0, last: !nextOf(n), open: !nextOf(n) && !isOver }"
              :data-state="visit.step.state"
              :aria-pressed="n + 1 === selected"
              :aria-current="isLast(n) && !isOver ? 'step' : undefined"
              @click="$emit('select', n + 1)"
            >
              <span class="node" :data-kind="visit.kind"><svg viewBox="0 0 16 16"><path :d="SHAPES[visit.step.state]" /></svg></span>
              <strong>{{ shortName(visit) }}<span class="sr">, </span></strong>
              <span class="note">{{ note(visit) }}<span class="sr">, {{ hidden(visit, n) }}</span></span>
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
