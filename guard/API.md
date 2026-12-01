# Guard API v1

JSON, UTC ISO 8601. Базовый путь `/api/v1`. Ошибка: `{"error":"code"}` с HTTP 400/401/403/404/409. Учитель не получает чужие кабинеты даже по известному ID. Неизвестные поля тела отклоняются. Все пути ниже относятся к Guard.

## Браузер

`GET /auth/login` → CP `/insider/jwt?redirect_url=…` → `GET /auth/callback?state=…&token=…`. JWT HS256: `id` (целое CP ID), `name`, `role` (`student|teacher|admin`), `iat`; возраст до 60 секунд, допустимое опережение до 5 секунд. JWT принимается однократно, state действует 5 минут и связан с browser session. Если настроен audience, он обязателен.

Обязательны `iss:"codingprojects"`, `purpose:"service-login"` и `service_origin`, точно равный настроенному origin Guard. Токен другого сервиса отвергается, даже если подписан общим legacy-ключом SSO. Роль Coding Projects `novice` получает только права `student`.

`GET /api/me` возвращает пользователя и `csrf_token`. Все изменяющие browser-запросы передают `X-CSRF-Token` и cookie HttpOnly/Lax/Secure. `POST /auth/logout` завершает browser session; сетевой logout — отдельный отзыв сетевой сессии.

| Путь | Метод | Доступ / тело |
|---|---|---|
| `/rooms` | GET | Учитель: назначенные кабинеты. Админ: все |
| `/rooms` | POST | Админ: `name, description?, resources?` |
| `/rooms/{id}` | GET | Учитель кабинета / админ: роутеры, устройства, участники, настройки |
| `/rooms/{id}` | PATCH | Учитель/админ: `version, manual_restriction`. Только админ: также `name, description, resources` |
| `/rooms/{id}/members` | PUT | Админ: `version, teacher_ids, student_ids` (полная замена списков) |
| `/rooms/{id}/audit` | GET | Учитель кабинета / админ: последние 100 событий |
| `/users` | GET | Админ: каталог, синхронизированный из CP |
| `/routers` | POST | Админ: `name, room_id, segments:[{name, interface, purpose}]`; только для кабинета без роутера |
| `/routers/{id}` | PATCH | Админ: `version, name?, room_id?`; перенос в кабинет без роутера отзывает сетевые сессии |
| `/routers/{id}/enrollment` | POST | Админ: код однократного подключения, TTL 10 минут |
| `/devices/{id}/binding` | POST | Учитель/админ: `user_id, epoch, confirmed:true, seconds?` (60…28800) |
| `/sessions/{id}` | DELETE | Учитель/админ: отзыв привязки с учётом кабинета/пользователя |
| `/sessions/{id}/access` | PUT | Учитель/админ: `profile:full|platform_only, seconds:15…28800, reason` |
| `/sessions/{id}/access` | DELETE | Учитель/админ: убрать индивидуальное правило ученика |
| `/devices/{id}/override` | PUT | Только админ: `reason, seconds:null|15…2592000`; null — без срока |
| `/devices/{id}/override` | DELETE | Только админ: убрать исключение физического устройства |
| `/my-network` | GET | Текущий пользователь: только свои действующие привязки |

`resources` — массив `{ip:"195.133.49.12",port:443}`, публичный IPv4 и TCP-порт. `purpose` сегмента: `student|staff|equipment`. Интерфейс: `Bridge0`…`Bridge99`; локальный агент дополнительно сверяет его с разрешённой конфигурацией.

Не передавать непроверенный IP браузера как доказательство владения устройством. Ручная привязка требует свежей ассоциации, точного `epoch` подключения и явного подтверждения учителем. Учитель может привязать ученика своего кабинета или собственное устройство; чужого преподавателя/администратора — только администратор.

### Вход в Wi-Fi

`POST /network-login/start` принимает `{router_id}` и возвращает `{id,token,url,expires_in_seconds}` с HTTP 201. В течение 45 секунд повторный запрос из той же браузерной сессии для того же пользователя, роутера и LAN endpoint возвращает прежнее незавершённое подтверждение и оставшееся время. Обновление страницы не продлевает срок и не расходует новую попытку. Токен хранится в подписанной HttpOnly cookie сессии; в базе остаётся только его хеш.

Лимит — восемь одновременно действующих незавершённых подтверждений на пользователя. Успешные и истёкшие подтверждения в лимит не входят. При достижении лимита создание нового подтверждения возвращает HTTP 429 `too_many_login_attempts`; уже выданное подтверждение можно повторно получить и завершить. `GET /network-login/<id>` возвращает состояние только владельцу. Для создания сетевой сессии по-прежнему требуется подтверждение фактического устройства LAN-агентом.

## Coding Projects → Guard

`POST /internal/identities`, Bearer JWT HS256 с отдельным `GUARD_CP_SERVICE_SECRET`.

```json
{"sub":"codingprojects","aud":"guard:identities","iat":1794902400,"exp":1794902430}
```

Тело: `{"users":[{"id":123,"name":"Имя","role":"student"}]}`, до 500 за запрос. CP формирует роль на своём сервере. JWT до 60 секунд, неповторяющиеся пользовательские секреты в нём не нужны. Отправлять из CP при входе/изменении роли и обновлять активных пользователей чаще 15 минут. При удалении/блокировке учётной записи немедленно отозвать её роль/сессии в будущем отдельном событии; текущее API не содержит статуса disabled, поэтому до добавления такого события верхняя граница устаревания — TTL 15 минут без дальнейшей синхронизации этого пользователя.

CP должен разрешить точный origin/path callback Guard и сохранять `state`. Общий секрет SSO, секрет синхронизации CP и секрет GeekExam — разные ключи. У браузера этих ключей нет.

## GeekExam → Guard

Bearer JWT HS256 с `GUARD_EXAM_SERVICE_SECRET`: `sub:"geekexam", aud:"guard:exams", iat, exp`, срок до 60 секунд. `actor_id` — текущий аутентифицированный преподаватель из **серверной** сессии GeekExam. Guard проверяет его свежую роль CP и доступ к кабинету. Этот доверенный серверный клиент не должен позволять браузеру подставлять `actor_id`.

- `PUT /internal/exams/rooms/{room_id}/restrictions/{external_id}`: `{actor_id,reason,seconds?}`. `external_id` — стабильный ID ограничения контрольной, до 100 символов. `seconds` 60…604800; без него ограничение действует до явного снятия. Повторный PUT обновляет то же ограничение.
- `DELETE` по тому же пути: `{actor_id}`. Снимает только ограничение GeekExam с этим ID. Не выключает ручной режим и другие контрольные.
- `POST /internal/presence/query`: `{actor_id,session_ids:["network-session-id"]}` до 200 ID. Возвращает `items` с `session_id`, `presence:online|offline|unknown`, `observed_at` и при действующей привязке — `device_id,router_id,room_id`. Просроченная/отозванная привязка возвращает `unknown`; доступа к чужому кабинету нет.

Для строгой попытки GeekExam запрашивает одноразовый LAN-токен через `POST /internal/exams/network/proofs/start` с `test_id`. После привязки поле `router_id` ограничивает поиск исходным роутером. В `proofs/consume` сервер передаёт пустой объект `restriction` при первом входе, а затем сохранённые `{id,device_id,router_id}`. Пока агент применяет политику, Guard возвращает 409 с `restriction_pending`. Эту же проверку можно повторить до окончания срока токена. При успехе Guard расходует токен и возвращает `restriction_id`. В режиме наблюдения строгий допуск закрыт.

`POST /internal/exams/network/restrictions/sync` принимает `{renew:[...],release:[...]}` по тому же машинному ключу. Списки содержат до 200 ранее выданных идентификаторов каждый. Продление действует три минуты. Снятие затрагивает только указанную попытку. Остальные правила кабинета, устройства и параллельных попыток продолжают действовать.

Сохранить `guard_network_session_id` на **попытке теста**, после подтверждения связи с устройством именно этой попытки. Нельзя выбирать «любую активную сессию пользователя» или сопоставлять по публичному IP за NAT. На ошибку API/таймаут/просрочку данных GeekExam показывает «нет свежих данных», а не «ученик отключился». Поле `observed_at` позволяет показать время последнего подтверждения.

В первой версии сетевое присутствие не доказывает, что вкладка теста открыта или ученик не пользуется мобильной сетью. Heartbeat вкладки следует показывать отдельным признаком.

## GeekCodeBattle → Guard

Отдельный Bearer JWT HS256 с `GUARD_BATTLE_SERVICE_SECRET`: `sub:"geekcodebattle", aud:"guard:battles", iat, exp` (до 60 секунд). Базовый путь `/internal/battles/network`. Ключ GeekExam не даёт доступ к этому API; ограничения двух сервисов хранятся отдельно.

- `POST /rooms`: `{actor_id}` → доступные преподавателю кабинеты, `items:[{id,name}]`.
- `POST /proofs/start`: `{actor_id,room_id,user_id,battle_id,client_id,router_id?}`. `battle_id` — UUID батла, остальные идентификаторы пользователя — целые Coding Projects ID. Возвращает `state,items:[{id,url,token}]`. Выбираются LAN endpoints роутеров с ученическим сегментом `exam`. Браузерный origin берётся из `GUARD_BATTLE_ORIGIN`.
- `POST /proofs/consume`: те же поля без `router_id`, плюс `proof_id,restriction`. При первом входе `restriction:{}`, далее `{id,device_id,router_id}` из предыдущего ответа. Подтверждение одноразовое, действует 45 секунд. Агент подтверждает фактического LAN-клиента, Guard требует существующую сетевую авторизацию этого пользователя, свежую ассоциацию и сегмент устройства с именем `exam` и назначением `student`. `observe` и неподтверждённая политика не открывают допуск. 409 `restriction_pending` можно повторять с тем же подтверждением до истечения срока. Ответ совпадает с допуском GeekExam, включая `restriction_id`.
- `POST /restrictions/sync`: `{renew:[...],release:[...]}`, до 200 ID в каждом массиве. Меняет только ранее выданные ограничения CodeBattle. Аренда длится три минуты. Продление или снятие не меняет ограничения GeekExam, других батлов и ручные правила кабинета.

Перед обновлением существующей базы выполните `rtk proxy flask --app guard_service:create_app upgrade-battle-schema`; операция добавляет таблицу `battle_restriction` и nullable-поле `browser_proof.battle_id`. В конфигурации LAN-агента добавьте origin Battle в `browser_proof.allowed_origins`. В качестве доказательства сети нельзя передавать внешний IP браузера или выбирать произвольную сессию пользователя.

## Агент → Guard

`POST /agent/enroll`, без machine key: `{code}`. Возвращает `{router_id,token}` ровно для одного роутера. Новый enrollment отзывает старый ключ и привязки. После этого `/agent/sync` и `/agent/report` требуют `Authorization: Bearer <opaque token>`. На сервере хранится хеш ключа, на агенте — файл 0600.

`POST /agent/sync`:

```json
{
  "boot_id":"fresh-process-uuid", "sequence":42,
  "complete":true, "mode":"observe", "source_age_seconds":0,
  "devices":[{"mac":"02:00:00:00:00:01","ip":"192.168.12.20","name":"Laptop","interface":"Bridge1","epoch":"connection-uuid"}],
  "capabilities":{"ipv4_filter":false,"ipv6_filter":false,"connections_revocation":false}
}
```

`boot_id` новый на запуск процесса, `sequence` монотонен внутри него. Идентичный повтор принят идемпотентно, изменённое/старое сообщение отвергается. Возврат к завершённому boot запрещён. Ошибка источника: `complete:false, devices:[], source_error:"code"`. Она не считается полным отсутствием клиентов. При смене IP/сегмента/epoch, перезапуске агента и подтверждённом отключении старая пользовательская привязка отзывается.

При полном чтении таблицы Wi-Fi агент может передать `unresolved_macs` со станциями, для которых роутер пока не подтвердил сегмент. Эти адреса исключаются из `devices`. Guard помечает присутствие таких устройств как `unknown` и сохраняет время последнего подтверждения. Остальные станции обрабатываются в обычном порядке. Перед обновлением сервиса на существующей базе выполните `flask --app guard_service:create_app upgrade-device-observation`.

Агент Captive Portal передаёт в записи устройства `portal_profile`. Значения `full` и `platform_only` подтверждают профиль после проверки ACL и сессии этого устройства на роутере. Пока подтверждения нет, агент передаёт `pending`. Страница входа получает `access_confirmed` в ответе `GET /network-login/<id>`. У агентов без этого поля сохраняется проверка общего статуса применения правил.

Ответ: `{server_time,policy,policy_hash}`. Policy содержит `schema_version:1,router_id,room_id,revision,manual_restriction,restrictions,resources,segments,devices,unknown_profile:"bootstrap"`. В `devices[].choices` находятся упорядоченные варианты `{profile,when,expires_at,requires_session,reason}`. `when` — `always|restricted|unrestricted`. Истёкший вариант пропускается локально без новой версии сервера; `requires_session:true` допускается только при совпадении MAC/IP/epoch со свежим локальным наблюдением. Исключение устройства привязано к MAC и имеет `requires_session:false`.

Хеш — SHA256 UTF-8 JSON с сортировкой ключей, без пробелов, `ensure_ascii:false`. Агент дополнительно проверяет схему, router_id и локально разрешённые интерфейсы. Политика не содержит паролей роутера или команд shell/CLI.

`POST /agent/report`: `{id:<uuid>,boot_id,revision,policy_hash,mode,verified,connections_revoked,error?}`. Только выданный этому роутеру снимок. `observe` не может сообщить `verified:true`. `connections_revoked:true` запрещён без соответствующей возможности. Одинаковый `id` идемпотентен. Успех старой версии не перекрывает новую желаемую настройку. `verified` текущего экспериментального агента означает проверку IPv4 ACL и привязки чтением, не наличие полной защиты от обхода.


### История подключения устройства

`GET /api/v1/devices/<id>/wifi-history?hours=6` доступен администратору и преподавателю назначенного кабинета для устройства с текущей или прежней привязкой. Допустимы периоды 1, 6 и 24 часа. Поля `start` и `end` задают окно UTC. В `segments` каждый интервал содержит начало, конец и состояние `online`, `offline` или `unknown`. До начала непрерывных наблюдений отдельные подтверждения привязки и обнаруженные подключения или отключения возвращаются в `events`. В интерфейсе время отображается в часовом поясе браузера.
