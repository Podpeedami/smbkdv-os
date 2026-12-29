import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  HardDrive,
  RefreshCw,
  Plug,
  Unplug,
  ShieldCheck
} from 'lucide-react';
import './DiskPage.css';
import { resolveLiveRaidArray } from './raidIdentity.mjs';

const API = '/api';

function formatBytes(value) {
  if (value === null || value === undefined) return '—';
  if (value === 0) return '0 Б';
  const units = ['Б', 'КиБ', 'МиБ', 'ГиБ', 'ТиБ'];
  const index = Math.min(
    Math.floor(Math.log(value) / Math.log(1024)),
    units.length - 1
  );
  return `${(value / Math.pow(1024, index)).toLocaleString('ru-RU', {
    maximumFractionDigits: index === 0 ? 0 : 2
  })} ${units[index]}`;
}

function DeviceDetails({ device }) {
  const details = [
    ['Тип', device.type || '—'],
    ['Размер', formatBytes(device.size)],
    ['Модель', device.model],
    ['Серийный номер', device.serial],
    ['Транспорт', device.tran],
    ['Файловая система', device.fstype],
    ['Метка', device.label],
    ['UUID', device.uuid],
    ['Точки монтирования', (device.mountpoints || []).filter(Boolean).join(', ') || '—']
  ].filter(([, value]) => value !== null && value !== undefined);

  return (
    <div className="diskDetails">
      {details.map(([label, value]) => (
        <div key={label}>
          <span>{label}</span>
          <b title={String(value)}>{String(value)}</b>
        </div>
      ))}
    </div>
  );
}

function PartitionRow({ partition }) {
  const mountpoints = (partition.mountpoints || []).filter(Boolean);
  return (
    <div className="diskPartition">
      <div className="diskPartitionHead">
        <b>{partition.path || partition.name}</b>
        <span>{formatBytes(partition.size)}</span>
        <span className={partition.fstype ? 'diskFs' : 'diskNoFs'}>
          {partition.fstype || 'ФС не определена'}
        </span>
      </div>
      <div className="diskPartitionMeta">
        {partition.label && <span>Метка: {partition.label}</span>}
        {partition.uuid && <span>UUID: <code>{partition.uuid}</code></span>}
        <span>Монтирование: {mountpoints.join(', ') || 'нет'}</span>
        {partition.ro && <span className="diskReadOnly">Только чтение</span>}
      </div>
    </div>
  );
}

function DiskCard({ device, onPrepare, onReformat, onMountExisting, onUnmount, preparing, reformatting, mounting, unmounting }) {
  const partitions = Array.isArray(device.children) ? device.children : [];
  const uninitialized = !device.fstype && partitions.length === 0;
  const allNodes = [device, ...partitions];
  const hasMounts = allNodes.some((item) => (item.mountpoints || []).some(Boolean));
  const canPrepare = device.type === "disk" && !device.ro && !device.rm && !hasMounts && Boolean(device.serial) && Boolean(device["maj:min"]);
  const managedPartitions = partitions.filter((partition) =>
    partition.type === "part" &&
    partition.fstype === "ext4" &&
    Boolean(partition.uuid) &&
    (partition.mountpoints || []).includes("/mnt/smb-manager/" + partition.uuid)
  );
  const existingPartitions = partitions.filter((partition) =>
    partition.type === "part" && partition.fstype === "ext4" &&
    Boolean(partition.uuid) && !(partition.mountpoints || []).some(Boolean)
  );
  const canReformat = device.type === "disk" && !device.ro && !device.rm &&
    Boolean(device.serial) && Boolean(device["maj:min"]) &&
    partitions.length === 1 && managedPartitions.length === 1;
  return (
    <article className="diskCard">
      <div className="diskCardHead">
        <div className="diskIcon"><HardDrive /></div>
        <div className="diskTitle">
          <h2>{device.path || device.name}</h2>
          <span>{device.model || 'Модель не определена'}{device.serial ? ` · ${device.serial}` : ''}</span>
        </div>
        <span className={uninitialized ? 'diskBadge diskBadgeMuted' : 'diskBadge'}>
          {uninitialized ? 'Без разметки' : 'Обнаружен'}
        </span>
      </div>
      <DeviceDetails device={device} />
      {partitions.length > 0 && (
        <div className="diskPartitions">
          <h3>Разделы ({partitions.length})</h3>
          {partitions.map((partition) => (
            <PartitionRow key={partition.path || partition.name} partition={partition} />
          ))}
        </div>
      )}
      {device.type === "disk" && (
        <div className="diskActions">
          <button
            className="danger"
            onClick={() => onPrepare(device)}
            disabled={!canPrepare || preparing || reformatting}
            title={!canPrepare ? "Нужен несмонтированный диск с серийным номером и идентификатором устройства" : "Создать GPT, ext4 и смонтировать диск"}
          >
            {preparing ? "Подготовка диска..." : "Подготовить диск"}
          </button>
          <span>Подготовка полностью удалит текущую разметку и данные на диске.</span>
          {existingPartitions.map((partition) => (
            <div className="diskExistingAction" key={"existing-" + partition.uuid}>
              <button
                className="secondary diskMountButton"
                onClick={() => onMountExisting(device, partition)}
                disabled={preparing || reformatting || mounting || unmounting || device.ro || device.rm}
                title="Подключить существующую ext4 без форматирования"
              >
                <Plug size={15} /> {mounting ? "Подключение..." : "Подключить существующий раздел"}
              </button>
              <span>Раздел {partition.path}: данные и файловая система сохраняются. Форматирование не выполняется.</span>
            </div>
          ))}
          {managedPartitions.map((partition) => (
            <div className="diskExistingAction" key={"unmount-" + partition.uuid}>
              <button
                className="secondary diskUnmountButton"
                onClick={() => onUnmount(device, partition)}
                disabled={preparing || reformatting || mounting || unmounting}
                title="Безопасно отключить управляемый диск"
              >
                <Unplug size={15} /> {unmounting ? "Отключение..." : "Отключить диск"}
              </button>
              <span>Сначала удалите все SMB-ресурсы с этого диска и отключите клиентов. Файлы останутся на диске.</span>
            </div>
          ))}
          {managedPartitions.map((partition) => (
            <div className="diskReformatAction" key={partition.uuid}>
              <button
                className="danger diskReformatButton"
                onClick={() => onReformat(device, partition)}
                disabled={!canReformat || preparing || reformatting}
                title="Пересоздать ext4 на управляемом разделе"
              >
                {reformatting ? "Форматирование..." : "Переформатировать диск"}
              </button>
              <span>Раздел {partition.path}: будут безвозвратно удалены все файлы. SMB-ресурсы на этом диске должны быть удалены, все SMB-клиенты отключены.</span>
            </div>
          ))}
        </div>
      )}
    </article>
  );
}

export default function DiskPage() {
  const [inventory, setInventory] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');
  const [preparingDevice, setPreparingDevice] = useState("");
  const [reformattingDevice, setReformattingDevice] = useState("");
  const [mountingPartition, setMountingPartition] = useState("");
  const [unmountingDevice, setUnmountingDevice] = useState("");
  const [operationMessage, setOperationMessage] = useState("");
  const [selectedRaidDisks, setSelectedRaidDisks] = useState([]);
  const [raidLevel, setRaidLevel] = useState("raid1");
  const [raidName, setRaidName] = useState("data");
  const [creatingRaid, setCreatingRaid] = useState(false);
  const [raidMountBusy, setRaidMountBusy] = useState("");
  const [replacingMember, setReplacingMember] = useState("");
  const [replacementSelections, setReplacementSelections] = useState({});

  const load = useCallback(async (background = false) => {
    if (background) setRefreshing(true);
    else setLoading(true);

    try {
      const response = await fetch(API + '/disks', {
        headers: {
          'x-admin-token': localStorage.getItem('smb_token') || ''
        }
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(body.detail || `HTTP ${response.status}`);
      }
      setInventory(body);
      setError('');
    } catch (err) {
      setError(err.message || 'Не удалось получить список дисков');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const prepareDisk = useCallback(async (device) => {
    const path = device.path || device.name;
    const accepted = window.confirm(
      `ВНИМАНИЕ: диск ${path} (${formatBytes(device.size)}) будет полностью очищен.\n\n` +
      "Будут удалены таблица разделов и все данные. Будет создан GPT, один раздел ext4 и постоянное монтирование.\n\nПродолжить?"
    );
    if (!accepted) return;
    const phrase = window.prompt(`Для подтверждения введите точно: FORMAT ${path}`);
    if (phrase !== `FORMAT ${path}`) {
      setOperationMessage("Подготовка отменена: подтверждающая фраза не совпала.");
      return;
    }

    setPreparingDevice(path);
    setOperationMessage("");
    setError("");
    try {
      const response = await fetch(API + "/disks/prepare", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "x-admin-token": localStorage.getItem("smb_token") || ""
        },
        body: JSON.stringify({
          device: path,
          expected_serial: device.serial,
          expected_maj_min: device["maj:min"],
          expected_size: device.size,
          confirm: phrase
        })
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || body.message || `HTTP ${response.status}`);
      setOperationMessage(`Диск подготовлен: ${body.partition}, ext4 UUID ${body.uuid}, точка монтирования ${body.mountpoint}.`);
      await load(true);
    } catch (err) {
      setError(err.message || "Не удалось подготовить диск");
    } finally {
      setPreparingDevice("");
    }
  }, [load]);

  const reformatDisk = useCallback(async (device, partition) => {
    const path = device.path || device.name;
    const phrase = "REFORMAT " + path;
    const accepted = window.confirm(
      "ВНИМАНИЕ: раздел " + partition.path + " на диске " + path + " будет полностью переформатирован.\n\n" +
      "Все файлы будут безвозвратно уничтожены. Таблица разделов сохранится, будет создана новая файловая система ext4 и обновлены UUID и точка монтирования.\n\n" +
      "Перед операцией необходимо удалить все SMB-ресурсы, использующие этот диск, и отключить всех SMB-клиентов.\n\nПродолжить?"
    );
    if (!accepted) return;
    const confirmation = window.prompt("Для подтверждения введите точно: " + phrase);
    if (confirmation !== phrase) {
      setOperationMessage("Переформатирование отменено: подтверждающая фраза не совпала.");
      return;
    }

    setReformattingDevice(path);
    setOperationMessage("");
    setError("");
    try {
      const response = await fetch(API + "/disks/reformat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "x-admin-token": localStorage.getItem("smb_token") || ""
        },
        body: JSON.stringify({
          device: path,
          partition: partition.path,
          expected_serial: device.serial,
          expected_maj_min: device["maj:min"],
          expected_size: device.size,
          expected_uuid: partition.uuid,
          confirm: confirmation
        })
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || body.message || ("HTTP " + response.status));
      if (body.mounted === false || body.warning) {
        setOperationMessage("Форматирование выполнено, UUID обновлён (" + body.uuid + "), но автомонтирование не завершилось. " + (body.warning || "Проверьте systemd mount unit.") + " Хранилище будет отображаться как недоступное до восстановления монтирования.");
      } else {
        setOperationMessage("Диск переформатирован: " + body.partition + ", новый ext4 UUID " + body.uuid + ", точка монтирования " + body.mountpoint + ". Все старые данные удалены.");
      }
      await load(true);
    } catch (err) {
      setError(err.message || "Не удалось переформатировать диск");
    } finally {
      setReformattingDevice("");
    }
  }, [load]);


  const mountExisting = useCallback(async (device, partition) => {
    const accepted = window.confirm(
      "Подключить существующую файловую систему ext4 на " + partition.path + "?\\n\\n" +
      "Данные не будут удаляться. Таблица разделов и файловая система не изменяются; будет добавлено постоянное монтирование."
    );
    if (!accepted) return;
    setMountingPartition(partition.path);
    setOperationMessage("");
    setError("");
    try {
      const response = await fetch(API + "/disks/mount-existing", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "x-admin-token": localStorage.getItem("smb_token") || ""
        },
        body: JSON.stringify({ partition: partition.path, expected_uuid: partition.uuid })
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || body.message || ("HTTP " + response.status));
      setOperationMessage("Существующий диск подключён без форматирования: " + body.mountpoint + ". Данные сохранены.");
      await load(true);
    } catch (err) {
      setError(err.message || "Не удалось подключить существующий диск");
    } finally {
      setMountingPartition("");
    }
  }, [load]);

  const unmountDisk = useCallback(async (device, partition) => {
    const path = device.path || device.name;
    const accepted = window.confirm(
      "Отключить диск " + path + " (" + partition.uuid + ")?\\n\\n" +
      "Перед отключением удалите все SMB-ресурсы, использующие этот диск. Сервер также проверит SMB-подключения.\\n\\n" +
      "Файловая система и данные не удаляются. Автоматическое монтирование будет отключено."
    );
    if (!accepted) return;
    setUnmountingDevice(path);
    setOperationMessage("");
    setError("");
    try {
      const response = await fetch(API + "/disks/unmount", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "x-admin-token": localStorage.getItem("smb_token") || ""
        },
        body: JSON.stringify({ device: path, expected_uuid: partition.uuid })
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || body.message || ("HTTP " + response.status));
      setOperationMessage("Диск отключён. Файловая система и данные сохранены; для повторного использования подключите существующий раздел.");
      await load(true);
    } catch (err) {
      setError(err.message || "Не удалось отключить диск");
    } finally {
      setUnmountingDevice("");
    }
  }, [load]);

  const disks = inventory?.devices || [];
  const raidMemberPaths = new Set((inventory?.raid_arrays || []).flatMap((array) =>
    (array.members || []).map((member) => member.device).filter(Boolean)
  ));
  const eligibleRaidDisks = disks.filter((device) => {
    const nodes = [device, ...(device.children || [])];
    const path = device.path || device.name;
    return device.type === "disk" && !device.ro && !device.rm &&
      Boolean(device.serial) && Boolean(device["maj:min"]) &&
      !raidMemberPaths.has(path) &&
      !nodes.some((node) => (node.mountpoints || []).some(Boolean));
  });
  const busyRaidMemberCount = disks.filter((device) =>
    raidMemberPaths.has(device.path || device.name)
  ).length;
  const raidNameTaken = Boolean(raidName.trim()) &&
    (inventory?.raid_arrays || []).some((array) =>
      String(array.name || "").trim().toLowerCase() === raidName.trim().toLowerCase()
    );
  const eligibleReplacementDisks = disks.filter((device) =>
    device.type === "disk" && !device.ro && !device.rm &&
    Boolean(device.serial) && Boolean(device["maj:min"]) &&
    !(device.children || []).length && !device.fstype && !device.uuid && !device.label && !device.pttype &&
    !raidMemberPaths.has(device.path || device.name) &&
    !(device.mountpoints || []).some(Boolean)
  );

  const manageRaidMount = useCallback(async (array, mount) => {
    const action = mount ? "mount" : "unmount";
    if (!mount && !window.confirm(
      "Размонтировать файловую систему RAID " + array.device + "?\\n\\n" +
      "Массив останется активным, диски не будут остановлены, данные не удаляются. " +
      "Сначала удалите SMB-ресурсы этого массива и отключите SMB-клиентов."
    )) return;
    const busyKey = array.uuid || array.device;
    setRaidMountBusy(busyKey);
    setOperationMessage("");
    setError("");
    try {
      // The rendered RAID inventory may be stale after mdadm renumbers /dev/mdN.
      // Resolve the current device by filesystem UUID immediately before the operation.
      const inventoryResponse = await fetch(API + "/disks", {
        headers: {
          "x-admin-token": localStorage.getItem("smb_token") || ""
        }
      });
      const latestInventory = await inventoryResponse.json().catch(() => ({}));
      if (!inventoryResponse.ok) {
        throw new Error(latestInventory.detail || `Не удалось обновить RAID-инвентаризацию (HTTP ${inventoryResponse.status})`);
      }
      const liveArray = resolveLiveRaidArray(latestInventory.raid_arrays, array.uuid);
      const response = await fetch(API + "/raid/" + action, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "x-admin-token": localStorage.getItem("smb_token") || ""
        },
        body: JSON.stringify({ device: liveArray.device, expected_uuid: liveArray.uuid })
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || body.message || ("HTTP " + response.status));
      setOperationMessage(mount
        ? "Файловая система RAID подключена: " + body.mountpoint
        : "Файловая система размонтирована. RAID-массив продолжает работать, данные сохранены.");
      await load(true);
    } catch (err) {
      setError(err.message || "Не удалось изменить состояние монтирования RAID");
    } finally {
      setRaidMountBusy("");
    }
  }, [load]);

  const replaceRaidMember = useCallback(async (array, member, newPath) => {
    const newDisk = eligibleReplacementDisks.find((disk) => (disk.path || disk.name) === newPath);
    if (!newDisk) {
      setError("Выберите свободный пустой диск для замены.");
      return;
    }
    const phrase = member.device
      ? "REPLACE " + member.device + " WITH " + newPath
      : "ADD " + newPath + " TO " + array.device;
    const accepted = window.confirm(
      (member.device
        ? "Заменить участника зеркала " + member.device + " на " + newPath + "?"
        : "Добавить " + newPath + " в деградировавшее зеркало " + array.device + "?") +
      "\\n\\nМассив останется доступным, но во время синхронизации отказоустойчивость будет снижена. " +
      "Новый диск должен быть не меньше текущего RAID-размера. Данные на новом диске будут перезаписаны."
    );
    if (!accepted) return;
    const confirmation = window.prompt("Для подтверждения введите точно: " + phrase);
    if (confirmation !== phrase) {
      setOperationMessage("Замена диска отменена: подтверждающая фраза не совпала.");
      return;
    }
    const key = array.array_uuid + ":" + (member.device || ("slot-" + member.role));
    setReplacingMember(key);
    setOperationMessage("");
    setError("");
    try {
      const response = await fetch(API + "/raid/replace", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "x-admin-token": localStorage.getItem("smb_token") || ""
        },
        body: JSON.stringify({
          array: array.device,
          expected_array_uuid: array.array_uuid,
          old_member: member.device || null,
          new_disk: {
            device: newPath,
            expected_serial: newDisk.serial,
            expected_maj_min: newDisk["maj:min"],
            expected_size: newDisk.size
          },
          confirm: phrase
        })
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || body.message || ("HTTP " + response.status));
      setOperationMessage("Замена принята: " + body.old_member + " → " + body.new_member + ". Идёт синхронизация зеркала; обновите инвентаризацию для проверки прогресса.");
      await load(true);
    } catch (err) {
      setError(err.message || "Не удалось заменить диск в RAID1");
    } finally {
      setReplacingMember("");
    }
  }, [eligibleReplacementDisks, load]);

  const createRaid = useCallback(async () => {
    if (raidNameTaken) {
      setError("Массив с именем «" + raidName + "» уже существует. Выберите другое имя или подключите существующий том ниже.");
      return;
    }
    const selected = eligibleRaidDisks.filter((device) =>
      selectedRaidDisks.includes(device.path || device.name)
    );
    if (selected.length < 2 || selected.length > 8) {
      setError("Для RAID выберите от 2 до 8 свободных дисков.");
      return;
    }
    const label = raidLevel.toUpperCase();
    const paths = selected.map((device) => device.path || device.name);
    const accepted = window.confirm(
      "ВНИМАНИЕ: создание " + label + " полностью уничтожит все данные на выбранных дисках:\\n\\n" +
      paths.join(", ") + "\\n\\n" +
      "RAID 0 не имеет отказоустойчивости: отказ одного диска уничтожит весь массив. RAID 1 зеркалирует данные, но не заменяет резервное копирование.\\n\\nПродолжить?"
    );
    if (!accepted) return;
    const phrase = "CREATE " + label + " " + raidName;
    const confirmation = window.prompt("Для подтверждения введите точно: " + phrase);
    if (confirmation !== phrase) {
      setOperationMessage("Создание RAID отменено: подтверждающая фраза не совпала.");
      return;
    }
    setCreatingRaid(true);
    setError("");
    setOperationMessage("");
    try {
      const response = await fetch(API + "/raid/create", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "x-admin-token": localStorage.getItem("smb_token") || ""
        },
        body: JSON.stringify({
          level: raidLevel,
          name: raidName,
          disks: selected.map((device) => ({
            device: device.path || device.name,
            expected_serial: device.serial,
            expected_maj_min: device["maj:min"],
            expected_size: device.size
          })),
          confirm: phrase
        })
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || body.message || ("HTTP " + response.status));
      setOperationMessage("Массив " + label + " создан и подключён: " + body.mountpoint + ". UUID: " + body.uuid + ".");
      setSelectedRaidDisks([]);
      await load(true);
    } catch (err) {
      setError(err.message || "Не удалось создать RAID-массив");
    } finally {
      setCreatingRaid(false);
    }
  }, [eligibleRaidDisks, selectedRaidDisks, raidLevel, raidName, raidNameTaken, load]);

  const partitionCount = disks.reduce(
    (total, disk) => total + (disk.children?.length || 0),
    0
  );

  return (
    <div className="diskPage">
      <div className="pageHead diskPageHead">
        <div>
          <h1>Физические диски</h1>
          <p>Устройства и разделы, обнаруженные операционной системой хоста.</p>
        </div>
        <button className="primary" onClick={() => load(true)} disabled={refreshing}>
          <RefreshCw className={refreshing ? 'diskSpin' : ''} />
          {refreshing ? 'Обновление...' : 'Обновить'}
        </button>
      </div>

      <div className="diskReadOnlyNotice">
        <ShieldCheck />
        <div>
          <b>Защищённое управление дисками</b>
          <span>Системный диск, смонтированные и съёмные устройства защищены. Подготовка выбранного диска необратимо удаляет все его данные и требует двух подтверждений.</span>
        </div>
      </div>
      {operationMessage && <div className="diskSuccess"><CheckCircle2 />{operationMessage}</div>}

      <section className="raidCreatePanel">
        <div>
          <h2>Программный RAID</h2>
          <p>Создавайте RAID 0 или RAID 1 из свободных физических дисков. Выбранные диски будут полностью очищены.</p>
        </div>
        {inventory?.raid_supported ? (
          <>
            <div className="raidCreateOptions">
              <label>Уровень RAID
                <select value={raidLevel} onChange={(event) => setRaidLevel(event.target.value)}>
                  <option value="raid1">RAID 1 — зеркало</option>
                  <option value="raid0">RAID 0 — объединение</option>
                </select>
              </label>
              <label>Имя массива
                <input value={raidName} maxLength={24} pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,23}" onChange={(event) => setRaidName(event.target.value)} />
                {raidNameTaken && <small>Это имя уже занято. Выберите другое или подключите существующий том в списке ниже.</small>}
              </label>
            </div>
            <div className="raidDiskChoices">
              {eligibleRaidDisks.map((device) => {
                const path = device.path || device.name;
                const checked = selectedRaidDisks.includes(path);
                return (
                  <label key={path}>
                    <input type="checkbox" checked={checked} disabled={creatingRaid || (!checked && selectedRaidDisks.length >= 8)} onChange={(event) => setSelectedRaidDisks((current) => event.target.checked ? [...current, path] : current.filter((item) => item !== path))} />
                    <span><b>{path}</b> · {formatBytes(device.size)} · {device.model || "Модель не определена"} · {device.serial}</span>
                  </label>
                );
              })}
              {!eligibleRaidDisks.length && <span>Нет свободных дисков, подходящих для RAID.</span>}
              {busyRaidMemberCount > 0 && (
                <p>Диски, входящие в существующие RAID-массивы, исключены из выбора.</p>
              )}
            </div>
            <button className="primary" onClick={createRaid} disabled={creatingRaid || raidNameTaken || selectedRaidDisks.length < 2 || selectedRaidDisks.length > 8 || !/^[A-Za-z0-9][A-Za-z0-9_-]{0,23}$/.test(raidName)}>
              {creatingRaid ? "Создание массива..." : "Создать " + raidLevel.toUpperCase()}
            </button>
          </>
        ) : (
          <p className="raidDependencyNotice">Поддержка RAID требует mdadm. Компонент устанавливается автоматически при первом запуске дискового агента после OTA-обновления.</p>
        )}
        {!!inventory?.raid_arrays?.length && (
          <div className="raidArrayList">
            <h3>Обнаруженные массивы</h3>
            {inventory.raid_arrays.map((array) => (
              <div key={array.array_uuid || array.device}>
                <b>{array.device}</b>
                <span>{String(array.level).toUpperCase()} · {array.state} · {array.raid_devices} диска(ов) · UUID ФС {array.uuid || "не определён"}</span>
                <span>Монтирование: {(array.mountpoints || []).join(", ") || "не смонтирован"}</span>
                {!!array.members?.length && (
                  <div className="raidMembers">
                    <b>Участники зеркала</b>
                    {array.members.map((member) => {
                      const key = array.array_uuid + ":" + member.device;
                      const selectedReplacement = replacementSelections[key] || "";
                      return (
                        <div className="raidMemberRow" key={member.device}>
                          <span><b>{member.device || "Диск отсутствует"}</b> · роль {member.role || "—"} · {member.state}</span>
                          {array.level === "raid1" && (
                            <div className="raidReplaceControls">
                              <select value={selectedReplacement} onChange={(event) => setReplacementSelections((current) => ({ ...current, [key]: event.target.value }))} disabled={Boolean(replacingMember) || Boolean(raidMountBusy)}>
                                <option value="">Выберите новый пустой диск</option>
                                {eligibleReplacementDisks.map((disk) => (
                                  <option key={disk.path || disk.name} value={disk.path || disk.name}>
                                    {(disk.path || disk.name) + " · " + formatBytes(disk.size) + " · " + (disk.model || "Модель не определена")}
                                  </option>
                                ))}
                              </select>
                              <button className="secondary" onClick={() => replaceRaidMember(array, member, selectedReplacement)} disabled={!selectedReplacement || Boolean(replacingMember) || Boolean(raidMountBusy)}>
                                {replacingMember === key ? "Запуск замены..." : "Заменить диск"}
                              </button>
                            </div>
                          )}
                        </div>
                      );
                    })}
                    {array.level === "raid1" && !eligibleReplacementDisks.length && <span>Нет свободных пустых дисков для замены.</span>}
                  </div>
                )}
                <div className="raidArrayActions">
                  <button className="secondary" onClick={() => manageRaidMount(array, !array.mounted)} disabled={Boolean(raidMountBusy) || Boolean(replacingMember)}>
                    {raidMountBusy === (array.uuid || array.device) ? "Выполняется..." : array.mounted ? "Размонтировать том" : "Подключить том"}
                  </button>
                  <span>Операция меняет только монтирование файловой системы, сам RAID-массив и его участники остаются активными.</span>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {error && (
        <div className="diskError">
          <AlertTriangle />
          <div>
            <b>Ошибка операции с диском или инвентаризации</b>
            <span>{error}. Проверьте host-side агент и подключение Unix-сокета к контейнеру.</span>
          </div>
        </div>
      )}

      {loading ? (
        <div className="panel diskLoading">Получение списка дисков...</div>
      ) : inventory ? (
        <>
          <div className="diskSummary">
            <div><span>Дисков</span><b>{disks.length}</b></div>
            <div><span>Разделов</span><b>{partitionCount}</b></div>
            <div><span>Версия схемы</span><b>{inventory.schema_version}</b></div>
            <div><span>Источник</span><b>{'Host-side агент'}</b></div>
          </div>
          {disks.length ? (
            <div className="diskGrid">
              {disks.map((device) => (
                <DiskCard
                  key={device.path || device.name}
                  device={device}
                  onPrepare={prepareDisk}
                  onReformat={reformatDisk}
                  onMountExisting={mountExisting}
                  onUnmount={unmountDisk}
                  mounting={(device.children || []).some((p) => p.path === mountingPartition)}
                  unmounting={unmountingDevice === (device.path || device.name)}
                  preparing={preparingDevice === (device.path || device.name)}
                  reformatting={reformattingDevice === (device.path || device.name)}
                />
              ))}
            </div>
          ) : (
            <div className="panel diskLoading">Физические диски не обнаружены.</div>
          )}
        </>
      ) : !error ? (
        <div className="panel diskLoading">Нет данных для отображения.</div>
      ) : null}

      <div className="diskFootnote">
        <CheckCircle2 />
        Инвентаризация выполняется фиксированной командой lsblk. Операции выполняет ограниченный host-side агент; контейнер не получает доступ к /dev.
      </div>
    </div>
  );
}
