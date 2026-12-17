import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Folder, File, Upload, FolderPlus, Download, RefreshCw,
  Pencil, Trash2, ChevronRight, HardDrive, ArrowUp,
  Search, X, FileImage, FileText, Copy, MoveRight
} from 'lucide-react';

const API = '/api';

function token() {
  return localStorage.getItem('smb_token') || '';
}

async function request(path, options = {}) {
  const headers = { 'x-admin-token': token(), ...(options.headers || {}) };
  if (!(options.body instanceof FormData)) headers['Content-Type'] = 'application/json';
  const response = await fetch(API + path, { ...options, headers });
  if (!response.ok) {
    let message = await response.text();
    try { message = JSON.parse(message).detail || message; } catch {}
    throw new Error(message || `HTTP ${response.status}`);
  }
  const type = response.headers.get('content-type') || '';
  return type.includes('application/json') ? response.json() : response.blob();
}

function formatSize(bytes) {
  if (bytes == null) return '—';
  if (bytes < 1024) return bytes + ' Б';
  const units = ['КБ', 'МБ', 'ГБ', 'ТБ'];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit++; }
  return value.toLocaleString('ru-RU', { maximumFractionDigits: 1 }) + ' ' + units[unit];
}

function displayDate(timestamp) {
  return new Date(timestamp * 1000).toLocaleString('ru-RU', {
    day: '2-digit', month: '2-digit', year: 'numeric',
    hour: '2-digit', minute: '2-digit'
  });
}

export default function FileManager({ storages }) {
  const [storageId, setStorageId] = useState('');
  const [path, setPath] = useState('');
  const [items, setItems] = useState([]);
  const [filter, setFilter] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [newFolder, setNewFolder] = useState(false);
  const [folderName, setFolderName] = useState('');
  const [renameItem, setRenameItem] = useState(null);
  const [renameValue, setRenameValue] = useState('');
  const [transferItem, setTransferItem] = useState(null);
  const [transferOperation, setTransferOperation] = useState('copy');
  const [transferStorageId, setTransferStorageId] = useState('');
  const [transferPath, setTransferPath] = useState('');
  const uploadRef = useRef(null);

  useEffect(() => {
    if (storages.length && !storages.some(item => item.id === storageId)) {
      setStorageId(storages[0].id);
      setPath('');
    }
  }, [storages, storageId]);

  async function load(nextPath = path, nextStorage = storageId) {
    if (!nextStorage) return;
    setLoading(true);
    setError('');
    setNotice('');
    try {
      const query = new URLSearchParams({ storage_id: nextStorage, path: nextPath });
      const result = await request('/files/list?' + query.toString());
      setItems(result.items || []);
      setPath(result.path || '');
    } catch (err) {
      setError(err.message || 'Не удалось прочитать каталог');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (storageId) load('', storageId);
  }, [storageId]);

  const currentStorage = storages.find(item => item.id === storageId);
  const crumbs = useMemo(() => path ? path.split('/').filter(Boolean) : [], [path]);
  const visibleItems = useMemo(() => {
    const needle = filter.trim().toLocaleLowerCase();
    return needle ? items.filter(item => item.name.toLocaleLowerCase().includes(needle)) : items;
  }, [items, filter]);

  function joinPath(base, name) {
    return base ? base + '/' + name : name;
  }

  async function createFolder(event) {
    event.preventDefault();
    if (!folderName.trim()) return;
    setBusy(true);
    try {
      await request('/files/mkdir', {
        method: 'POST',
        body: JSON.stringify({ storage_id: storageId, path, name: folderName.trim() })
      });
      setFolderName('');
      setNewFolder(false);
      await load();
      setNotice('Папка создана');
    } catch (err) { setError(err.message); }
    finally { setBusy(false); }
  }

  async function uploadFiles(event) {
    const files = Array.from(event.target.files || []);
    event.target.value = '';
    if (!files.length) return;
    setBusy(true);
    setError('');
    let uploaded = 0;
    try {
      for (const file of files) {
        const form = new FormData();
        form.append('file', file, file.name);
        const query = new URLSearchParams({ storage_id: storageId, path });
        await request('/files/upload?' + query.toString(), { method: 'POST', body: form });
        uploaded++;
      }
      await load();
      setNotice('Загружено файлов: ' + uploaded);
    } catch (err) {
      setError((err.message || 'Ошибка загрузки') + '. Успешно загружено: ' + uploaded);
      await load();
    } finally { setBusy(false); }
  }

  async function download(item) {
    setBusy(true);
    try {
      const query = new URLSearchParams({ storage_id: storageId, path: joinPath(path, item.name) });
      const blob = await request('/files/download?' + query.toString());
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = item.name;
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      URL.revokeObjectURL(url);
    } catch (err) { setError(err.message); }
    finally { setBusy(false); }
  }

  async function rename() {
    if (!renameItem || !renameValue.trim()) return;
    setBusy(true);
    try {
      await request('/files/rename', {
        method: 'POST',
        body: JSON.stringify({
          storage_id: storageId,
          path: joinPath(path, renameItem.name),
          new_name: renameValue.trim()
        })
      });
      setRenameItem(null);
      await load();
      setNotice('Имя изменено');
    } catch (err) { setError(err.message); }
    finally { setBusy(false); }
  }

  async function remove(item) {
    const kind = item.type === 'directory' ? 'папку и всё её содержимое' : 'файл';
    if (!window.confirm('Удалить ' + kind + ' «' + item.name + '»? Это действие нельзя отменить.')) return;
    setBusy(true);
    try {
      const query = new URLSearchParams({ storage_id: storageId, path: joinPath(path, item.name) });
      await request('/files/delete?' + query.toString(), { method: 'DELETE' });
      await load();
      setNotice('Удалено: ' + item.name);
    } catch (err) { setError(err.message); }
    finally { setBusy(false); }
  }

  function startTransfer(item, operation) {
    setTransferItem(item);
    setTransferOperation(operation);
    setTransferStorageId(storageId);
    setTransferPath(path);
    setError('');
    setNotice('');
  }

  async function transfer() {
    if (!transferItem || !transferStorageId) return;
    if (transferOperation === 'move' && !window.confirm('Переместить «' + transferItem.name + '»? Исходный объект будет удалён из прежнего расположения.')) return;
    setBusy(true);
    setError('');
    try {
      await request('/files/transfer', {
        method: 'POST',
        body: JSON.stringify({
          source_storage_id: storageId,
          source_path: joinPath(path, transferItem.name),
          destination_storage_id: transferStorageId,
          destination_path: transferPath.trim().replace(/^\/+|\/+$/g, ''),
          operation: transferOperation
        })
      });
      const name = transferItem.name;
      const operation = transferOperation;
      setTransferItem(null);
      await load();
      setNotice((operation === 'move' ? 'Перемещено: ' : 'Скопировано: ') + name);
    } catch (err) { setError(err.message); }
    finally { setBusy(false); }
  }

  function openFolder(name) {
    load(joinPath(path, name));
  }

  function goParent() {
    const parent = crumbs.slice(0, -1).join('/');
    load(parent);
  }

  if (!storages.length) {
    return <div className="panel"><div className="empty"><HardDrive /><b>Нет доступных хранилищ</b><span>Проверьте точки монтирования и настройки Samba.</span></div></div>;
  }

  return (
    <div className="fileManager">
      <div className="pageHead fileManagerHead">
        <div>
          <h1>Файловый менеджер</h1>
          <p>Управление файлами и папками в подключённых хранилищах.</p>
        </div>
        <div className="fileToolbar">
          <button className="ghost" onClick={() => load()} disabled={loading || busy}><RefreshCw /> Обновить</button>
          <button className="ghost" onClick={() => setNewFolder(true)} disabled={busy}><FolderPlus /> Новая папка</button>
          <button className="primary" onClick={() => uploadRef.current?.click()} disabled={busy}><Upload /> Загрузить</button>
          <input ref={uploadRef} type="file" multiple hidden onChange={uploadFiles} />
        </div>
      </div>

      <div className="panel filePanel">
        <div className="fileManagerTop">
          <label className="storagePicker">
            <HardDrive />
            <select value={storageId} onChange={event => { setStorageId(event.target.value); setPath(''); }}>
              {storages.map(storage => <option key={storage.id} value={storage.id}>{storage.name}</option>)}
            </select>
          </label>
          <div className="fileSearch">
            <Search />
            <input value={filter} onChange={event => setFilter(event.target.value)} placeholder="Поиск в текущей папке" />
            {filter && <button className="icon" onClick={() => setFilter('')} title="Очистить"><X /></button>}
          </div>
        </div>

        <div className="fileBreadcrumbs">
          <button onClick={() => load('')} className={!path ? 'current' : ''}>{currentStorage?.name || 'Хранилище'}</button>
          {crumbs.map((crumb, index) => {
            const crumbPath = crumbs.slice(0, index + 1).join('/');
            return <React.Fragment key={crumbPath}><ChevronRight /><button className={index === crumbs.length - 1 ? 'current' : ''} onClick={() => load(crumbPath)}>{crumb}</button></React.Fragment>;
          })}
        </div>

        {error && <div className="fileMessage fileError">{error}</div>}
        {notice && <div className="fileMessage fileNotice">{notice}</div>}
        {newFolder && (
          <form className="fileInlineForm" onSubmit={createFolder}>
            <input autoFocus value={folderName} onChange={event => setFolderName(event.target.value)} placeholder="Название новой папки" maxLength={255} required />
            <button className="primary" disabled={busy}>Создать</button>
            <button type="button" className="ghost" onClick={() => setNewFolder(false)}>Отмена</button>
          </form>
        )}
        {renameItem && (
          <form className="fileInlineForm" onSubmit={event => { event.preventDefault(); rename(); }}>
            <input autoFocus value={renameValue} onChange={event => setRenameValue(event.target.value)} maxLength={255} required />
            <button className="primary" disabled={busy}>Сохранить</button>
            <button type="button" className="ghost" onClick={() => setRenameItem(null)}>Отмена</button>
          </form>
        )}

        {transferItem && (
          <form className="fileInlineForm" onSubmit={event => { event.preventDefault(); transfer(); }}>
            <b>{transferOperation === 'move' ? 'Переместить' : 'Копировать'}: {transferItem.name}</b>
            <label>Хранилище назначения
              <select value={transferStorageId} onChange={event => setTransferStorageId(event.target.value)}>
                {storages.map(storage => <option key={storage.id} value={storage.id}>{storage.name}</option>)}
              </select>
            </label>
            <label>Папка назначения (путь от корня хранилища)
              <input value={transferPath} onChange={event => setTransferPath(event.target.value)} placeholder="Пусто — корень хранилища" />
            </label>
            <button className="primary" disabled={busy}>{transferOperation === 'move' ? 'Переместить' : 'Копировать'}</button>
            <button type="button" className="ghost" onClick={() => setTransferItem(null)} disabled={busy}>Отмена</button>
          </form>
        )}

        <div className="fileTableWrap">
          <table className="fileTable">
            <thead><tr><th>Имя</th><th>Размер</th><th>Изменён</th><th className="fileActionsHead">Действия</th></tr></thead>
            <tbody>
              {path && <tr className="fileParentRow"><td colSpan="4"><button className="fileNameButton" onClick={goParent}><ArrowUp /> ..</button></td></tr>}
              {visibleItems.map(item => (
                <tr key={item.name}>
                  <td>
                    <button className="fileNameButton" onClick={() => item.type === 'directory' ? openFolder(item.name) : null}>
                      {item.type === 'directory' ? <Folder /> : (item.name.match(/\.(png|jpe?g|gif|webp|svg)$/i) ? <FileImage /> : item.name.match(/\.(txt|md|log|json|ya?ml|csv)$/i) ? <FileText /> : <File />)}
                      <span>{item.name}</span>
                    </button>
                  </td>
                  <td>{item.type === 'directory' ? 'Папка' : formatSize(item.size)}</td>
                  <td>{displayDate(item.modified)}</td>
                  <td>
                    <div className="fileActions">
                      {item.type === 'file' && <button className="icon" title="Скачать" onClick={() => download(item)} disabled={busy}><Download /></button>}
                      <button className="icon" title="Копировать" onClick={() => startTransfer(item, 'copy')} disabled={busy}><Copy /></button>
                      <button className="icon" title="Переместить" onClick={() => startTransfer(item, 'move')} disabled={busy}><MoveRight /></button>
                      <button className="icon" title="Переименовать" onClick={() => { setRenameItem(item); setRenameValue(item.name); }} disabled={busy}><Pencil /></button>
                      <button className="danger" title="Удалить" onClick={() => remove(item)} disabled={busy}><Trash2 /></button>
                    </div>
                  </td>
                </tr>
              ))}
              {!loading && !visibleItems.length && <tr><td colSpan="4" className="fileEmpty">{filter ? 'Ничего не найдено' : 'Папка пуста'}</td></tr>}
            </tbody>
          </table>
          {loading && <div className="fileLoading">Загрузка...</div>}
        </div>
        <div className="fileFooter">
          <span>{visibleItems.length} объектов</span>
          <span>{currentStorage?.path}{path ? '/' + path : ''}</span>
        </div>
      </div>
    </div>
  );
}
