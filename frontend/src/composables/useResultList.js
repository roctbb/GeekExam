import { ref, onMounted, onUnmounted } from 'vue'
import { io } from 'socket.io-client'
import { createLiveRefresh } from '../utils/liveRefresh'

export function useResultList(fetchResults, room, initialData = []) {
  const results = ref(initialData), loading = ref(true), refreshing = ref(false), error = ref('')
  const socket = io({ path: '/socket.io', transports: ['websocket'], autoConnect: false })
  const live = createLiveRefresh({
    socket, room, subscribeFirst: true, shouldPoll: () => false, pollOnError: false,
    fetchSnapshot: async () => (await fetchResults()).data,
    applySnapshot: value => { results.value = value },
    onBusy: value => { refreshing.value = value },
    onError: failure => {
      loading.value = false
      error.value = failure ? 'Не удалось обновить результаты. Проверьте соединение и повторите.' : ''
    },
  })
  onMounted(() => {
    socket.on('attempt_list_updated', live.refresh)
    live.start()
  })
  onUnmounted(() => {
    socket.off('attempt_list_updated', live.refresh)
    live.stop()
  })
  return { results, loading, refreshing, error, refresh: live.refresh }
}
