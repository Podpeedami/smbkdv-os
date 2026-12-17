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
