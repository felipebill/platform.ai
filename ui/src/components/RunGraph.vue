<script setup lang="ts">
import { computed } from 'vue'
import { type Around, type Drawing, kindName, type Side, type StepStatus } from '../graph'

const props = defineProps<{ drawing: Drawing; isOver: boolean; selected: string | undefined }>()
defineEmits<{ select: [step: string] }>()

// In pixels. The boxes take the width that the two sides leave, so only the sides have a fixed one.
const BOX = 76
const GAP = 40
const LANE = 14
const LABEL = 62
const END = 30
const SIDES: Side[] = ['left', 'right']

const statusText = (status: StepStatus) =>
  status === 'none' ? (props.isOver ? 'did not run' : 'not yet') : status === 'waiting' ? 'waits for you' : status

const end = computed(() => props.drawing.boxes.length)
const top = (row: number) => row * (BOX + GAP)
const height = computed(() => top(end.value) + END)
const lineWidth = (side: Side) => props.drawing.lanes[side] * LANE + 6
const sideWidth = (side: Side) => (props.drawing.lanes[side] ? lineWidth(side) + LABEL : 0)
const middle = (row: number) => top(row) + (row === end.value ? END : BOX) / 2

/**
 * From the edge of a box, by its lane, to the edge of another box. It is written from its tip, so that
 * the dashes of the arrows that share a lane are in the same places.
 */
function path({ from, to, side, lane }: Around): string {
  const down = to > from ? 1 : -1
  const at = (x: number) => (side === 'left' ? lineWidth(side) - x : x)
  const start = middle(from) + down * 10
  const stop = middle(to) - (to === end.value ? 0 : down * 10)
  const far = at((lane + 1) * LANE)
  const near = at((lane + 1) * LANE - 6)
  return `M${at(3)} ${stop}H${near}Q${far} ${stop} ${far} ${stop - down * 6}V${start + down * 6}Q${far} ${start} ${near} ${start}H${at(0)}`
}

const sides = computed(() =>
  SIDES.map((side) => {
    const arrows = props.drawing.around.filter((arrow) => arrow.side === side)
    // The ones of the run are drawn over the others.
    return { side, arrows: arrows.sort((a, b) => Number(a.wasTaken) - Number(b.wasTaken)) }
  }).filter(({ arrows }) => arrows.length),
)
const labelStyle = ({ from, to, side }: Around) => ({
  [side]: 0,
  width: `${LABEL}px`,
  ...(to > from ? { top: `${middle(from) + 2}px` } : { bottom: `${height.value - middle(from) + 2}px` }),
})
</script>

<template>
  <div class="graph" :style="{ height: `${height}px`, paddingLeft: `${sideWidth('left')}px`, paddingRight: `${sideWidth('right')}px` }">
    <svg v-for="{ side, arrows } in sides" :key="side" :width="lineWidth(side)" :height="height" :style="{ [side]: `${LABEL}px` }" aria-hidden="true">
      <defs>
        <marker v-for="on in [false, true]" :id="`tip-${side}-${on}`" :key="`${on}`" viewBox="0 0 8 8" refX="5" refY="4" markerWidth="8" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto-start-reverse">
          <path d="M0 0l8 4-8 4z" class="tip" :class="{ on }" />
        </marker>
      </defs>
      <path v-for="arrow in arrows" :key="`${arrow.from}-${arrow.to}`" class="arrow" :class="{ on: arrow.wasTaken }" :d="path(arrow)" :marker-start="`url(#tip-${side}-${arrow.wasTaken})`" />
    </svg>
    <template v-for="{ side, arrows } in sides" :key="side">
      <span v-for="arrow in arrows" :key="`${arrow.from}-${arrow.to}`" class="arrow-label" :class="[side, { on: arrow.wasTaken }]" :style="labelStyle(arrow)" aria-hidden="true">{{ arrow.label }}</span>
    </template>
    <span v-for="arrow in drawing.straight" :key="arrow.from" class="straight" :class="{ on: arrow.wasTaken }" :style="{ top: `${top(arrow.from) + BOX}px`, height: `${GAP}px`, left: `${sideWidth('left')}px`, right: `${sideWidth('right')}px` }" aria-hidden="true"><span>{{ arrow.label }}</span></span>
    <ol>
      <li v-for="box in drawing.boxes" :key="box.name" :style="{ height: `${BOX}px`, marginBottom: `${GAP}px` }">
        <!-- A step that did not run has nothing to open. -->
        <component
          :is="box.times ? 'button' : 'div'"
          class="step"
          :data-kind="box.kind"
          :data-status="box.status"
          :aria-current="box.isCurrent ? 'step' : undefined"
          :aria-pressed="box.times ? selected === box.name : undefined"
          @click="box.times && $emit('select', box.name)"
        >
          <strong>{{ box.name }}<span v-if="box.times > 1" class="times"><span aria-hidden="true">×{{ box.times }}</span><span class="sr">, ran {{ box.times }} times</span></span></strong>
          <span class="kind"><span class="sr">, </span>{{ kindName(box.kind) }}</span>
          <span class="status"><span class="sr">, </span>{{ statusText(box.status) }}</span>
        </component>
      </li>
    </ol>
    <span class="end" :style="{ height: `${END}px` }" aria-hidden="true">End</span>
  </div>
</template>
