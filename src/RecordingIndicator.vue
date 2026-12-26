<script setup lang="ts">
import { ref } from "vue";
import { listen, emitTo } from "@tauri-apps/api/event";
import { X, LoaderCircle } from "lucide-vue-next";

const state = ref({ phase: "starting", rms: 0, elapsed: 0, text: "", error: "", top: false });
const bars = ref<number[]>(Array(26).fill(0));
listen<typeof state.value>("recording-state", e => {
  state.value = e.payload;
  if (state.value.phase === "starting") bars.value.fill(0);
  else bars.value = [...bars.value.slice(1), Math.sqrt(state.value.rms)];
});
</script>

<template>
  <div class="stage" :class="{ top: state.top }">
    <div class="panel" :class="{ expanded: state.text || state.error }">
      <div v-if="state.error || state.text" class="caption" dir="auto">{{ state.error || state.text.slice(-94) }}</div>
      <div v-if="!state.error" class="row">
        <template v-if="state.phase === 'finishing'">
          <LoaderCircle :size="15" class="spinner" /> Распознаю…
        </template>
        <template v-else>
          <i class="dot"></i>
          <div class="bars"><i v-for="(v,i) in bars" :key="i" :style="{ height: (3 + 19 * v) + 'px' }" /></div>
          <time>{{ Math.floor(state.elapsed / 60) }}:{{ String(Math.floor(state.elapsed % 60)).padStart(2, "0") }}</time>
        </template>
        <button aria-label="Отменить диктовку" @click="emitTo('main', 'dictation-action', 'cancel')"><X :size="15" /></button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.stage { height: 100%; display: grid; align-items: end; justify-items: center; padding-bottom: 5px; user-select: none; }
.stage.top { align-items: start; padding-top: 5px; }
.panel { background: var(--bg-1); border-radius: 22px; color: var(--text-0); border: 1px solid var(--border-strong); max-width: 425px; font-size: 13px; overflow: hidden; }
.expanded { border-radius: 15px; }
.row, .bars, button { display: flex; align-items: center; justify-content: center; }
.row { gap: 12px; height: 41px; padding: 0 10px 0 16px; }
.dot { height: 8px; width: 8px; background: var(--red); border-radius: 50%; }
.bars { gap: 2px; }
.bars i { width: 3px; background: var(--accent-text); border-radius: 2px; transition: height 80ms; }
time { font-variant-numeric: tabular-nums; color: var(--text-1); }
button { border: 0; border-radius: 50%; cursor: pointer; background: var(--bg-3); padding: 4px; }
button:hover { color: var(--red-text); }
.caption { padding: 9px 16px 3px; line-height: 18px; max-height: 66px; overflow: hidden; overflow-wrap: anywhere; }
.caption:only-child { padding-bottom: 9px; max-height: 108px; }
.spinner { animation: spin 1s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
</style>
