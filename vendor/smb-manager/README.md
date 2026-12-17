# SMB Manager KDV

Веб-панель управления Samba SMB-сервером. Через единый веб-интерфейс можно управлять SMB-пользователями, Linux-группами, сетевыми ресурсами, ACL, файлами и дополнительными дисками.

## Возможности

- создание, удаление и изменение паролей SMB-пользователей;
- создание и удаление SMB-ресурсов (shares);
- управление Linux-группами и их участниками;
- права RO/RW через POSIX ACL, включая рекурсивное применение и ACL по умолчанию;
- гостевой доступ RO/RW;
- просмотр пользователей, ресурсов, прав и фактических ACL;
- файловый менеджер: папки, загрузка, скачивание, переименование, удаление, копирование и перемещение;
- несколько корней хранения для SMB-папок;
- инвентаризация физических дисков Linux, подготовка нового диска и безопасное повторное форматирование управляемого ext4-диска через ограниченный host-side агент.

## Архитектура

Проект публикуется одним Docker-образом и запускается одним контейнером:

- React/Vite — веб-интерфейс;
- FastAPI — API и раздача собранного frontend;
- Samba — SMB-сервер.

Nginx и отдельный frontend-контейнер не требуются. Управление физическими дисками выполняет отдельный host-side агент на Debian, вне Docker. Контейнер SMB Manager не работает в privileged-режиме и не получает доступ к `/dev` или capabilities для управления дисками.

## Полная установка на чистую Debian 13 VM

Инструкция рассчитана на новую VM с Debian 13 (Trixie), Docker-хостом и отдельным дополнительным диском для данных. Команды выполняются от root. Если используется обычный пользователь, добавляйте `sudo`.

### 1. Подготовьте VM

Рекомендуется:

- Debian 13 (Trixie), актуальные обновления;
- статический IP или DHCP reservation;
- системный диск для ОС и Docker;
- отдельный виртуальный диск для SMB-данных;
- SSH-доступ.

Подключить дополнительный диск в Proxmox можно до установки. **Не создавайте на нём разделы и не форматируйте его вручную** — подготовка выбранного диска выполняется отдельно через веб-интерфейс. До подтверждения операции данные на диске не должны изменяться.

Обновите систему и установите базовые утилиты:

```bash
apt-get update
apt-get upgrade -y
apt-get install -y ca-certificates curl git openssl
```

### 2. Установите Docker Engine и Compose Plugin

Используется официальный репозиторий Docker для Debian:

```bash
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg \
  -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc

. /etc/os-release
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian ${VERSION_CODENAME} stable" \
  > /etc/apt/sources.list.d/docker.list

apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io \
  docker-buildx-plugin docker-compose-plugin

systemctl enable --now docker
```

Проверьте установку:

```bash
docker --version
docker compose version
systemctl is-active docker
```

### 3. Получите проект

Используйте каталог `/opt/smbkdv`:

```bash
git clone https://github.com/Podpeedami/smb-managerKDV.git /opt/smbkdv
cd /opt/smbkdv
```

Создайте каталоги постоянных данных и основной корень файлов:

```bash
mkdir -p /mnt/samba
mkdir -p samba samba-lib state
```

Не удаляйте эти каталоги при обновлении контейнера: в них находятся конфигурация Samba, служебные базы и состояние приложения.

### 4. Создайте секретный файл .env

Compose-файл проекта использует переменные `ADMIN_TOKEN`, `SMB_SERVER_NAME` и `WEB_PORT`. Создайте собственный случайный токен:

```bash
cd /opt/smbkdv
umask 077
cat > .env <<EOF
ADMIN_TOKEN=$(openssl rand -hex 32)
SMB_SERVER_NAME=SMB-SERVER
WEB_PORT=8082
EOF
chmod 600 .env
```

Сохраните токен в надёжном месте: он понадобится для доступа к административному API. Не публикуйте `.env`, не добавляйте его в Git и не отправляйте токен в переписку или логи.

Если порт TCP 8082 занят, укажите другой свободный порт в `WEB_PORT`. Порты 445/tcp и 139/tcp используются Samba.

### 5. Установите host-side агент управления дисками

Этот этап нужен для раздела «Диски» и подготовки физических дисков. Агент устанавливается на Debian-хост, а не в контейнер.

Установите системные утилиты:

```bash
apt-get install -y python3 util-linux gdisk parted e2fsprogs
```

Установите агент и две systemd-службы из клонированного репозитория:

```bash
cd /opt/smbkdv

install -d -m 0755 /opt/smb-disk-agent
install -m 0755 disk-agent/agent.py /opt/smb-disk-agent/agent.py
install -m 0644 disk-agent/smb-disk-agent.service \
  /etc/systemd/system/smb-disk-agent.service
install -m 0644 disk-agent/smb-disk-mount-root.service \
  /etc/systemd/system/smb-disk-mount-root.service

systemctl daemon-reload
systemctl enable --now smb-disk-mount-root.service
systemctl enable --now smb-disk-agent.service
```

Проверьте службы и read-only инвентаризацию:

```bash
systemctl is-active smb-disk-mount-root.service
systemctl is-active smb-disk-agent.service

curl --fail --silent --show-error \
  --unix-socket /run/smb-disk-agent/agent.sock \
  http://localhost/v1/disks | python3 -m json.tool
```

В инвентаризации должны отображаться диски, обнаруженные Linux. На этом этапе запрос только читает список устройств и ничего не форматирует.

### 6. Проверьте Compose и запустите SMB Manager

В репозитории уже находится `docker-compose.yml`. Он использует опубликованный образ `ghcr.io/podpeedami/smb-managerkdv:latest`, постоянные каталоги, общий корень дисковых mountpoints и read-only bind mount Unix-сокета агента.

```bash
cd /opt/smbkdv
docker compose config -q
docker compose pull
docker compose up -d --wait --wait-timeout 60
```

Проверьте контейнер и API:

```bash
docker compose ps
curl -fsS http://127.0.0.1:8082/health
```

Ожидаемый ответ:

```json
{"status":"ok"}
```

Веб-интерфейс доступен по адресу:

```text
http://SERVER_IP:8082
```

Замените `SERVER_IP` на IP-адрес VM. Если порт был изменён в `.env`, используйте его значение.

### 7. Подготовьте отдельный диск через веб-интерфейс

<blockquote>
**Внимание: операция уничтожает все данные на выбранном диске.** Не выполняйте её на системном диске или на диске с нужными данными. Перед подтверждением сверьте путь устройства, модель, серийный номер и размер.
</blockquote>

1. Откройте веб-интерфейс и перейдите в раздел «Диски».
2. Обновите инвентаризацию.
3. Найдите отдельный диск, который предназначен для SMB-данных.
4. Ещё раз проверьте его устройство, модель, серийный номер и размер.
5. Нажмите «Подготовить диск» и явно подтвердите форматирование именно этого устройства.

Агент повторно проверяет идентичность устройства непосредственно перед операцией и отказывает для системных, смонтированных, read-only, removable-дисков, устройств с активными holders, без serial или с изменившимися параметрами.

При успешной подготовке агент создаёт GPT, один раздел ext4, получает UUID, создаёт mountpoint вида `/mnt/smb-manager/<filesystem-uuid>`, добавляет UUID-запись в `/etc/fstab` и просит systemd запустить соответствующий mount unit. SMB Manager обнаруживает новое хранилище, которое можно выбирать при создании SMB-папок и использовать в файловом менеджере.

**Не запускайте вручную `mkfs`, `parted`, `sgdisk` или команды форматирования для диска, который подготавливается через интерфейс.**

### Повторное форматирование уже подключённого диска

Для диска, который ранее был подготовлен через этот интерфейс и имеет управляемый раздел ext4, доступна отдельная кнопка «Переформатировать диск».

1. Скопируйте нужные данные с диска в другое место. Форматирование уничтожает все файлы без возможности восстановления штатными средствами.
2. Удалите все SMB-ресурсы, созданные на этом диске, и отключите всех SMB-клиентов. API отклонит операцию, если на диске остались ресурсы или в Samba есть активные сессии, подключения к ресурсам либо открытые файлы.
3. Откройте раздел «Диски», проверьте устройство, серийный номер, размер, раздел и UUID.
4. Нажмите «Переформатировать диск» и подтвердите действие фразой `REFORMAT /dev/DEVICE`.
5. Дождитесь результата. GPT и существующий раздел сохраняются, файловая система ext4 создаётся заново; новый UUID, запись в `/etc/fstab`, systemd mount unit и запись хранилища SMB Manager обновляются автоматически.

Повторное форматирование доступно только для управляемого диска с одним разделом ext4, смонтированным в `/mnt/smb-manager/<filesystem-uuid>`. Системные, съёмные, read-only, занятые или неоднозначно настроенные устройства агент отклоняет. До остановки mount unit и запуска `mkfs.ext4` агент генерирует новый UUID, создаёт и синхронизирует полный временный `fstab` в том же каталоге. Затем форматирует раздел с заранее заданным UUID, проверяет его и атомарно заменяет `fstab`. Поэтому ошибки создания временного файла и доступа к `/etc` обнаруживаются до уничтожения файловой системы. Если systemd не смог сразу смонтировать новую файловую систему, интерфейс покажет предупреждение; запись нового UUID при этом сохраняется для диагностики и восстановления.

### 8. Проверьте хранилище и автоподключение

На хосте проверьте раздел и mountpoint:

```bash
lsblk -o NAME,SIZE,FSTYPE,UUID,MOUNTPOINTS
findmnt -o TARGET,SOURCE,FSTYPE,PROPAGATION /mnt/smb-manager
systemctl is-active smb-disk-mount-root.service
systemctl is-active smb-disk-agent.service
```

Убедитесь, что Docker-контейнер видит новый mountpoint:

```bash
docker exec smb-manager findmnt /mnt/smb-manager/<filesystem-uuid>
```

Проверьте, что новое хранилище присутствует в разделе «Хранилища» или в ответе API `GET /api/storages`. API требует заголовок `x-admin-token`; токен берите из локального `.env`, не выводите его в общие логи.

После создания тестового SMB-ресурса проверьте подключение к нему с клиентского компьютера и права чтения/записи.

### 9. Перезагрузите VM и проверьте восстановление

После проверки первоначальной установки выполните плановую перезагрузку:

```bash
reboot
```

После повторного подключения по SSH проверьте:

```bash
systemctl is-active smb-disk-mount-root.service
systemctl is-active smb-disk-agent.service
systemctl is-active docker

lsblk -o NAME,SIZE,FSTYPE,UUID,MOUNTPOINTS
findmnt -o TARGET,PROPAGATION /mnt/smb-manager

docker inspect smb-manager \
  --format 'STATUS={{.State.Status}} RESTARTS={{.RestartCount}}'

docker exec smb-manager findmnt /mnt/smb-manager/<filesystem-uuid>
curl -fsS http://127.0.0.1:8082/health
```

Управляемые диски монтируются по UUID. Mount-root и агент должны запускаться до Docker; общий каталог `/mnt/smb-manager` должен иметь propagation `shared`. После проверки убедитесь, что хранилище снова доступно в веб-интерфейсе.

## Безопасность дискового агента

- Агент слушает root-owned Unix-сокет `/run/smb-disk-agent/agent.sock`.
- `GET /v1/disks` выполняет read-only инвентаризацию.
- `POST /v1/disks/prepare` принимает только строго ограниченный запрос подготовки целого диска с явным подтверждением `FORMAT /dev/DEVICE`.
- `POST /v1/disks/reformat` разрешает повторное форматирование только зарегистрированного управляемого раздела ext4 с подтверждением `REFORMAT /dev/DEVICE`.
- Агент использует фиксированные абсолютные пути команд и аргументы; shell и произвольные команды, файловые системы, mountpoints и параметры монтирования не принимаются.
- Точки монтирования разрешены только внутри `/mnt/smb-manager/<filesystem-uuid>`.
- Прямые mount syscalls агенту запрещены; монтирование выполняет systemd mount unit в host namespace.
- Контейнеру передаются только каталог mountpoints с `rshared` и каталог Unix-сокета в режиме read-only. Не добавляйте `privileged: true`, `devices:`, `cap_add:` или bind mount `/dev`.

Подробное описание API и модели безопасности находится в [disk-agent/README.md](disk-agent/README.md).

## Дополнительные корни хранения

Основное хранилище — `/srv/samba`, соответствующее каталогу хоста `/mnt/samba`. Для уже смонтированных на хосте дополнительных файловых систем можно использовать переменную `ADDITIONAL_DATA_ROOTS` — список путей внутри контейнера, разделённых двоеточием.

Например, для заранее смонтированного на хосте каталога `/srv/archive`:

1. Добавьте в `.env`:

   ```dotenv
   ADDITIONAL_DATA_ROOTS=/srv/archive
   ```

2. Добавьте в `volumes` сервиса Compose:

   ```yaml
   - /srv/archive:/srv/archive
   ```

3. Проверьте конфигурацию и пересоздайте контейнер:

   ```bash
   docker compose config -q
   docker compose up -d --force-recreate smb-manager
   ```

Путь должен быть реальной точкой монтирования и быть доступен контейнеру для записи. Дополнительное хранилище отображается только при наличии mountpoint. Для дисков, подготовленных встроенным разделом «Диски», вручную добавлять `ADDITIONAL_DATA_ROOTS` не требуется.

## Порты и сетевой доступ

| Порт | Протокол | Назначение |
|---|---|---|
| 8082 (или значение `WEB_PORT`) | TCP | Веб-панель и API |
| 445 | TCP | SMB |
| 139 | TCP | NetBIOS/SMB |

Ограничьте доступ к административной веб-панели и SMB-портам доверенной локальной сетью средствами firewall и сетевой инфраструктуры. Не публикуйте административный интерфейс напрямую в интернет без отдельной защищённой схемы доступа.

## Постоянные данные и резервное копирование

| Путь на хосте | Назначение |
|---|---|
| `/mnt/samba` | Файлы основного SMB-хранилища |
| Дополнительные точки монтирования | Файлы дополнительных хранилищ |
| `/opt/smbkdv/samba` | Конфигурация Samba |
| `/opt/smbkdv/samba-lib` | Базы и служебные данные Samba |
| `/opt/smbkdv/state` | Состояние SMB Manager |
| `/opt/smbkdv/.env` | Секреты и параметры окружения |
| `/etc/fstab` | UUID-записи управляемых дисков |
| `/opt/smb-disk-agent` и systemd units | Host-side агент и его службы |

Перед обновлением или изменением конфигурации сделайте резервную копию Compose, `.env`, `samba/`, `samba-lib/`, `state/` и относящихся к дискам systemd-конфигураций. Пользовательские файлы в `/mnt/samba` и дополнительных хранилищах резервируйте отдельно. Проверяйте, что резервная копия содержит нужные данные и доступна для восстановления.

Пример резервной копии конфигурации:

```bash
cd /opt/smbkdv
BACKUP="/root/smbkdv-backup-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BACKUP"
cp -a docker-compose.yml .env samba samba-lib state "$BACKUP/"
cp -a /etc/fstab "$BACKUP/fstab"
cp -a /etc/systemd/system/smb-disk-* "$BACKUP/"
echo "Backup: $BACKUP"
du -sh "$BACKUP"
```

## Обновление SMB Manager

После публикации нового образа обновите контейнер из каталога проекта:

```bash
cd /opt/smbkdv
docker compose pull
docker compose up -d --wait --wait-timeout 60
docker compose ps
curl -fsS http://127.0.0.1:8082/health
```

Сборка образа на сервере не нужна. Каталоги постоянных данных не удаляйте. Перед production-обновлением сделайте резервную копию.

Каталог runtime агента сохраняется между перезапусками службы через `RuntimeDirectoryPreserve=yes`, поэтому сокет пересоздаётся в том же bind-mounted каталоге. Если контейнер всё же не видит сокет после обновления или изменения Compose, пересоздайте только контейнер:

```bash
cd /opt/smbkdv
docker compose up -d --force-recreate smb-manager
```

Затем проверьте `docker exec smb-manager ls -l /run/smb-disk-agent/` и `GET /api/disks`.

## Управление контейнером

Команды выполняются из `/opt/smbkdv`:

```bash
# Состояние
docker compose ps

# Логи
docker compose logs -f --tail=100 smb-manager

# Перезапуск
docker compose restart smb-manager

# Остановка без удаления данных
docker compose down

# Запуск
docker compose up -d
```

Не используйте `docker compose down -v` для обычного обслуживания.

## Подключение SMB-клиента

В Windows откройте Проводник и введите:

```text
\\SERVER_IP\SHARE_NAME
```

Например: `\\192.168.1.100\documents`. Используйте имя SMB-ресурса, созданного в веб-интерфейсе.

## Устранение неполадок

### Веб-интерфейс не открывается

```bash
docker compose ps
docker compose logs --tail=100 smb-manager
curl -v http://127.0.0.1:8082/health
```

Проверьте IP VM, значение `WEB_PORT`, firewall и занятость TCP-порта.

### Раздел «Диски» сообщает, что агент недоступен

```bash
systemctl status smb-disk-agent.service --no-pager -l
ls -la /run/smb-disk-agent/
curl --fail --silent --show-error \
  --unix-socket /run/smb-disk-agent/agent.sock \
  http://localhost/v1/disks
docker exec smb-manager ls -la /run/smb-disk-agent/
```

Если сокет доступен на хосте, но отсутствует внутри контейнера, пересоздайте контейнер командой из раздела «Обновление SMB Manager».

### Диск смонтирован на хосте, но не виден в контейнере

```bash
findmnt -o TARGET,PROPAGATION /mnt/smb-manager
findmnt /mnt/smb-manager/<filesystem-uuid>
docker exec smb-manager findmnt /mnt/smb-manager/<filesystem-uuid>
```

Проверьте, что mount-root имеет propagation `shared`, Compose содержит `/mnt/smb-manager:/mnt/smb-manager:rshared`, а контейнер был создан с этой конфигурацией.

## API

Административные API-запросы требуют заголовок `x-admin-token`, значение которого совпадает с `ADMIN_TOKEN` в локальном `.env`.

- `GET /health` — проверка работоспособности.
- `GET /api/storages` — список доступных хранилищ.
- `GET /api/disks` — инвентаризация дисков.
- `POST /api/disks/prepare` — подготовка выбранного диска после явного подтверждения.
- `POST /api/disks/reformat` — повторное форматирование управляемого диска; отклоняется, если SMB-ресурсы используют это хранилище или есть активные SMB-клиенты.

Поле `read_only: true` в ответе инвентаризации означает, что получение списка дисков не изменяет устройства. Оно не отключает отдельные операции подготовки или повторного форматирования диска.

## Репозиторий и документация

- Репозиторий: https://github.com/Podpeedami/smb-managerKDV
- Установка и использование: этот README.
- Host-side disk agent: [disk-agent/README.md](disk-agent/README.md)
