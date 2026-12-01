<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import Icon from "./Icon.vue";
import WifiHistory from "./WifiHistory.vue";
import ActionMenu from "./ActionMenu.vue";
import { initializeTheme, useTheme } from "./useTheme";

const { isDark, toggleTheme } = useTheme();
const stopTheme = initializeTheme();

const me = ref(null),
  ready = ref(false),
  rooms = ref([]),
  currentData = ref(null),
  selectedId = ref("");
const lastLoadedAt = ref(0),
  clock = ref(Date.now());
const freshData = computed(() => clock.value - lastLoadedAt.value <= 20000);
const current = computed(() => {
  const data = currentData.value;
  if (!data || freshData.value) return data;
  return {
    ...data,
    status: "unknown",
    devices: data.devices.map((device) => ({ ...device, presence: "unknown" })),
    routers: data.routers.map((router) => ({ ...router, status: "unknown" })),
  };
});
const tab = ref("students"),
  search = ref(""),
  filter = ref("online"),
  error = ref(""),
  notice = ref(""),
  busy = ref(false);
const dialog = ref(null),
  form = ref({}),
  users = ref([]),
  enrollment = ref(null),
  events = ref([]);
const ownDevices = ref([]);
const journal = ref({ page: 1, page_size: 20, pages: 1, total: 0, until: "" });
const journalGroup = ref("actions"),
  journalSize = ref(20),
  journalBusy = ref(false),
  journalError = ref("");
let journalRequest = 0;
const journalRange = computed(() =>
  journal.value.total
    ? `${(journal.value.page - 1) * journal.value.page_size + 1}–${Math.min(journal.value.page * journal.value.page_size, journal.value.total)} из ${journal.value.total}`
    : "Нет событий",
);
const portalRouter =
  window.location.pathname.match(/^\/connect\/([a-zA-Z0-9-]{1,36})\/?$/)?.[1] ||
  "";
const networkLogin = ref(null),
  networkState = ref(null),
  connecting = ref(false),
  networkError = ref(""),
  loginRedirecting = ref(false);
const networkPhase = ref('Проверяем вход…');
let networkEvents, networkDeadline, networkAbort, identityCheckedAt = 0, roomsCheckedAt = 0, networkTimedOut = false;
function stopNetworkEvents() { networkEvents?.close(); networkEvents = null; }
function acceptNetworkState(state) {
  networkState.value = state;
  networkError.value = '';
  lastLoadedAt.value = clock.value = Date.now();
  networkPhase.value = state.state === 'authenticated' ? 'Применяем доступ на роутере…' : 'Подтверждаем устройство…';
  if (state.access_confirmed) { clearTimeout(networkDeadline); stopNetworkEvents(); }
}
function watchNetwork(loginId, generation) {
  stopNetworkEvents();
  if (typeof EventSource === 'undefined') return;
  networkEvents = new EventSource(`/api/v1/network-login/${loginId}/events`);
  networkEvents.addEventListener('status', event => {
    if (generation !== accountGeneration || loginId !== networkLogin.value) return;
    try { acceptNetworkState(JSON.parse(event.data)); } catch {}
  });
  networkEvents.onerror = () => { stopNetworkEvents(); }; // HTTP polling recovers a lost stream.
}
const networkConnected = computed(() => {
  const state = networkState.value;
  return state?.access_confirmed && freshData.value;
});
const connectionProblem = computed(() => {
  if (networkError.value) return networkError.value;
  const state = networkState.value;
  if (state?.state === "expired") return "Время входа истекло.";
  if (state?.device?.presence === "offline") return "Устройство отключилось от Wi-Fi.";
  if (["error", "unknown", "observe", "not_enrolled"].includes(state?.router?.status))
    return "Роутер не подтвердил доступ.";
  if (state?.state === "authenticated" && state.router?.status === "applied" && state.device?.profile === "bootstrap")
    return "Доступ к сети не предоставлен.";
  return "";
});
function signInToNetwork() {
  if (loginRedirecting.value) return;
  loginRedirecting.value = true;
  window.location.replace(`/auth/login?network=${encodeURIComponent(portalRouter)}`);
}
async function connectNetwork() {
  if (!me.value || !portalRouter || connecting.value) return;
  const generation = accountGeneration;
  stopNetworkEvents(); clearTimeout(networkDeadline); networkAbort?.abort();
  networkAbort = new AbortController();
  const control = networkAbort;
  networkDeadline = setTimeout(() => {
    networkTimedOut = true; control.abort(); stopNetworkEvents();
    networkError.value = 'Подключение заняло больше 30 секунд. Повторите попытку; если это повторяется, сообщите преподавателю.';
  }, 30000);
  networkTimedOut = false;
  networkPhase.value = 'Подтверждаем устройство…';
  connecting.value = true;
  networkError.value = "";
  networkLogin.value = null;
  networkState.value = null;
  try {
    const proof = await api("/api/v1/network-login/start", {
      method: "POST",
      body: JSON.stringify({ router_id: portalRouter }),
      signal: control.signal,
    });
    if (generation !== accountGeneration) return;
    let response;
    // A newly joined device may precede the agent's next five-second cloud sample.
    for (let attempt = 0; attempt < 4; attempt++) {
      response = await fetch(proof.url, {
        method: "POST",
        credentials: "omit",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: proof.token, ...(proof.challenge ? { challenge: proof.challenge } : {}) }),
        signal: AbortSignal.any([control.signal, AbortSignal.timeout(10000)]),
      });
      if (response.ok || ![409, 503].includes(response.status) || attempt === 3)
        break;
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
    if (!response.ok)
      throw new Error(
        "Не удалось подтвердить устройство. Проверьте подключение к ученическому Wi-Fi и повторите вход.",
      );
    if (generation !== accountGeneration) return;
    networkLogin.value = proof.id;
    await refreshNetworkState(proof.id, generation);
    if (!networkConnected.value) watchNetwork(proof.id, generation);
  } catch (e) {
    clearTimeout(networkDeadline);
    if (e.status === 401) {
      signInToNetwork();
      return;
    }
    if (generation !== accountGeneration) return;
    networkError.value =
      e.name === 'AbortError' || e.name === 'TimeoutError' ? 'Не удалось дождаться подтверждения сети. Повторите подключение.' :
      e instanceof TypeError
        ? "Не удалось связаться с Guard. Проверьте подключение к ученическому Wi-Fi и повторите попытку."
        : e.message;
  } finally {
    if (generation === accountGeneration) connecting.value = false;
  }
}
async function refreshNetworkState(loginId, generation) {
  if (networkTimedOut) return;
  const state = await api(`/api/v1/network-login/${loginId}`);
  if (generation !== accountGeneration || networkLogin.value !== loginId) return;
  acceptNetworkState(state);
}
let interval,
  reading = false,
  reloadQueued = false,
  accountGeneration = 0;
const admin = computed(() => me.value?.role === "admin");
const availableRooms = computed(() => rooms.value.filter((room) => !room.router_count));
const onlineDevices = computed(() =>
  (current.value?.devices || []).filter((device) => device.presence === "online"),
);
const onlineStudents = computed(() => {
  const byId = new Map();
  for (const device of onlineDevices.value) {
    if (device.user?.role !== "student") continue;
    if (!byId.has(device.user.id)) {
      byId.set(device.user.id, { ...device.user, devices: [] });
    }
    byId.get(device.user.id).devices.push(device);
  }
  return [...byId.values()].sort((first, second) => first.name.localeCompare(second.name, "ru"));
});
const query = computed(() => search.value.trim().toLocaleLowerCase("ru"));
const visibleStudents = computed(() =>
  onlineStudents.value.filter((student) => student.name.toLocaleLowerCase("ru").includes(query.value)),
);
const freshRouterCount = computed(() => (current.value?.routers || []).filter(
  (router) => router.status !== "unknown" && router.status !== "not_enrolled",
).length);
const connectionStatus = computed(() => {
  const routerCount = current.value?.routers.length;
  if (!routerCount) return "Роутер не настроен";
  if (!freshRouterCount.value) return "Нет свежих данных о подключениях";
  if (freshRouterCount.value < routerCount) return "Данные получены не от всех роутеров";
  return "Обновление каждые 5 сек.";
});
const policyStatus = computed(() => {
  const routers = current.value?.routers || [];
  if (routers.length === 1) return routers[0].status;
  return current.value?.status;
});
const visible = computed(() =>
  (current.value?.devices || []).filter((device) => {
    const matchesSearch = !query.value ||
      [device.name, device.ip, device.mac, device.user?.name, device.router_name].some((value) =>
        value?.toLocaleLowerCase("ru").includes(query.value),
      );
    if (!matchesSearch) return false;
    if (filter.value === "all") return true;
    if (filter.value === "unbound") return device.presence === "online" && !device.user;
    return device.presence === filter.value;
  }),
);
const stateNames = {
  applied: "Правила подтверждены",
  partial: "Применено частично",
  pending: "Ожидает применения",
  not_enrolled: "Агент не подключён",
  unknown: "Нет свежих данных",
  error: "Ошибка применения",
  observe: "Только наблюдение",
  empty: "Роутер не настроен",
};
const profileNames = {
  full: "Полный интернет",
  platform_only: "Учебные сервисы",
  bootstrap: "Только вход",
};
const presenceNames = {
  online: "В сети",
  offline: "Отключено",
  unknown: "Данные устарели",
};
const errorNames = {
  forbidden: "Недостаточно прав для этого действия.",
  admin_required: "Это действие доступно администратору.",
  version_conflict:
    "Настройки уже изменились. Данные обновлены — повторите действие.",
  conflict_refresh_required:
    "Данные изменились одновременно с запросом. Повторите действие.",
  fresh_device_confirmation_required:
    "Устройство переподключилось или данные устарели. Обновите список.",
  identity_refresh_required:
    "Нужно обновить вход пользователя через Coding Projects.",
  active_student_session_required: "Действующая сессия ученика не найдена.",
  member_role_mismatch: "Роль выбранного пользователя не соответствует списку.",
  public_resource_ip_required: "Для сервиса нужен публичный IPv4-адрес.",
  sso_not_configured: "Вход через Coding Projects ещё не настроен.",
  network_login_not_configured: "Вход в эту сеть ещё не настроен.",
  router_unavailable:
    "Нет свежих данных от роутера. Сообщите преподавателю: нужно проверить связь роутера с Guard.",
  room_already_has_router: "В этом кабинете уже есть роутер.",
  student_network_required: "Подключитесь к ученическому Wi-Fi.",
  too_many_login_attempts: "Слишком много попыток входа. Подождите минуту.",
};
function date(value) {
  return value
    ? new Date(value).toLocaleString("ru", {
        hour: "2-digit",
        minute: "2-digit",
        day: "2-digit",
        month: "short",
      })
    : "Нет данных";
}
function roomViewKey() {
  const user = me.value;
  if (!user || portalRouter || !["admin", "teacher"].includes(user.role)) return "";
  return `geekguard:room-view:${user.id}:${user.role}`;
}
function resetJournal(page = 1) {
  journalRequest++;
  events.value = [];
  journal.value = { page, page_size: journalSize.value, pages: 1, total: 0, until: "" };
  journalBusy.value = false;
  journalError.value = "";
}
function setRoomView(view = {}) {
  selectedId.value = typeof view.roomId === "string" ? view.roomId : "";
  tab.value = ["students", "devices", "settings", "audit"].includes(view.tab) ? view.tab : "students";
  search.value = typeof view.search === "string" ? view.search : "";
  filter.value = ["online", "unbound", "all", "offline", "unknown"].includes(view.filter)
    ? view.filter
    : "online";
  journalGroup.value = ["actions", "reports", "all"].includes(view.journalGroup)
    ? view.journalGroup
    : "actions";
  journalSize.value = [20, 50, 100].includes(view.journalSize) ? view.journalSize : 20;
  resetJournal(Number.isSafeInteger(view.journalPage) && view.journalPage > 0 ? view.journalPage : 1);
}
function restoreRoomView() {
  const key = roomViewKey();
  if (!key) return;
  try {
    setRoomView(JSON.parse(window.sessionStorage.getItem(key)) ?? {});
  } catch {
    // The dashboard also works with unavailable or corrupt browser storage.
  }
}
watch([selectedId, tab, search, filter, journalGroup, journalSize, () => journal.value.page], () => {
  const key = roomViewKey();
  if (!key || !selectedId.value) return;
  try {
    window.sessionStorage.setItem(key, JSON.stringify({
      roomId: selectedId.value,
      tab: tab.value,
      search: search.value,
      filter: filter.value,
      journalGroup: journalGroup.value,
      journalSize: journalSize.value,
      journalPage: journal.value.page,
    }));
  } catch {
    // Storage availability must not affect the current view.
  }
});
function clearAccount() {
  stopNetworkEvents(); clearTimeout(networkDeadline); networkAbort?.abort(); identityCheckedAt = 0; roomsCheckedAt = 0;
  accountGeneration++;
  me.value = null;
  currentData.value = null;
  rooms.value = [];
  setRoomView();
  ownDevices.value = [];
  networkLogin.value = null;
  networkState.value = null;
  connecting.value = false;
  networkError.value = "";
  users.value = [];
  dialog.value = null;
  enrollment.value = null;
  error.value = "";
  notice.value = "";
}
async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: "same-origin",
    cache: "no-store",
    signal: AbortSignal.timeout(8000),
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(me.value?.csrf_token ? { "X-CSRF-Token": me.value.csrf_token } : {}),
      ...options.headers,
    },
  });
  const result = await response.json().catch(() => ({ error: "server_error" }));
  if (!response.ok) {
    if (response.status === 401) clearAccount();
    const failure = new Error(
      errorNames[result.error] ||
        (response.status === 401
          ? "Войдите через Coding Projects."
          : `Запрос не выполнен: ${result.error || response.status}`),
    );
    failure.status = response.status;
    throw failure;
  }
  return result;
}
async function load() {
  if (!me.value) return;
  if (reading) {
    reloadQueued = true;
    return;
  }
  reading = true;
  const generation = accountGeneration;
  const loginId = networkLogin.value;
  try {
    const identity = Date.now() - identityCheckedAt < 60000 ? me.value : await api("/api/me");
    if (identity !== me.value) identityCheckedAt = Date.now();
    if (generation !== accountGeneration) return;
    if (identity.id !== me.value.id || identity.role !== me.value.role) {
      clearAccount();
      me.value = identity;
      restoreRoomView();
      if (portalRouter) void connectNetwork();
      else reloadQueued = true;
      return;
    }
    me.value = identity;
    if (portalRouter) {
      if (!networkTimedOut && loginId && networkLogin.value === loginId && !connecting.value && (!networkConnected.value || Date.now() - lastLoadedAt.value >= 10000))
        await refreshNetworkState(loginId, generation);
      return;
    }
    if (me.value.role === "student") {
      const own = await api("/api/v1/my-network");
      if (generation === accountGeneration) {
        ownDevices.value = own.items;
        lastLoadedAt.value = clock.value = Date.now();
      }
      return;
    }
    const list = rooms.value.length && Date.now() - roomsCheckedAt < 30000 ? { items: rooms.value } : await api("/api/v1/rooms");
    if (list.items !== rooms.value) roomsCheckedAt = Date.now();
    if (generation !== accountGeneration) return;
    rooms.value = list.items;
    if (!rooms.value.some((r) => r.id === selectedId.value)) {
      if (selectedId.value) {
        setRoomView();
        currentData.value = null;
        dialog.value = null;
      }
      selectedId.value = rooms.value[0]?.id || "";
    }
    const roomId = selectedId.value;
    if (roomId) {
      const details = await api(`/api/v1/rooms/${roomId}`);
      if (generation !== accountGeneration || roomId !== selectedId.value)
        return;
      const openJournal = currentData.value?.id !== roomId && tab.value === "audit";
      currentData.value = details;
      lastLoadedAt.value = clock.value = Date.now();
      if (openJournal) await loadJournal(journal.value.page, true);
    } else currentData.value = null;
  } catch (e) {
    if (portalRouter && e.status === 401) signInToNetwork();
    if (generation === accountGeneration) {
      if (!portalRouter) error.value = e.message;
      else if (loginId && networkLogin.value === loginId) {
        networkState.value = null;
        networkError.value = "Не удалось проверить доступ к сети.";
      }
    }
  } finally {
    reading = false;
    if (reloadQueued) {
      reloadQueued = false;
      void load();
    }
  }
}
async function refreshRoom() {
  roomsCheckedAt = 0;
  await load();
  if (tab.value === "audit") await loadJournal(journal.value.page, true);
}
async function changeRoom(id) {
  resetJournal();
  dialog.value = null;
  selectedId.value = id;
  currentData.value = null;
  tab.value = "students";
  search.value = "";
  filter.value = "online";
  await load();
  if (tab.value === "audit") await loadJournal(1, true);
}
async function changeJournalPage(page) {
  await loadJournal(page);
  if (!journalError.value) {
    await nextTick();
    document.querySelector(".audit-panel")?.scrollIntoView({ block: "start" });
  }
}
async function loadJournal(page = 1, refresh = false) {
  const roomId = selectedId.value;
  if (!roomId || !me.value) return;
  const requestId = ++journalRequest;
  journalBusy.value = true;
  journalError.value = "";
  const params = new URLSearchParams({
    page: String(page),
    page_size: String(journalSize.value),
    group: journalGroup.value,
  });
  if (!refresh && journal.value.until) params.set("until", journal.value.until);
  try {
    const result = await api(`/api/v1/rooms/${roomId}/audit?${params}`);
    if (requestId !== journalRequest || roomId !== selectedId.value) return;
    events.value = result.items;
    journal.value = result;
  } catch (e) {
    if (requestId === journalRequest) journalError.value = e.message;
  } finally {
    if (requestId === journalRequest) journalBusy.value = false;
  }
}
function deviceActions(device) {
  return [
    device.has_binding_history && { key: "history", label: "История Wi-Fi" },
    device.presence === "online" && {
      key: "binding",
      label: device.session_id
        ? "Сменить пользователя"
        : "Привязать пользователя",
    },
    device.user?.role === "student" && {
      key: "access",
      label: "Доступ ученика",
    },
    device.student_rule && {
      key: "removeAccess",
      label: "Снять правило ученика",
    },
    device.session_id && { key: "revoke", label: "Отозвать привязку" },
    admin.value && { key: "override", label: "Исключение устройства" },
    admin.value &&
      device.override && { key: "removeOverride", label: "Удалить исключение" },
  ].filter(Boolean);
}
function deviceAction(key, device) {
  if (key === "removeAccess") return removeAccess(device);
  if (key === "removeOverride") return removeOverride(device);
  if (key === "revoke") return revoke(device);
  return open(key, device);
}
async function act(fn, message) {
  busy.value = true;
  error.value = "";
  notice.value = "";
  try {
    await fn();
    notice.value = message;
    dialog.value = null;
    await load();
    if (tab.value === "audit") await loadJournal(1, true);
    if (portalRouter) await connectNetwork();
  } catch (e) {
    error.value = e.message;
    await load();
  } finally {
    busy.value = false;
  }
}
async function toggleRestriction() {
  const room = current.value;
  await act(
    () =>
      api(`/api/v1/rooms/${room.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          version: room.version,
          manual_restriction: !room.manual_restriction,
        }),
      }),
    "Режим доступа сохранён.",
  );
}
async function open(kind, item) {
  error.value = "";
  enrollment.value = null;
  if (kind === "history") {
    form.value = { device: item };
    dialog.value = kind;
    return;
  }
  if (kind === "proof") {
    try {
      form.value = {
        router: item,
        ...(await api(`/api/v1/routers/${item.id}/browser-proof`)),
      };
      dialog.value = kind;
    } catch (e) {
      error.value = e.message;
    }
    return;
  }
  if (kind === "members" || kind === "binding") {
    if (admin.value) {
      try {
        users.value = (await api("/api/v1/users")).items;
      } catch (e) {
        error.value = e.message;
        return;
      }
    } else
      users.value = [
        ...(current.value.students || []).map((u) => ({
          ...u,
          role: "student",
        })),
        me.value,
      ];
  }
  form.value =
    kind === "room"
      ? { name: "", description: "" }
      : kind === "router"
        ? { name: "", interface: "Bridge1", segment_name: "Учебная сеть" }
        : kind === "members"
          ? {
              teacher_ids: [...current.value.teacher_ids],
              student_ids: current.value.students.map((student) => student.id),
              version: current.value.version,
            }
          : kind === "resources"
            ? {
                endpoints: current.value.resources
                  .map((r) => `${r.ip}:${r.port}`)
                  .join("\n"),
              }
            : kind === "binding"
              ? { device: item, user_id: "", confirmed: false }
              : kind === "access"
                ? { device: item, profile: "full", minutes: 10, reason: "" }
                : kind === "override"
                  ? {
                      device: item,
                      reason: item.override?.reason || "",
                      minutes: 0,
                    }
                  : kind === "move"
                    ? { router: item, room_id: availableRooms.value[0]?.id || "" }
                    : {};
  dialog.value = kind;
}
async function save() {
  const f = form.value,
    room = current.value,
    kind = dialog.value;
  await act(
    async () => {
      if (kind === "history") {
    form.value = { device: item };
    dialog.value = kind;
    return;
  }
  if (kind === "proof") {
        await api(`/api/v1/routers/${f.router.id}/browser-proof`, {
          method: "PUT",
          body: JSON.stringify({
            origin: f.origin,
            enabled: f.enabled,
            version: f.version,
          }),
        });
      } else if (kind === "room") {
        const created = await api("/api/v1/rooms", {
          method: "POST",
          body: JSON.stringify({ name: f.name, description: f.description }),
        });
        selectedId.value = created.id;
        currentData.value = null;
        setTab("settings");
        filter.value = "online";
      } else if (kind === "router") {
        await api("/api/v1/routers", {
          method: "POST",
          body: JSON.stringify({
            name: f.name,
            room_id: room.id,
            segments: [
              {
                name: f.segment_name,
                interface: f.interface,
                purpose: "student",
              },
            ],
          }),
        });
      } else if (kind === "members") {
        await api(`/api/v1/rooms/${room.id}/members`, {
          method: "PUT",
          body: JSON.stringify({
            version: f.version,
            teacher_ids: f.teacher_ids,
            student_ids: f.student_ids,
          }),
        });
      } else if (kind === "resources") {
        const resources = f.endpoints
          .split("\n")
          .filter((x) => x.trim())
          .map((line) => {
            const [ip, port] = line.trim().split(":");
            return { ip, port: Number(port) };
          });
        await api(`/api/v1/rooms/${room.id}`, {
          method: "PATCH",
          body: JSON.stringify({ version: room.version, resources }),
        });
      } else if (kind === "binding") {
        await api(`/api/v1/devices/${f.device.id}/binding`, {
          method: "POST",
          body: JSON.stringify({
            user_id: Number(f.user_id),
            epoch: f.device.epoch,
            confirmed: f.confirmed,
          }),
        });
      } else if (kind === "access") {
        await api(`/api/v1/sessions/${f.device.session_id}/access`, {
          method: "PUT",
          body: JSON.stringify({
            profile: f.profile,
            seconds: Number(f.minutes) * 60,
            reason: f.reason,
          }),
        });
      } else if (kind === "override") {
        await api(`/api/v1/devices/${f.device.id}/override`, {
          method: "PUT",
          body: JSON.stringify({
            reason: f.reason,
            seconds: Number(f.minutes) ? Number(f.minutes) * 60 : null,
          }),
        });
      } else if (kind === "move") {
        await api(`/api/v1/routers/${f.router.id}`, {
          method: "PATCH",
          body: JSON.stringify({
            version: f.router.version,
            room_id: f.room_id,
          }),
        });
      }
    },
    kind === "proof"
      ? "Настройка автопривязки сохранена. Проверьте доступность локального агента в сети кабинета."
      : "Изменение сохранено. Ожидается подтверждение агента.",
  );
}
async function enroll(router) {
  busy.value = true;
  error.value = "";
  try {
    enrollment.value = await api(`/api/v1/routers/${router.id}/enrollment`, {
      method: "POST",
    });
    dialog.value = "enroll";
  } catch (e) {
    error.value = e.message;
  } finally {
    busy.value = false;
  }
}
async function removeAccess(device) {
  await act(
    () =>
      api(`/api/v1/sessions/${device.session_id}/access`, { method: "DELETE" }),
    "Индивидуальное правило отозвано.",
  );
}
async function removeOverride(device) {
  await act(
    () => api(`/api/v1/devices/${device.id}/override`, { method: "DELETE" }),
    "Исключение устройства отозвано.",
  );
}
async function revoke(device) {
  await act(
    () => api(`/api/v1/sessions/${device.session_id}`, { method: "DELETE" }),
    "Привязка пользователя отозвана.",
  );
}
async function logout() {
  try {
    await api("/auth/logout", { method: "POST" });
    clearAccount();
  } catch (e) {
    error.value = e.message;
  }
}
async function setTab(value) {
  if (tab.value !== value) search.value = "";
  tab.value = value;
  if (value === "audit") await loadJournal(1, true);
}
onMounted(async () => {
  try {
    me.value = await api("/api/me");
    identityCheckedAt = Date.now();
    restoreRoomView();
    if (!portalRouter) await load();
  } catch (e) {
    if (portalRouter && e.status === 401) signInToNetwork();
    else if (!e.message.includes("Войдите")) error.value = e.message;
  }
  ready.value = true;
  if (portalRouter && me.value) void connectNetwork();
  interval = setInterval(() => {
    clock.value = Date.now();
    void load();
  }, portalRouter ? 2000 : 5000);
});
onUnmounted(() => {
  clearInterval(interval);
  stopNetworkEvents(); clearTimeout(networkDeadline); networkAbort?.abort();
  stopTheme();
});
</script>

<template>
  <div class="app-shell">
    <header class="global-nav">
      <div class="nav-inner">
        <a class="brand" href="/">Geek<span>Guard</span></a
        ><span v-if="!portalRouter" class="brand-description">Управление доступом</span>
        <div class="nav-account">
          <button
            class="nav-button theme-toggle"
            :aria-label="
              isDark ? 'Включить светлую тему' : 'Включить тёмную тему'
            "
            @click="toggleTheme"
          >
            <Icon :name="isDark ? 'sun' : 'moon'" /><span>{{
              isDark ? "Светлая тема" : "Тёмная тема"
            }}</span>
          </button>
          <div v-if="me" class="account">
            <span class="avatar">{{ me.name[0] }}</span
            ><span class="account-name"
              >{{ me.name
              }}<small v-if="!portalRouter">{{
                admin
                  ? "Администратор"
                  : me.role === "teacher"
                    ? "Преподаватель"
                    : "Ученик"
              }}</small></span
            ><button class="nav-button" aria-label="Выйти" @click="logout">
              <Icon name="logout" />
            </button>
          </div>
        </div>
      </div>
    </header>
    <div
      :class="[
        'workspace',
        { 'no-sidebar': !me || me.role === 'student' || portalRouter },
      ]"
    >
      <aside
        v-if="me && me.role !== 'student' && !portalRouter"
        class="sidebar"
      >
        <div class="sidebar-label">
          Кабинеты <span class="nav-count">{{ rooms.length }}</span>
        </div>
        <div class="room-nav">
          <button
            v-for="room in rooms"
            :key="room.id"
            :class="['room-link', { active: selectedId === room.id }]"
            @click="changeRoom(room.id)"
          >
            <Icon name="room" /><span>Кабинет {{ room.name }}</span>
          </button>
        </div>
        <button v-if="admin" class="sidebar-add" @click="open('room')">
          <Icon name="plus" /> Добавить кабинет
        </button>
      </aside>

      <main class="main">
        <div v-if="me?.demo" class="demo-banner">
          Демонстрационные данные · Реальные роутеры не управляются
        </div>
        <section v-if="portalRouter && (!ready || loginRedirecting || me)" class="empty-state panel">
          <h1>Вход в учебный Wi-Fi</h1>
          <template v-if="connectionProblem">
            <p role="alert">{{ connectionProblem }}</p>
            <button class="button primary" @click="connectNetwork">Повторить подключение</button>
          </template>
          <div v-else role="status">
            <div v-if="networkConnected" class="connection-success">
              <span class="connection-check"><Icon name="check" /></span>
              <h2>Подключено</h2>
            </div>
            <template v-else>
              <div class="connection-spinner" aria-hidden="true"></div>
              <p>{{ networkPhase }}</p>
            </template>
          </div>
        </section>
        <section v-else-if="!ready" class="empty-state">
          <h1>Загрузка Guard…</h1>
        </section>
        <section v-else-if="!me" class="login-screen">
          <div class="login-symbol"><Icon name="router" /></div>
          <h1>Доступ к учебной сети</h1>
          <p v-if="!portalRouter">Кабинеты, подключения учеников и правила доступа к интернету.</p>
          <a
            class="button primary"
            :href="
              portalRouter
                ? `/auth/login?network=${portalRouter}`
                : '/auth/login'
            "
            ><Icon name="login" />Войти через Coding Projects</a
          >
          <p v-if="!portalRouter" class="muted">Используется ваша учётная запись Coding Projects.</p>
        </section>
        <section v-else-if="me.role === 'student'" class="empty-state panel">
          <h1>Мой доступ</h1>
          <p>Ваши устройства с действующей сетевой авторизацией.</p>
          <div class="student-networks">
            <article v-for="device in ownDevices" :key="device.id">
              <strong>{{ device.name || device.ip }}</strong>
              <p>
                {{ presenceNames[freshData ? device.presence : "unknown"] }} ·
                {{ profileNames[device.profile] }}
              </p>
              <small>{{ device.reason }}</small>
            </article>
          </div>
          <p v-if="!ownDevices.length">
            Привязанных устройств пока нет. Обратитесь к преподавателю.
          </p>
        </section>
        <section v-else class="content">
          <div class="page-heading">
            <div>
              <h1>
                {{ current ? `Кабинет ${current.name}` : "Ваши кабинеты" }}
              </h1>
              <p v-if="current?.description">{{ current.description }}</p>
            </div>
            <button class="button" :disabled="busy" @click="refreshRoom">
              <Icon name="refresh" /> Обновить
            </button>
          </div>
          <div v-if="error" class="alert error" role="alert">
            {{ error }}<button @click="error = ''">×</button>
          </div>
          <div v-if="notice" class="alert success" role="status">
            {{ notice }}<button @click="notice = ''">×</button>
          </div>
          <div v-if="!current" class="empty-state panel">
            <div class="empty-icon"><Icon name="room" /></div>
            <h2>Кабинеты ещё не добавлены</h2>
            <p>
              {{
                admin
                  ? "Создайте кабинет, затем добавьте роутер и назначьте преподавателей."
                  : "Администратор назначит вам доступ к кабинетам."
              }}
            </p>
            <button v-if="admin" class="button primary" @click="open('room')">
              Добавить кабинет
            </button>
          </div>
          <template v-else>
            <div class="section-toolbar">
              <nav class="tabs" aria-label="Подключения">
                <button :aria-pressed="tab === 'students'" @click="setTab('students')">
                  Ученики в сети <span>{{ freshRouterCount ? onlineStudents.length : '—' }}</span>
                </button>
                <button :aria-pressed="tab === 'devices'" @click="setTab('devices')">
                  Устройства в сети <span>{{ freshRouterCount ? onlineDevices.length : '—' }}</span>
                </button>
              </nav>
              <nav class="toolbar-actions" aria-label="Кабинет">
                <button class="text-button" :aria-pressed="tab === 'settings'" @click="setTab('settings')">
                  Настройки
                </button>
                <button class="text-button" :aria-pressed="tab === 'audit'" @click="setTab('audit')">
                  Журнал
                </button>
              </nav>
            </div>
            <section class="room-policy" aria-label="Доступ к интернету">
              <div class="policy-control">
                <button
                  :class="['switch', { on: current.manual_restriction }]"
                  role="switch"
                  :aria-checked="current.manual_restriction"
                  aria-label="Учебный режим"
                  :disabled="busy"
                  @click="toggleRestriction"
                ><span></span></button>
                <span>Учебный режим</span>
              </div>
              <span v-if="current.router_count && policyStatus !== 'applied'" class="warning">
                {{ stateNames[policyStatus] }}
              </span>
              <div v-if="current.restrictions.length" class="restriction-tags">
                <span v-for="lock in current.restrictions" :key="lock.id">Контрольная: {{ lock.reason }}</span>
              </div>
            </section>
            <section v-if="tab === 'students'" class="panel">
              <div class="list-toolbar">
                <label class="search">
                  <Icon name="search" />
                  <input v-model="search" aria-label="Поиск учеников" placeholder="Найти ученика" />
                </label>
                <span v-if="freshRouterCount" class="live-note" :class="{ warning: freshRouterCount < current.router_count }">
                  {{ connectionStatus }}
                </span>
              </div>
              <div v-if="visibleStudents.length" class="student-list">
                <details v-for="student in visibleStudents" :key="student.id">
                  <summary>
                    <strong>{{ student.name }}</strong>
                    <span class="muted">Устройств: {{ student.devices.length }}</span>
                  </summary>
                  <ul>
                    <li v-for="device in student.devices" :key="device.id">
                      <span>{{ device.name || device.ip || 'Устройство без имени' }}</span>
                      <span class="muted">{{ profileNames[device.profile] }}</span>
                      <button v-if="device.has_binding_history" class="text-button" @click="open('history', device)">История Wi-Fi</button>
                      <button class="text-button" @click="open('access', device)">Доступ ученика</button>
                    </li>
                  </ul>
                </details>
              </div>
              <p v-else class="table-empty">{{
                !freshRouterCount ? connectionStatus : query ? 'Ученики не найдены' : 'Сейчас нет учеников в сети'
              }}</p>
            </section>
            <section v-else-if="tab === 'devices'" class="panel devices-panel">
              <div class="list-toolbar">
                <label class="search"
                  ><Icon name="search" /><input
                    v-model="search"
                    aria-label="Поиск устройств"
                    placeholder="Пользователь, устройство или IP" /></label
                ><select v-model="filter" aria-label="Фильтр устройств">
                  <option value="online">Подключены</option>
                  <option value="unbound">Онлайн без привязки</option>
                  <option value="all">Все устройства</option>
                  <option value="offline">Отключены</option>
                  <option value="unknown">Данные устарели</option></select
                ><span v-if="freshRouterCount" class="live-note" :class="{ warning: freshRouterCount < current.router_count }">
                  {{ connectionStatus }}
                </span>
              </div>
              <div class="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Устройство / пользователь</th>
                      <th>Состояние</th>
                      <th>Назначенный доступ</th>
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="device in visible" :key="device.id">
                      <td>
                        <div class="device-cell">
                          <span class="device-icon"
                            ><Icon
                              :name="
                                device.name?.includes('Принтер')
                                  ? 'printer'
                                  : 'laptop'
                              "
                          /></span>
                          <div>
                            <strong>{{
                              device.user?.name ||
                              device.name ||
                              "Устройство без имени"
                            }}</strong
                            ><small>{{
                              device.user
                                ? device.name
                                : "Пользователь не привязан"
                            }}</small>
                            <details class="device-details">
                              <summary>Данные подключения</summary>
                              <small class="mono">{{ device.ip || 'IP ещё не определён' }}</small>
                              <small v-if="current.routers.length > 1">{{ device.router_name }}</small>
                            </details>
                          </div>
                        </div>
                      </td>
                      <td>
                        <span :class="['presence', device.presence]"
                          ><span class="small-dot"></span
                          >{{ presenceNames[device.presence] }}</span
                        ><small>{{ date(device.observed_at) }}</small>
                      </td>
                      <td>
                        <span :class="['access-badge', device.profile]">{{
                          profileNames[device.profile]
                        }}</span
                        ><small class="reason">{{ device.reason }}</small>
                      </td>
                      <td>
                        <ActionMenu
                          :items="deviceActions(device)"
                          :disabled="busy"
                          :label="`Действия: ${device.user?.name || device.name || device.ip || device.mac}`"
                          @select="deviceAction($event, device)"
                        />
                      </td>
                    </tr>
                    <tr v-if="!visible.length">
                      <td colspan="4" class="table-empty">
                        {{
                          !freshRouterCount ? connectionStatus : query || filter !== 'online'
                            ? 'По этому запросу устройств нет'
                            : 'Сейчас нет подключённых устройств'
                        }}
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </section>
            <section v-else-if="tab === 'settings'" class="room-settings">
              <div v-if="admin" class="toolbar-actions">
                <button class="button" @click="open('members')">Участники</button>
                <button class="button" @click="open('resources')">Учебные сервисы</button>
              </div>
              <article
                v-for="router in current.routers"
                :key="router.id"
                class="panel router-card"
              >
                <div class="router-card-top">
                  <span class="device-icon"><Icon name="router" /></span
                  ><span :class="['status-badge', router.status]">{{
                    stateNames[router.status]
                  }}</span>
                </div>
                <h2>{{ router.name }}</h2>
                <p>
                  {{ router.model || "Ожидает подключения агента" }}
                  {{ router.firmware }}
                </p>
                <dl>
                  <div>
                    <dt>Последняя связь</dt>
                    <dd>{{ date(router.last_seen) }}</dd>
                  </div>
                  <div>
                    <dt>Версия правил</dt>
                    <dd>
                      {{ router.applied_revision ?? "—" }} /
                      {{ router.desired_revision }}
                    </dd>
                  </div>
                  <div>
                    <dt>Сети</dt>
                    <dd>{{ router.segments.map((s) => s.name).join(", ") }}</dd>
                  </div>
                </dl>
                <p v-if="router.error" class="warning">{{ router.error }}</p>
                <p
                  v-if="
                    router.capabilities.ipv4_filter &&
                    !router.capabilities.connections_revocation
                  "
                  class="capability-note"
                >
                  Поддерживается фильтрация новых IPv4-соединений. Отзыв старых
                  соединений не подтверждён.
                </p>
                <div v-if="admin" class="router-actions">
                  <button class="button" @click="open('proof', router)">
                    Автопривязка GeekExam
                  </button>
                  <button class="button" @click="enroll(router)">
                    Подключить агента</button
                  ><button v-if="availableRooms.length" class="text-button" @click="open('move', router)">
                    Перенести
                  </button>
                </div>
              </article>
              <button
                v-if="admin && !current.router_count"
                class="button primary"
                @click="open('router')"
              >
                <Icon name="plus" />Добавить роутер в кабинет
              </button>
              <p v-else-if="!current.router_count" class="table-empty">Роутер не настроен.</p>
            </section>
            <section
              v-if="tab === 'audit'"
              class="panel audit-panel"
              :aria-busy="journalBusy"
            >
              <div class="journal-toolbar">
                <div>
                  <h2>Журнал кабинета</h2>
                  <p>Входы в сеть, изменения доступа и применение правил.</p>
                </div>
                <button
                  class="button"
                  :disabled="journalBusy"
                  @click="loadJournal(journal.page, true)"
                >
                  <Icon name="refresh" /> Обновить
                </button>
              </div>
              <div class="journal-filters">
                <label
                  >События<select
                    v-model="journalGroup"
                    @change="loadJournal(1, true)"
                  >
                    <option value="actions">Изменения и входы</option>
                    <option value="reports">Подтверждения роутеров</option>
                    <option value="all">Все события</option>
                  </select></label
                >
                <label
                  >На странице<select
                    v-model.number="journalSize"
                    @change="loadJournal(1, true)"
                  >
                    <option :value="20">20</option>
                    <option :value="50">50</option>
                    <option :value="100">100</option>
                  </select></label
                >
                <span class="journal-note"
                  >Новые события появятся после обновления.</span
                >
              </div>
              <p v-if="journalError" class="journal-error" role="alert">
                {{ journalError }}
              </p>
              <div class="audit-list" :class="{ loading: journalBusy }">
                <article v-for="event in events" :key="event.id">
                  <span :class="['event-dot', event.tone]"></span>
                  <div class="event-copy">
                    <strong>{{ event.title }}</strong>
                    <p v-if="event.description">{{ event.description }}</p>
                    <div class="event-meta">
                      <span>Инициатор: {{ event.actor }}</span
                      ><time :datetime="event.created_at">{{
                        new Date(event.created_at).toLocaleString("ru", {
                          day: "2-digit",
                          month: "short",
                          hour: "2-digit",
                          minute: "2-digit",
                          second: "2-digit",
                        })
                      }}</time>
                    </div>
                    <details class="event-technical">
                      <summary>Технические сведения</summary>
                      <code>{{ event.event }}</code
                      ><code v-if="event.details.error">{{
                        event.details.error
                      }}</code>
                    </details>
                  </div>
                </article>
                <p v-if="!events.length" class="table-empty">
                  {{
                    journalBusy
                      ? "Загрузка журнала…"
                      : journalError
                        ? "Журнал недоступен. Повторите загрузку."
                        : "Событий этого типа пока нет."
                  }}
                </p>
              </div>
              <div class="journal-pagination">
                <span aria-live="polite">{{ journalRange }}</span>
                <nav aria-label="Страницы журнала">
                  <button
                    class="button"
                    :disabled="journalBusy || journal.page <= 1"
                    @click="changeJournalPage(journal.page - 1)"
                  >
                    Назад
                  </button>
                  <span
                    >Страница {{ journal.page }} из {{ journal.pages }}</span
                  >
                  <button
                    class="button"
                    :disabled="journalBusy || journal.page >= journal.pages"
                    @click="changeJournalPage(journal.page + 1)"
                  >
                    Далее
                  </button>
                </nav>
              </div>
            </section>
          </template>
        </section>
      </main>
    </div>

    <div v-if="dialog" class="modal-backdrop" @click.self="dialog = null">
      <section
        class="modal"
        role="dialog"
        aria-modal="true"
        :aria-label="
          {
            room: 'Новый кабинет',
            router: 'Новый роутер',
            members: 'Участники кабинета',
            resources: 'Учебные сервисы',
            binding: 'Привязка пользователя',
            access: 'Доступ ученика',
            override: 'Исключение устройства',
            enroll: 'Подключение агента',
            move: 'Перенос роутера',
            history: 'История Wi-Fi',
            proof: 'Автопривязка GeekExam',
          }[dialog]
        "
      >
        <button class="modal-close" aria-label="Закрыть" @click="dialog = null">
          <Icon name="close" />
        </button>
        <div class="eyebrow">GEEKCLASS GUARD</div>
        <h2>
          {{
            {
              room: "Новый кабинет",
              router: "Новый роутер",
              members: "Участники кабинета",
              resources: "Учебные сервисы",
              binding: "Привязка пользователя",
              access: "Доступ ученика",
              override: "Исключение устройства",
              enroll: "Подключение агента",
              move: "Перенос роутера",
              history: "История Wi-Fi",
              proof: "Автопривязка GeekExam",
            }[dialog]
          }}
        </h2>
        <div v-if="error" class="alert error">{{ error }}</div>
        <WifiHistory v-if="dialog === 'history'" :key="form.device.id" :device="form.device" :api="api" />
        <form v-else-if="dialog !== 'enroll'" @submit.prevent="save">
          <template v-if="dialog === 'proof'">
            <p>{{ form.router.name }}</p>
            <label
              >Адрес локального агента HTTPS<input
                v-model="form.origin"
                type="url"
                required
                maxlength="250"
                placeholder="https://lan-409.guard.geekclass.ru:18766"
            /></label>
            <label class="checkbox-label"
              ><input v-model="form.enabled" type="checkbox" />Разрешить
              автоматическое определение устройств</label
            >
            <p class="muted">
              Сначала настройте локальный адрес агента, DNS и доверенный
              TLS-сертификат. Этот адрес должен быть доступен ученикам из сети
              кабинета. Пароль роутера и пароль Coding Projects в браузер не
              передаются.
            </p>
            <p class="muted">
              Настройка применяется только к выбранному роутеру. Первый запрос
              может вызвать разрешение браузера на доступ к локальной сети.
            </p>
          </template>
          <template v-if="dialog === 'room'"
            ><label
              >Название кабинета<input
                v-model="form.name"
                required
                maxlength="100"
                placeholder="Например, 409" /></label
            ><label
              >Описание<input
                v-model="form.description"
                maxlength="500"
                placeholder="Учебная сеть информатики" /></label
          ></template>
          <template v-if="dialog === 'router'"
            ><label
              >Название роутера<input
                v-model="form.name"
                required
                maxlength="100"
                placeholder="Основной роутер" /></label
            ><label
              >Название учебной сети<input
                v-model="form.segment_name"
                required
                maxlength="100" /></label
            ><label
              >Интерфейс учебного сегмента<input
                v-model="form.interface"
                required
                pattern="Bridge[0-9]{1,2}"
            /></label>
            <p class="muted">
              Укажите отдельно подготовленный учебный сегмент. Добавление
              роутера само по себе не меняет его настройки.
            </p></template
          >
          <template v-if="dialog === 'members'">
            <p>
              Выбранные преподаватели могут управлять доступом учеников кабинета
              {{ current.name }}.
            </p>
            <div class="teacher-options">
              <label
                v-for="u in users.filter((u) => u.role === 'teacher')"
                :key="u.id"
                class="checkbox-label"
              >
                <input
                  v-model="form.teacher_ids"
                  type="checkbox"
                  :value="u.id"
                />{{ u.name }}
              </label>
              <p v-if="!users.some((u) => u.role === 'teacher')" class="muted">
                В Coding Projects пока нет пользователей с ролью преподавателя.
              </p>
            </div>
            <p class="muted">
              Администраторы могут управлять всеми кабинетами. Роли назначаются
              в Coding Projects.
            </p>
            <label>
              Ученики<select v-model="form.student_ids" multiple size="5">
                <option v-for="user in users.filter((user) => user.role === 'student')" :key="user.id" :value="user.id">
                  {{ user.name }}
                </option>
              </select>
            </label>
            <p class="muted">
              Ученики появляются автоматически после входа в Wi-Fi.
            </p>
          </template>
          >
          <template v-if="dialog === 'resources'"
            ><label
              >Разрешённые серверы<textarea
                v-model="form.endpoints"
                rows="5"
                required
                placeholder="195.133.49.12:443"
              ></textarea>
            </label>
            <p class="muted">
              Один IPv4 и TCP-порт на строку. Все HTTPS-приложения на
              разрешённом IP будут доступны.
            </p></template
          >
          <template v-if="dialog === 'binding'"
            ><p>{{ form.device.name }} · {{ form.device.ip }}</p>
            <label
              >Пользователь<select v-model="form.user_id" required>
                <option value="" disabled>Выберите пользователя</option>
                <option v-for="u in users" :key="u.id" :value="u.id">
                  {{ u.name }}{{ u.role === "student" ? "" : " · сотрудник" }}
                </option>
              </select></label
            ><label class="checkbox-label"
              ><input type="checkbox" v-model="form.confirmed" required />Я
              проверил, что это устройство выбранного пользователя.</label
            >
            <p class="muted">
              Ручная привязка действует для текущего подключения. Автоматический
              вход через Wi-Fi-портал появится отдельным этапом.
            </p></template
          >
          <template v-if="dialog === 'access'"
            ><p>{{ form.device.user?.name }} · {{ form.device.ip }}</p>
            <label
              >Доступ<select v-model="form.profile">
                <option value="full">Полный интернет</option>
                <option value="platform_only">Только учебные сервисы</option>
              </select></label
            ><label
              >Длительность, минут<input
                type="number"
                v-model="form.minutes"
                required
                min="1"
                max="480" /></label
            ><label
              >Причина<input
                v-model="form.reason"
                required
                maxlength="300"
                placeholder="Например, работа с документацией" /></label
          ></template>
          <template v-if="dialog === 'override'"
            ><p>{{ form.device.name }} · {{ form.device.ip }}</p>
            <label
              >Причина полного доступа<input
                v-model="form.reason"
                required
                maxlength="300"
                placeholder="Например, принтер кабинета" /></label
            ><label
              >Длительность, минут<input
                type="number"
                v-model="form.minutes"
                required
                min="0"
                max="43200"
            /></label>
            <p class="muted">
              0 — до явного отзыва. Исключение действует независимо от
              ученических ограничений и авторизации пользователя.
            </p></template
          >
          <template v-if="dialog === 'move'"
            ><p>{{ form.router.name }}</p>
            <label
              >Кабинет<select v-model="form.room_id" required>
                <option v-for="room in availableRooms" :key="room.id" :value="room.id">
                  Кабинет {{ room.name }}
                </option>
              </select></label
            >
            <p class="muted">
              При переносе текущие привязки пользователей этого роутера будут
              отозваны.
            </p></template
          >
          <footer class="modal-actions">
            <button type="button" class="button" @click="dialog = null">
              Отмена</button
            ><button class="button primary" :disabled="busy">
              {{ busy ? "Сохранение…" : "Сохранить" }}
            </button>
          </footer>
        </form>
        <template v-else
          ><p>
            Одноразовый код связывает агента с выбранным роутером. Действителен
            до {{ date(enrollment.expires_at) }}.
          </p>
          <textarea
            class="enrollment-code"
            readonly
            rows="3"
            :value="enrollment.code"
            aria-label="Одноразовый код агента"
          ></textarea>
          <p class="muted">
            При подключении нового агента прежний машинный ключ будет отозван.
            Код показывается один раз.
          </p>
          <footer class="modal-actions">
            <button class="button primary" @click="dialog = null">
              Готово
            </button>
          </footer></template
        >
      </section>
    </div>
  </div>
</template>
