<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'

const props = defineProps({ device: Object, api: Function })
const hours = ref(6), data = ref(null), error = ref('')
let serial = 0, timer
const labels = { online: 'В сети', offline: 'Вне сети', unknown: 'Нет данных', bound: 'Подтверждена привязка' }
const format = new Intl.DateTimeFormat('ru', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' })
const time = iso => format.format(new Date(iso))
const duration = row => Math.max(0, Date.parse(row.end) - Date.parse(row.start))
const points = computed(() => (data.value?.events || []).slice().reverse())
const eventLabels = { online: 'Обнаружено подключение', offline: 'Обнаружено отключение', bound: 'Подтверждена привязка' }
function position(iso) {
  return (Date.parse(iso) - Date.parse(data.value.start)) * 100 / duration(data.value)
}

async function refresh() {
  const request = ++serial
  try {
    const result = await props.api(`/api/v1/devices/${props.device.id}/wifi-history?hours=${hours.value}`)
    if (request === serial) { data.value = result; error.value = '' }
  } catch (e) {
    if (request === serial) error.value = e.message
  }
}
watch(hours, () => { data.value = null; refresh() })
onMounted(() => { refresh(); timer = setInterval(refresh, 15000) })
onUnmounted(() => { serial++; clearInterval(timer) })
</script>

<template>
  <section class="history">
    <header><strong>{{ device.name || device.ip || device.mac }}</strong>
      <select v-model="hours" aria-label="Период истории Wi-Fi">
        <option :value="1">Последний час</option><option :value="6">Последние 6 часов</option>
        <option :value="24">Последние сутки</option>
      </select>
    </header>
    <p v-if="error" role="alert">{{ error }} <button class="text-button" @click="refresh">Повторить</button></p>
    <template v-if="data">
      <div class="track" role="img" aria-label="Состояние подключения за выбранный период. Время каждого интервала указано ниже.">
        <span v-for="row in data.segments" :key="row.start" :class="row.state"
          :style="{ flexGrow: duration(row) }" :title="`${labels[row.state]} · ${time(row.start)} — ${time(row.end)}`"></span>
        <i v-for="(point, index) in points" :key="index" class="marker" :class="point.kind"
          :style="{ left: position(point.at) + '%' }" :title="`${eventLabels[point.kind]} · ${time(point.at)}`"></i>
      </div>
      <div class="axis"><small>{{ time(data.start) }}</small><small>{{ time(data.end) }}</small></div>
      <ul class="intervals" aria-label="Интервалы наблюдения">
        <li v-for="row in [...data.segments].reverse()" :key="row.start">
          <span><i :class="row.state"></i>{{ labels[row.state] }}</span>
          <time>{{ time(row.start) }} — {{ time(row.end) }}</time>
        </li>
      </ul>
      <template v-if="points.length">
        <h3>События из журнала до начала графика</h3>
        <ul class="intervals"><li v-for="(point, index) in points" :key="index">
          <span>{{ eventLabels[point.kind] }}</span>
          <time>{{ time(point.at) }}</time>
        </li></ul>
      </template>
      <p class="muted">Время указано по наблюдениям агента. «Нет данных» означает, что состояние устройства в этот период неизвестно.</p>
    </template>
    <p v-else-if="!error" role="status">Загружаем историю…</p>
  </section>
</template>

<style scoped>
.history header, .axis, .intervals li { display: flex; align-items: center; justify-content: space-between; gap: .6rem; flex-wrap: wrap; }
.history header { margin-bottom: 1rem; }
.track { position: relative; display: flex; height: 1rem; border-radius: .3rem; overflow: hidden; }
.track span { flex-basis: 0; }
.marker { position: absolute; top: .1rem; bottom: .1rem; width: .4rem; transform: translateX(-50%); outline: 1px solid white; border-radius: 2px; }
.bound { background: #3159a1; }
.online { background: #318868; }
.offline { background: #c86045; }
.unknown { background: repeating-linear-gradient(135deg, #64748b 0 2px, #a9b4c3 2px 5px); }
.axis, time { font-variant-numeric: tabular-nums; }
.axis { margin-top: .25rem; }
.intervals { list-style: none; padding: 0; overflow: auto; max-height: 12rem; }
.intervals li { margin: .3rem 0; }
.intervals i { display: inline-block; width: .65rem; height: .65rem; border-radius: 2px; margin-right: .45rem; }
</style>
