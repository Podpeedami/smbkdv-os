import React, { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  LayoutDashboard,
  Users,
  FolderOpen,
  HardDrive,
  Plus,
  Trash2,
  KeyRound,
  ShieldCheck,
  Server,
  Menu,
  X,
  Sun,
  Moon,
  ChevronRight,
  LockKeyhole,
  LogOut,
  Settings,
  FileText
} from 'lucide-react';
import './style.css';
import FileManager from './FileManager';
import StoragePage from './StoragePage';
import DiskPage from './DiskPage';

const API = '/api';

function getToken() {
  return localStorage.getItem('smb_token') || '';
}

async function api(path, opts = {}) {
  const token = getToken();

  const headers = {
    'Content-Type': 'application/json',
    'x-admin-token': token,
    ...(opts.headers || {})
  };

  const response = await fetch(API + path, {
    ...opts,
    headers
  });

  if (!response.ok) {
    const message = await response.text();

    if (response.status === 401 || response.status === 403) {
      throw new Error('Неверный ADMIN_TOKEN');
    }

    throw new Error(message || `HTTP ${response.status}`);
  }

  return response.json();
}

function Login({ onLogin }) {
  const [token, setToken] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  async function submit(event) {
    event.preventDefault();

    if (!token.trim()) {
      setError('Введите ADMIN_TOKEN');
      return;
    }

    setLoading(true);
    setError('');

    try {
      localStorage.setItem('smb_token', token.trim());

      await api('/info');

      onLogin();
    } catch (error) {
      localStorage.removeItem('smb_token');
      setError(error.message || 'Не удалось подключиться к API');
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="loginPage">
      <div className="loginCard">
        <div className="loginLogo">
          <Server />
        </div>

        <h1>SMB Manager</h1>

        <p className="loginSubtitle">
          Панель управления SMB-сервером
        </p>

        <form onSubmit={submit}>
          <label>
            ADMIN_TOKEN
            <div className="loginInput">
              <LockKeyhole />
              <input
                type="password"
                value={token}
                onChange={(event) => setToken(event.target.value)}
                placeholder="Введите токен администратора"
                autoFocus
              />
            </div>
          </label>

          {error && (
            <div className="loginError">
              {error}
            </div>
          )}

          <button
            type="submit"
            className="primary loginButton"
            disabled={loading}
          >
            <KeyRound />
            {loading ? 'Проверка...' : 'Войти'}
          </button>
        </form>
      </div>
    </div>
  );
}

function Modal({ title, children, onClose }) {
  return (
    <div className="overlay">
      <div className="modal">
        <div className="modalHead">
          <h2>{title}</h2>

          <button className="icon" onClick={onClose}>
            <X />
          </button>
        </div>

        {children}
      </div>
    </div>
  );
}

function Card({ icon: Icon, title, value }) {
  return (
    <div className="card">
      <div className="cardIcon">
        <Icon />
      </div>

      <span>{title}</span>
      <strong>{value}</strong>
    </div>
  );
}

function Empty({ text }) {
  return (
    <div className="empty">
      <FolderOpen />

      <b>{text}</b>

      <span>
        Создайте первый ресурс, чтобы он появился здесь.
      </span>
    </div>
  );
}

function App({ onLogout }) {
  const [page, setPage] = useState(
    window.__SMBKDV_PENDING_PAGE__ || 'dashboard'
  );
  const [users, setUsers] = useState([]);
  const [groups, setGroups] = useState([]);
  const [shares, setShares] = useState({});
  const [info, setInfo] = useState({});
  const [storages, setStorages] = useState([]);
  const [dark] = useState(localStorage.getItem('dark') !== '0');

  const load = async () => {
    try {
      const [usersData, groupsData, sharesData, infoData, storagesData] =
        await Promise.all([
          api('/users'),
          api('/groups'),
          api('/shares'),
          api('/info'),
          api('/storages')
        ]);

      setUsers(usersData);
      setGroups(groupsData);
      setShares(sharesData);
      setInfo(infoData);
      setStorages(storagesData);
    } catch (error) {
      if (
        error.message.includes('ADMIN_TOKEN') ||
        error.message.includes('401') ||
        error.message.includes('403')
      ) {
        localStorage.removeItem('smb_token');
        onLogout();
        return;
      }

      console.error('SMB Manager API:', error);
      alert('Ошибка API: ' + error.message);
    }
  };

  useEffect(() => {
    load();
  }, []);

  useEffect(() => {
    const navigate = (event) => {
      const next = event.detail;
      const allowed = [
        'dashboard', 'users', 'groups', 'shares',
        'files', 'storages', 'disks'
      ];
      if (allowed.includes(next)) setPage(next);
    };

    window.addEventListener('smbkdv:navigate', navigate);
    return () => window.removeEventListener('smbkdv:navigate', navigate);
  }, []);

  return (
    <div className={'app' + (dark ? ' dark' : '')}>
      <section className="content">
        {page === 'dashboard' ? (
          <Dashboard users={users} shares={shares} setPage={setPage} />
        ) : page === 'users' ? (
          <UsersPage users={users} reload={load} />
        ) : page === 'groups' ? (
          <GroupsPage groups={groups} users={users} reload={load} />
        ) : page === 'shares' ? (
          <SharesPage
            shares={shares}
            users={users}
            groups={groups}
            storages={storages}
            reload={load}
          />
        ) : page === 'disks' ? (
          <DiskPage />
        ) : page === 'storages' ? (
          <StoragePage />
        ) : (
          <FileManager storages={storages} />
        )}
      </section>
    </div>
  );
}
function Dashboard({
  users,
  shares,
  setPage
}) {
  const list = Object.entries(shares);

  const access = list.reduce(
    (total, [, share]) =>
      total + Object.keys(share.access || {}).length,
    0
  );

  return (
    <>
      <div className="hero">
        <div>
          <div className="eyebrow">
            SERVER OVERVIEW
          </div>

          <h1>Управление SMB</h1>

          <p>
            Создавайте сетевые папки и управляйте
            доступом пользователей из одной современной
            панели.
          </p>
        </div>

        <button
          className="primary"
          onClick={() => setPage('shares')}
        >
          <Plus />
          Создать SMB-папку
        </button>
      </div>

      <div className="cards">
        <Card
          icon={Users}
          title="Пользователи"
          value={users.length}
        />

        <Card
          icon={FolderOpen}
          title="SMB-папки"
          value={list.length}
        />

        <Card
          icon={ShieldCheck}
          title="Права доступа"
          value={access}
        />

        <Card
          icon={Server}
          title="Сервер"
          value="Online"
        />
      </div>

      <div className="panel">
        <div className="panelTitle">
          <div>
            <h2>SMB-папки</h2>

            <span>
              Последние сетевые ресурсы
            </span>
          </div>

          <button
            className="ghost"
            onClick={() => setPage('shares')}
          >
            Все папки
            <ChevronRight />
          </button>
        </div>

        {list.length ? (
          <div>
            {list.slice(0, 6).map(([name, share]) => (
              <div className="row" key={name}>
                <div className="avatar">
                  <FolderOpen />
                </div>

                <div className="grow">
                  <b>{name}</b>

                  <small>
                    \\SERVER\{name} ·{' '}
                    {Object.keys(
                      share.access || {}
                    ).length}{' '}
                    пользователей
                  </small>
                </div>

                <span className="pill">
                  Активна
                </span>
              </div>
            ))}
          </div>
        ) : (
          <Empty text="Пока нет SMB-папок" />
        )}
      </div>
    </>
  );
}

function GroupsPage({ groups, users, reload }) {
  const [name, setName] = useState('');
  const [selected, setSelected] = useState('');
  const [username, setUsername] = useState('');
  const [busy, setBusy] = useState(false);

  async function createGroup(event) {
    event.preventDefault();
    setBusy(true);
    try {
      await api('/groups', { method: 'POST', body: JSON.stringify({ name: name.trim() }) });
      setName('');
      await reload();
    } catch (error) {
      alert(error.message);
    } finally {
      setBusy(false);
    }
  }

  async function addMember(event) {
    event.preventDefault();
    if (!selected || !username) return;
    setBusy(true);
    try {
      await api('/groups/' + encodeURIComponent(selected) + '/members', {
        method: 'POST', body: JSON.stringify({ username })
      });
      setUsername('');
      await reload();
    } catch (error) {
      alert(error.message);
    } finally {
      setBusy(false);
    }
  }

  async function removeMember(group, member) {
    if (!confirm('Убрать пользователя ' + member + ' из группы ' + group + '?')) return;
    setBusy(true);
    try {
      await api('/groups/' + encodeURIComponent(group) + '/members/' + encodeURIComponent(member), { method: 'DELETE' });
      await reload();
    } catch (error) {
      alert(error.message);
    } finally {
      setBusy(false);
    }
  }

  async function deleteGroup(group) {
    if (!confirm('Удалить группу ' + group + '? Группа должна быть пустой.')) return;
    setBusy(true);
    try {
      await api('/groups/' + encodeURIComponent(group), { method: 'DELETE' });
      if (selected === group) setSelected('');
      await reload();
    } catch (error) {
      alert(error.message);
    } finally {
      setBusy(false);
    }
  }

  const current = groups.find((group) => group.name === selected);
  const assignableUsers = users.filter((user) => !(current?.members || []).includes(user));

  return (
    <div className="groupsPage">
      <div className="pageHead groupsPageHead">
        <div>
          <h1>Группы</h1>
          <p>Объединяйте пользователей для централизованного управления доступом.</p>
        </div>
        <div className="groupsCount"><Users /><span>{groups.length} {groups.length === 1 ? 'группа' : 'групп'}</span></div>
      </div>

      <div className="groupsForms">
        <section className="panel groupFormCard">
          <div className="groupFormHeading">
            <div className="groupFormIcon"><Plus /></div>
            <div><h2>Создать группу</h2><p>Новая управляемая Linux-группа</p></div>
          </div>
          <form onSubmit={createGroup} className="groupForm">
            <label>Имя группы
              <input value={name} onChange={(event) => setName(event.target.value)} placeholder="например, media_rw" pattern="[a-zA-Z0-9._-]{1,32}" maxLength={32} required />
              <small>Латинские буквы, цифры, точка, дефис и подчёркивание. До 32 символов.</small>
            </label>
            <button className="primary" disabled={busy || !name.trim()}><Plus /> Создать группу</button>
          </form>
        </section>

        <section className="panel groupFormCard">
          <div className="groupFormHeading">
            <div className="groupFormIcon members"><Users /></div>
            <div><h2>Добавить участника</h2><p>Включить существующего SMB-пользователя</p></div>
          </div>
          <form onSubmit={addMember} className="groupForm">
            <label>Группа
              <select value={selected} onChange={(event) => { setSelected(event.target.value); setUsername(''); }} required>
                <option value="">Выберите группу</option>
                {groups.filter((group) => group.available).map((group) => <option key={group.name} value={group.name}>{group.name}</option>)}
              </select>
            </label>
            <label>Пользователь
              <select value={username} onChange={(event) => setUsername(event.target.value)} required disabled={!selected || !assignableUsers.length}>
                <option value="">{!selected ? 'Сначала выберите группу' : assignableUsers.length ? 'Выберите пользователя' : 'Нет доступных пользователей'}</option>
                {assignableUsers.map((user) => <option key={user} value={user}>{user}</option>)}
              </select>
            </label>
            <button className="primary" disabled={busy || !selected || !username}><Plus /> Добавить участника</button>
          </form>
        </section>
      </div>

      <section className="panel groupsListPanel">
        <div className="groupsListHead">
          <div><h2>Управляемые группы</h2><p>Группы, созданные через SMB Manager</p></div>
          <span className="groupsListCount">{groups.length}</span>
        </div>
        {groups.length ? (
          <div className="groupsTableWrap">
            <table className="groupsTable">
              <thead><tr><th>Группа</th><th>GID</th><th>Участники</th><th>Состояние</th><th aria-label="Действия" /></tr></thead>
              <tbody>
                {groups.map((group) => (
                  <tr key={group.name}>
                    <td><div className="groupNameCell"><span className="groupAvatar"><Users /></span><b>{group.name}</b></div></td>
                    <td><code className="groupGid">{group.gid ?? '—'}</code></td>
                    <td>
                      {group.members.length ? (
                        <div className="groupMembers">
                          {group.members.map((member) => (
                            <span className="groupMemberTag" key={member}>{member}
                              <button type="button" disabled={busy} title={'Убрать ' + member} aria-label={'Убрать ' + member + ' из группы ' + group.name} onClick={() => removeMember(group.name, member)}>×</button>
                            </span>
                          ))}
                        </div>
                      ) : <span className="groupNoMembers">Нет участников</span>}
                    </td>
                    <td><span className={'groupStatus ' + (group.available ? 'active' : 'unavailable')}><i />{group.available ? 'Активна' : 'Недоступна'}</span></td>
                    <td className="groupActionsCell"><button className="danger groupDelete" disabled={busy || group.members.length > 0} title={group.members.length ? 'Сначала удалите участников' : 'Удалить группу'} aria-label={'Удалить группу ' + group.name} onClick={() => deleteGroup(group.name)}><Trash2 /></button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="groupsEmpty"><div><Users /></div><b>Групп пока нет</b><span>Создайте первую группу с помощью формы выше.</span></div>
        )}
      </section>

      <div className="groupsNotice"><ShieldCheck /><p><b>О членстве в группах</b><span>Изменения сохраняются в /state/state.json и восстанавливаются после пересоздания контейнера. Новое членство применяется к новым SMB-сеансам; для обновления существующего подключения может потребоваться переподключение.</span></p></div>
    </div>
  );
}

function UsersPage({ users, reload }) {
  const [modal, setModal] = useState(false);
  const [passwordUser, setPasswordUser] = useState(null);

  return (
    <>
      <div className="pageHead">
        <div>
          <h1>Пользователи</h1>
          <p>Учётные записи Samba и доступ к сетевым ресурсам.</p>
        </div>

        <button className="primary" onClick={() => setModal(true)}>
          <Plus />
          Создать пользователя
        </button>
      </div>

      <div className="panel">
        {users.length ? (
          <table>
            <thead>
              <tr>
                <th>Пользователь</th>
                <th>Тип</th>
                <th>Статус</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {users.map((username) => (
                <tr key={username}>
                  <td>
                    <div className="user">
                      <div className="avatar">{username[0].toUpperCase()}</div>
                      <b>{username}</b>
                    </div>
                  </td>
                  <td>SMB user</td>
                  <td><span className="pill">Активен</span></td>
                  <td>
                    <div className="actions">
                      <button
                        className="ghost"
                        title="Изменить пароль"
                        aria-label={`Изменить пароль пользователя ${username}`}
                        onClick={() => setPasswordUser(username)}
                      >
                        <KeyRound />
                      </button>
                      <button
                        className="danger"
                        title="Удалить пользователя"
                        aria-label={`Удалить пользователя ${username}`}
                        onClick={async () => {
                          if (confirm('Удалить пользователя?')) {
                            try {
                              await api(
                                '/users/' + encodeURIComponent(username),
                                { method: 'DELETE' }
                              );
                              reload();
                            } catch (error) {
                              alert(error.message);
                            }
                          }
                        }}
                      >
                        <Trash2 />
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <Empty text="Нет пользователей" />
        )}
      </div>

      {modal && (
        <UserModal close={() => setModal(false)} reload={reload} />
      )}

      {passwordUser && (
        <PasswordModal
          username={passwordUser}
          close={() => setPasswordUser(null)}
        />
      )}
    </>
  );
}

function UserModal({ close, reload }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [passwordConfirm, setPasswordConfirm] = useState('');

  return (
    <Modal title="Создать пользователя" onClose={close}>
      <form
        onSubmit={async (event) => {
          event.preventDefault();

          if (password !== passwordConfirm) {
            alert('Пароли не совпадают');
            return;
          }

          try {
            await api('/users', {
              method: 'POST',
              body: JSON.stringify({
                username,
                password,
                password_confirm: passwordConfirm
              })
            });
            close();
            reload();
          } catch (error) {
            alert(error.message);
          }
        }}
      >
        <label>
          Логин
          <input
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            placeholder="ivanov"
            autoComplete="username"
            required
          />
        </label>

        <label>
          Пароль
          <input
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            autoComplete="new-password"
            minLength={4}
            maxLength={128}
            required
          />
        </label>

        <label>
          Подтверждение пароля
          <input
            type="password"
            value={passwordConfirm}
            onChange={(event) => setPasswordConfirm(event.target.value)}
            autoComplete="new-password"
            minLength={4}
            maxLength={128}
            required
          />
        </label>

        <div className="actions">
          <button type="button" className="ghost" onClick={close}>
            Отмена
          </button>
          <button className="primary">
            <KeyRound />
            Создать
          </button>
        </div>
      </form>
    </Modal>
  );
}

function PasswordModal({ username, close }) {
  const [password, setPassword] = useState('');
  const [passwordConfirm, setPasswordConfirm] = useState('');

  return (
    <Modal title={`Изменить пароль: ${username}`} onClose={close}>
      <form
        onSubmit={async (event) => {
          event.preventDefault();

          if (password !== passwordConfirm) {
            alert('Пароли не совпадают');
            return;
          }

          try {
            await api(
              '/users/' + encodeURIComponent(username) + '/password',
              {
                method: 'PUT',
                body: JSON.stringify({
                  password,
                  password_confirm: passwordConfirm
                })
              }
            );
            alert('Пароль пользователя изменён');
            close();
          } catch (error) {
            alert(error.message);
          }
        }}
      >
        <label>
          Новый пароль
          <input
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            autoComplete="new-password"
            minLength={4}
            maxLength={128}
            required
          />
        </label>

        <label>
          Подтверждение нового пароля
          <input
            type="password"
            value={passwordConfirm}
            onChange={(event) => setPasswordConfirm(event.target.value)}
            autoComplete="new-password"
            minLength={4}
            maxLength={128}
            required
          />
        </label>

        <div className="actions">
          <button type="button" className="ghost" onClick={close}>
            Отмена
          </button>
          <button className="primary">
            <KeyRound />
            Сохранить пароль
          </button>
        </div>
      </form>
    </Modal>
  );
}

function SharesPage({
  shares,
  users,
  groups,
  storages,
  reload
}) {
  const [modal, setModal] = useState(false);
  const [selected, setSelected] = useState(null);
  const [selectedSettings, setSelectedSettings] = useState(null);
  const [selectedAcl, setSelectedAcl] = useState(null);

  const list = Object.entries(shares);

  return (
    <>
      <div className="pageHead">
        <div>
          <h1>SMB-папки</h1>

          <p>
            Сетевые ресурсы, пути и права доступа.
          </p>
        </div>

        <button
          className="primary"
          onClick={() => setModal(true)}
        >
          <Plus />
          Создать папку
        </button>
      </div>

      {list.length ? (
        <div className="grid">
          {list.map(([name, share]) => (
            <div
              className="shareCard"
              key={name}
            >
              <div className="shareTop">
                <div className="folderIcon">
                  <FolderOpen />
                </div>

                <button
                  className="danger"
                  onClick={async () => {
                    if (
                      confirm(
                        'Удалить SMB-ресурс из Samba? Файлы на диске останутся без изменений.'
                      )
                    ) {
                      await api(
                        '/shares/' +
                          encodeURIComponent(name),
                        {
                          method: 'DELETE'
                        }
                      );

                      reload();
                    }
                  }}
                >
                  <Trash2 />
                </button>
              </div>

              <h2>{name}</h2>

              <code>
                \\SERVER\{name}
              </code>

              <p>
                {share.comment ||
                  'Без описания'}
              </p>

              <div className="accessPreview">
                {Object.entries(
                  share.access || {}
                )
                  .slice(0, 4)
                  .map(([username, access]) => (
                    <span key={username}>
                      {username}{' '}
                      <b>{access}</b>
                    </span>
                  ))}
              </div>

              <button
                className="manage"
                onClick={() =>
                  setSelectedSettings([name, share])
                }
              >
                <Settings />
                Настройки папки
                <ChevronRight />
              </button>

              <button
                className="manage"
                onClick={() =>
                  setSelected([
                    name,
                    share
                  ])
                }
              >
                Управление доступом
                <ChevronRight />
              </button>

              <button
                className="manage"
                onClick={() => setSelectedAcl([name, share])}
              >
                <FileText />
                Фактические ACL
                <ChevronRight />
              </button>
            </div>
          ))}
        </div>
      ) : (
        <div className="panel">
          <Empty text="Нет SMB-папок" />
        </div>
      )}

      {modal && (
        <ShareModal
          storages={storages}
          close={() => setModal(false)}
          reload={reload}
        />
      )}

      {selected && (
        <AccessModal
          share={selected}
          users={users}
          groups={groups}
          close={() => setSelected(null)}
          reload={reload}
        />
      )}

      {selectedSettings && (
        <ShareSettingsModal
          share={selectedSettings}
          close={() => setSelectedSettings(null)}
          reload={reload}
        />
      )}

      {selectedAcl && (
        <AclModal
          share={selectedAcl}
          close={() => setSelectedAcl(null)}
        />
      )}
    </>
  );
}



function AclModal({ share, close }) {
  const [name, shareData] = share;
  const [recursive, setRecursive] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError('');
    setResult(null);

    api(
      '/shares/' + encodeURIComponent(name) +
      '/acl?recursive=' + (recursive ? 'true' : 'false')
    )
      .then((data) => {
        if (active) setResult(data);
      })
      .catch((err) => {
        if (active) setError(err.message || 'Не удалось прочитать ACL');
      })
      .finally(() => {
        if (active) setLoading(false);
      });

    return () => {
      active = false;
    };
  }, [name, recursive]);

  return (
    <Modal title={'Фактические ACL · ' + name} onClose={close}>
      <div className="aclViewer">
        <div className="path">
          <b>Путь:</b> {shareData.path || shareData.name || name}
        </div>

        <label className="checkbox aclRecursiveToggle">
          <input
            type="checkbox"
            checked={recursive}
            onChange={(event) => setRecursive(event.target.checked)}
          />
          Показать ACL вложенных файлов и папок (до 200 объектов)
        </label>

        {loading && <div className="aclViewerMessage">Чтение ACL...</div>}
        {error && <div className="aclViewerError">{error}</div>}

        {result && (
          <>
            <div className="aclViewerMeta">
              Получено объектов: <b>{result.entries_count}</b>
              {result.truncated && (
                <span>Показаны первые 200 объектов. Содержимое сокращено.</span>
              )}
            </div>
            <pre className="aclOutput">{result.acl || 'ACL не найдены.'}</pre>
          </>
        )}

        <div className="path aclViewerHelp">
          Это фактические POSIX ACL файловой системы, прочитанные командой getfacl.
          Просмотр не изменяет права. Имена пользователей и групп могут отображаться
          числовыми идентификаторами, если они не известны системе.
        </div>

        <div className="actions">
          <button type="button" className="ghost" onClick={close}>Закрыть</button>
        </div>
      </div>
    </Modal>
  );
}


function ShareSettingsModal({ share, close, reload }) {
  const [name, shareData] = share;
  const current = shareData.settings || {};
  const [browseable, setBrowseable] = useState(current.browseable ?? true);
  const [oplocks, setOplocks] = useState(current.oplocks ?? true);
  const [level2Oplocks, setLevel2Oplocks] = useState(current.level2_oplocks ?? true);
  const [strictLocking, setStrictLocking] = useState(current.strict_locking ?? false);
  const [createMask, setCreateMask] = useState(current.create_mask || '0660');
  const [directoryMask, setDirectoryMask] = useState(current.directory_mask || '0770');
  const [smbEncrypt, setSmbEncrypt] = useState(current.smb_encrypt || 'off');
  const [saving, setSaving] = useState(false);

  async function submit(event) {
    event.preventDefault();
    setSaving(true);
    try {
      await api('/shares/' + encodeURIComponent(name) + '/settings', {
        method: 'PUT',
        body: JSON.stringify({
          browseable,
          oplocks,
          level2_oplocks: level2Oplocks,
          strict_locking: strictLocking,
          create_mask: createMask,
          directory_mask: directoryMask,
          smb_encrypt: smbEncrypt
        })
      });
      await reload();
      close();
    } catch (error) {
      alert(error.message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal title={'Настройки · ' + name} onClose={close}>
      <form onSubmit={submit}>
        <label className="checkbox">
          <input type="checkbox" checked={browseable} onChange={(e) => setBrowseable(e.target.checked)} />
          Показывать папку при просмотре сети (browseable)
        </label>
        <label className="checkbox">
          <input type="checkbox" checked={oplocks} onChange={(e) => setOplocks(e.target.checked)} />
          Opportunistic locking (oplocks)
        </label>
        <label className="checkbox">
          <input type="checkbox" checked={level2Oplocks} onChange={(e) => setLevel2Oplocks(e.target.checked)} />
          Level 2 oplocks (кэширование чтения)
        </label>
        <label className="checkbox">
          <input type="checkbox" checked={strictLocking} onChange={(e) => setStrictLocking(e.target.checked)} />
          Строгая проверка блокировок (strict locking)
        </label>

        <label>
          Маска прав для новых файлов (create mask)
          <select value={createMask} onChange={(e) => setCreateMask(e.target.value)}>
            <option value="0600">0600 — владелец: чтение и запись; остальные: нет</option>
            <option value="0640">0640 — владелец: чтение и запись; группа: чтение</option>
            <option value="0660">0660 — владелец и группа: чтение и запись</option>
            <option value="0664">0664 — владелец и группа: чтение и запись; остальные: чтение</option>
            <option value="0666">0666 — чтение и запись для всех</option>
          </select>
        </label>
        <label>
          Маска прав для новых папок (directory mask)
          <select value={directoryMask} onChange={(e) => setDirectoryMask(e.target.value)}>
            <option value="0700">0700 — владелец: полный доступ</option>
            <option value="0750">0750 — владелец: полный доступ; группа: просмотр и вход</option>
            <option value="0770">0770 — владелец и группа: полный доступ</option>
            <option value="0775">0775 — владелец и группа: полный доступ; остальные: просмотр и вход</option>
            <option value="0777">0777 — полный доступ для всех</option>
          </select>
        </label>
        <div className="path maskHelp">
          Как читать маску: первая цифра обычно 0, затем права владельца, группы и остальных. R — чтение, W — запись, X — выполнение (для папок — возможность входить и открывать содержимое). Маска ограничивает права, которые Samba может назначить новому объекту; сама по себе она не выдаёт доступ пользователю и не отменяет ограничения ACL.
        </div>
        <label>
          Шифрование SMB
          <select value={smbEncrypt} onChange={(e) => setSmbEncrypt(e.target.value)}>
            <option value="off">Выключено</option>
            <option value="desired">По запросу клиента</option>
            <option value="required">Обязательно</option>
          </select>
        </label>
        <div className="path">
          Параметры применяются только к этой SMB-папке. Шифрование может снизить скорость и потребовать поддержки со стороны клиента. Oplocks влияют на кэширование, но не гарантируют ускорение передачи.
        </div>
        <div className="actions">
          <button type="button" className="ghost" onClick={close}>Отмена</button>
          <button className="primary" disabled={saving}>
            <Settings />
            {saving ? 'Применение...' : 'Сохранить'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

function ShareModal({ close, reload, storages }) {
  const [name, setName] = useState('');
  const [storage, setStorage] = useState('primary');
  const [path, setPath] = useState('');
  const [comment, setComment] = useState('');
  const [guest, setGuest] = useState(false);
  const [guestAccess, setGuestAccess] = useState('RO');

  return (
    <Modal
      title="Создать SMB-папку"
      onClose={close}
    >
      <form
        onSubmit={async (event) => {
          event.preventDefault();

          try {
            await api('/shares', {
              method: 'POST',
              body: JSON.stringify({
                name,
                storage,
                path,
                comment,
                guest,
                guest_access: guestAccess
              })
            });

            close();
            reload();
          } catch (error) {
            alert(error.message);
          }
        }}
      >
        <label>
          Название

          <input
            value={name}
            onChange={(event) =>
              setName(event.target.value)
            }
            placeholder="Documents"
            required
          />
        </label>

        <label>
          Хранилище

          <select
            value={storage}
            onChange={(event) => setStorage(event.target.value)}
            required
          >
            {storages.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name} ({item.path})
              </option>
            ))}
          </select>
        </label>

        <label>
          Путь внутри выбранного хранилища

          <input
            value={path}
            onChange={(event) =>
              setPath(event.target.value)
            }
            placeholder="Documents"
          />
        </label>

        <label>
          Описание

          <input
            value={comment}
            onChange={(event) =>
              setComment(event.target.value)
            }
            placeholder="Общие документы"
          />
        </label>

        <label className="checkbox">
          <input
            type="checkbox"
            checked={guest}
            onChange={(event) =>
              setGuest(event.target.checked)
            }
          />

          Гостевой доступ без логина и пароля
        </label>

        {guest && (
          <label>
            Права гостя

            <select
              value={guestAccess}
              onChange={(event) =>
                setGuestAccess(event.target.value)
              }
            >
              <option value="RO">
                Только чтение
              </option>

              <option value="RW">
                Чтение и запись
              </option>
            </select>
          </label>
        )}

        <div className="path">
          Папка:{' '}
          <b>
            {(storages.find((item) => item.id === storage)?.path || '/srv/samba')}/
            {path || name || '...'}
          </b>
        </div>

        <div className="actions">
          <button
            type="button"
            className="ghost"
            onClick={close}
          >
            Отмена
          </button>

          <button className="primary">
            <FolderOpen />
            Создать
          </button>
        </div>
      </form>
    </Modal>
  );
}

function AccessModal({
  share,
  users,
  groups,
  close,
  reload
}) {
  const [name, shareData] = share;

  const [username, setUsername] = useState('');
  const [mode, setMode] = useState('RW');
  const [recursive, setRecursive] = useState(false);
  const [inherit, setInherit] = useState(true);
  const [groupName, setGroupName] = useState('');
  const [groupMode, setGroupMode] = useState('RW');
  const [groupRecursive, setGroupRecursive] = useState(false);
  const [groupInherit, setGroupInherit] = useState(true);
  const [saving, setSaving] = useState(false);

  async function assignGroup(event) {
    event.preventDefault();
    if (!groupName) return;
    if (groupRecursive && !confirm(
      'Рекурсивно применить права группы ' + groupName +
      ' ко всем существующим файлам и подпапкам ресурса «' + name + '»?'
    )) return;
    setSaving(true);
    try {
      await api('/shares/' + encodeURIComponent(name) + '/groups', {
        method: 'PUT',
        body: JSON.stringify({
          group: groupName,
          access: groupMode,
          recursive: groupRecursive,
          inherit: groupInherit
        })
      });
      await reload();
      close();
    } catch (error) {
      alert(error.message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      title={'Доступ · ' + name}
      onClose={close}
    >
      <div className="shareDetail">
        <code>
          \\SERVER\{name}
        </code>

        <span>
          {Object.keys(
            shareData.access || {}
          ).length}{' '}
          пользователей
        </span>
      </div>

      <section className="aclSection">
        <div className="aclSectionHead">
          <div>
            <h3>Назначенные пользователи</h3>
            <p>Права доступа к этому сетевому ресурсу</p>
          </div>
          <span className="aclCount">
            {Object.keys(shareData.access || {}).length}
          </span>
        </div>

        <div className="accessList">
          {Object.entries(shareData.access || {}).length ? (
            Object.entries(shareData.access || {}).map(([user, access]) => (
              <div className="accessRow" key={user}>
                <div className="user grow">
                  <div className="avatar small">{user[0].toUpperCase()}</div>
                  <b>{user}</b>
                </div>
                <span className={'mode ' + access}>
                  {access === 'RW' ? 'Чтение + запись' : 'Только чтение'}
                </span>
                <button
                  className="danger"
                  title={'Убрать доступ пользователя ' + user}
                  onClick={async () => {
                    await api(
                      '/shares/' + encodeURIComponent(name) +
                      '/access/' + encodeURIComponent(user),
                      { method: 'DELETE' }
                    );
                    await reload();
                    close();
                  }}
                >
                  <Trash2 />
                </button>
              </div>
            ))
          ) : (
            <div className="aclEmpty">Пользователям пока не назначен доступ.</div>
          )}
        </div>
      </section>

      <section className="aclSection">
        <div className="aclSectionHead">
          <div>
            <h3>Назначенные группы</h3>
            <p>Групповой доступ действует для всех участников Linux-группы</p>
          </div>
          <span className="aclCount">{Object.keys(shareData.group_access || {}).length}</span>
        </div>

        <div className="accessList">
          {Object.entries(shareData.group_access || {}).length ? (
            Object.entries(shareData.group_access || {}).map(([group, access]) => (
              <div className="accessRow" key={group}>
                <div className="user grow">
                  <div className="avatar small"><Users /></div>
                  <b>@{group}</b>
                </div>
                <span className={'mode ' + access}>
                  {access === 'RW' ? 'Чтение + запись' : 'Только чтение'}
                </span>
                <button
                  type="button"
                  className="danger"
                  title={'Убрать доступ группы ' + group}
                  disabled={saving}
                  onClick={async () => {
                    if (!confirm('Убрать доступ группы ' + group + ' к ресурсу «' + name + '»?')) return;
                    setSaving(true);
                    try {
                      await api('/shares/' + encodeURIComponent(name) + '/groups/' + encodeURIComponent(group), { method: 'DELETE' });
                      await reload();
                      close();
                    } catch (error) {
                      alert(error.message);
                    } finally {
                      setSaving(false);
                    }
                  }}
                >
                  <Trash2 />
                </button>
              </div>
            ))
          ) : (
            <div className="aclEmpty">Группам пока не назначен доступ.</div>
          )}
        </div>

        <form className="aclForm" onSubmit={assignGroup}>
          <div className="accessForm">
            <select
              value={groupName}
              onChange={(event) => setGroupName(event.target.value)}
              required
            >
              <option value="">Группа</option>
              {groups.filter((group) => group.available).map((group) => (
                <option key={group.name} value={group.name}>{group.name}</option>
              ))}
            </select>
            <select value={groupMode} onChange={(event) => setGroupMode(event.target.value)}>
              <option value="RW">Чтение + запись</option>
              <option value="RO">Только чтение</option>
            </select>
            <button className="primary" disabled={saving || !groupName}>
              <Plus /> {saving ? 'Применение...' : 'Назначить группе'}
            </button>
          </div>
          <label className="aclOption">
            <input type="checkbox" checked={groupRecursive} onChange={(event) => setGroupRecursive(event.target.checked)} />
            <span className="aclOptionText">
              <strong>Применить к существующим файлам и подпапкам</strong>
              <small>Рекурсивно обновить ACL во всём содержимом ресурса.</small>
            </span>
          </label>
          <label className="aclOption">
            <input type="checkbox" checked={groupInherit} onChange={(event) => setGroupInherit(event.target.checked)} />
            <span className="aclOptionText">
              <strong>Наследовать права для новых файлов и папок</strong>
              <small>Настроить ACL по умолчанию для новых объектов.</small>
            </span>
          </label>
        </form>
      </section>

      <form
        className="aclForm"
        onSubmit={async (event) => {
          event.preventDefault();

          if (
            recursive &&
            !confirm(
              'Рекурсивно применить права пользователя ' +
                username +
                ' ко всем существующим файлам и подпапкам ресурса «' +
                name +
                '»? Операция может занять время.'
            )
          ) {
            return;
          }

          setSaving(true);
          try {
            await api(
              '/shares/' + encodeURIComponent(name) + '/access',
              {
                method: 'PUT',
                body: JSON.stringify({ username, access: mode, recursive, inherit })
              }
            );
            await reload();
            close();
          } catch (error) {
            alert(error.message);
          } finally {
            setSaving(false);
          }
        }}
      >
        <section className="aclSection aclSettings">
          <div className="aclSectionHead">
            <div>
              <h3>Параметры применения</h3>
              <p>Выберите, к каким объектам применить выбранные права</p>
            </div>
          </div>

          <label className="aclOption">
            <input
              type="checkbox"
              checked={recursive}
              onChange={(event) => setRecursive(event.target.checked)}
            />
            <span className="aclOptionText">
              <strong>Применить к существующим файлам и подпапкам</strong>
              <small>Рекурсивно обновить ACL во всём содержимом ресурса. Может занять некоторое время.</small>
            </span>
          </label>

          <label className="aclOption">
            <input
              type="checkbox"
              checked={inherit}
              onChange={(event) => setInherit(event.target.checked)}
            />
            <span className="aclOptionText">
              <strong>Наследовать права для новых файлов и папок</strong>
              <small>Настроить ACL по умолчанию для новых объектов. Маски Samba могут дополнительно ограничивать итоговые права.</small>
            </span>
          </label>

          {!recursive && (
            <div className="aclNotice">
              Без рекурсивного применения изменятся права только корневой папки ресурса.
            </div>
          )}
        </section>

        <section className="aclSection aclAssign">
          <div className="aclSectionHead">
            <div>
              <h3>Назначить доступ</h3>
              <p>Можно выбрать нового или уже добавленного пользователя. Для существующего пользователя права RO/RW будут обновлены.</p>
            </div>
          </div>

          <div className="accessForm">
            <select
              value={username}
              onChange={(event) => setUsername(event.target.value)}
              required
            >
              <option value="">Пользователь</option>
              {users.map((user) => (
                <option key={user} value={user}>{user}</option>
              ))}
            </select>

            <select
              value={mode}
              onChange={(event) => setMode(event.target.value)}
            >
              <option value="RW">Чтение + запись</option>
              <option value="RO">Только чтение</option>
            </select>

            <button className="primary" disabled={saving}>
              <Plus />
              {saving ? 'Применение...' : 'Добавить / применить'}
            </button>
          </div>
        </section>
      </form>
    </Modal>
  );
}

function Root() {
  const [authenticated, setAuthenticated] =
    useState(Boolean(getToken()));

  useEffect(() => {
    const syncAuthentication = () => {
      setAuthenticated(Boolean(getToken()));
    };

    window.addEventListener('smbkdv:auth-changed', syncAuthentication);
    window.addEventListener('smbkdv:logout', syncAuthentication);

    return () => {
      window.removeEventListener('smbkdv:auth-changed', syncAuthentication);
      window.removeEventListener('smbkdv:logout', syncAuthentication);
    };
  }, []);

  function logout() {
    localStorage.removeItem('smb_token');
    setAuthenticated(false);
    window.dispatchEvent(new Event('smbkdv:logout'));
  }

  if (!authenticated) return null;

  return <App onLogout={logout} />;
}

const mountNode = window.__SMBKDV_REACT_ROOT__ || document.getElementById('root');
if (!mountNode) throw new Error('SMB Manager React root not found');
createRoot(mountNode).render(<Root />);