import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Clock3,
  HardDrive,
  RefreshCw
} from 'lucide-react';
import './StoragePage.css';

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

function StorageCard({ storage }) {
  const percent = storage.used_percent;
  const level = percent >= 90 ? 'critical' : percent >= 80 ? 'warning' : 'normal';

  return (
    <article className="storageCard">
      <div className="storageCardHead">
        <div className="storageIcon"><HardDrive /></div>
        <div className="storageTitle">
          <h2>{storage.name}</h2>
          <code>{storage.id}</code>
        </div>
        <span className={storage.available ? 'storageStatus online' : 'storageStatus offline'}>
          {storage.available ? <><CheckCircle2 /> Доступно</> : <><AlertTriangle /> Недоступно</>}
        </span>
      </div>

      <div className="storagePath">{storage.path}</div>

      {storage.available ? (
        <>
          <div className="storageUsageHead">
            <b>Использовано</b>
            <strong>{percent ?? 0}%</strong>
          </div>
          <div
            className="storageProgress"
            role="progressbar"
            aria-label={`Заполнение ${storage.name}`}
            aria-valuemin="0"
            aria-valuemax="100"
            aria-valuenow={percent ?? 0}
          >
            <span className={level} style={{ width: `${Math.min(100, Math.max(0, percent ?? 0))}%` }} />
          </div>

          <div className="storageMetrics">
            <div><span>Всего</span><b>{formatBytes(storage.total_bytes)}</b></div>
            <div><span>Занято</span><b>{formatBytes(storage.used_bytes)}</b></div>
            <div><span>Свободно</span><b>{formatBytes(storage.free_bytes)}</b></div>
            <div><span>Доступно приложению</span><b>{formatBytes(storage.available_bytes)}</b></div>
          </div>

          <div className="storageDetails">
            <span>Файловая система <b>{storage.filesystem || 'Не определена'}</b></span>
            <span>Точка монтирования <b>{storage.mount_target || 'Не определена'}</b></span>
            <span>Источник <b>{storage.mount_source || 'Не определён'}</b></span>
            <span>Точка монтирования корня <b>{storage.is_mountpoint ? 'Да' : 'Нет'}</b></span>
          </div>
        </>
      ) : (
        <div className="storageUnavailable">
          <AlertTriangle />
          <span>{storage.reason || 'Хранилище недоступно'}</span>
        </div>
      )}
    </article>
  );
}

export default function StoragePage() {
  const [storages, setStorages] = useState([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState('');
  const [updatedAt, setUpdatedAt] = useState(null);

  const load = useCallback(async (background = false) => {
    if (background) setRefreshing(true);
    else setLoading(true);

    try {
      const response = await fetch(API + '/storages/stats', {
        headers: {
          'x-admin-token': localStorage.getItem('smb_token') || ''
        }
      });
      if (!response.ok) {
        const message = await response.text();
        if (response.status === 401 || response.status === 403) {
          throw new Error('Нет доступа. Проверьте ADMIN_TOKEN и войдите повторно.');
        }
        throw new Error(message || `HTTP ${response.status}`);
      }

      const data = await response.json();
      setStorages(data);
      setUpdatedAt(new Date());
      setError('');
    } catch (err) {
      setError(err.message || 'Не удалось получить статистику хранилищ');
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    load();
    const interval = window.setInterval(() => load(true), 30000);
    return () => window.clearInterval(interval);
  }, [load]);

  const availableCount = storages.filter((item) => item.available).length;
  const totalCapacity = storages
    .filter((item) => item.available)
    .reduce((sum, item) => sum + (item.total_bytes || 0), 0);
  const availableSpace = storages
    .filter((item) => item.available)
    .reduce((sum, item) => sum + (item.available_bytes || 0), 0);

  return (
    <div className="storagePage">
      <div className="pageHead storagePageHead">
        <div>
          <h1>Хранилища</h1>
          <p>Состояние файловых систем и использование дискового пространства.</p>
        </div>
        <button className="primary" onClick={() => load(true)} disabled={refreshing}>
          <RefreshCw className={refreshing ? 'storageSpin' : ''} />
          {refreshing ? 'Обновление...' : 'Обновить'}
        </button>
      </div>

      {error && <div className="storageError"><AlertTriangle />{error}</div>}

      <div className="storageSummary">
        <div><span>Настроено</span><b>{storages.length}</b></div>
        <div><span>Доступно</span><b>{availableCount}</b></div>
        <div><span>Общий объём</span><b>{formatBytes(totalCapacity)}</b></div>
        <div><span>Доступно приложению</span><b>{formatBytes(availableSpace)}</b></div>
      </div>

      {loading ? (
        <div className="panel storageLoading">Получение статистики хранилищ...</div>
      ) : storages.length ? (
        <div className="storageGrid">
          {storages.map((storage) => <StorageCard key={storage.id} storage={storage} />)}
        </div>
      ) : (
        <div className="panel storageLoading">Хранилища не настроены.</div>
      )}

      <div className="storageFootnote">
        <div><Clock3 /> Автообновление каждые 30 секунд</div>
        <span>Последнее обновление: {updatedAt ? updatedAt.toLocaleTimeString('ru-RU') : '—'}</span>
        <p>Показаны данные файловых систем, видимых внутри контейнера. Источник монтирования не является подтверждением физической модели диска или его SMART-состояния.</p>
      </div>
    </div>
  );
}
