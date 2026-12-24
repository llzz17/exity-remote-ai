import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from 'react';
import {
  AlertCircle,
  ArrowLeft,
  Briefcase,
  CheckCircle2,
  ChevronRight,
  ExternalLink,
  File,
  FileArchive,
  FileAudio,
  FileCode2,
  FileImage,
  FilePlus,
  FileQuestion,
  FileText,
  FileVideo,
  Folder,
  FolderCheck,
  FolderOpen,
  FolderPlus,
  HardDrive,
  Home,
  Inbox,
  Loader2,
  Pencil,
  RefreshCw,
  Search,
  Trash2,
  WifiOff,
  X,
} from 'lucide-react';
import {
  buildBreadcrumbs,
  extensionOf,
  formatBytes,
  formatDate,
  samePath,
} from '../lib/format';
import type {
  AgentMessage,
  FileEntry,
  FileRoot,
  FilesListMsg,
  FilesOpMsg,
  FilesPreviewMsg,
  FilesSearchMsg,
} from '../lib/types';
import { newRequestId } from '../lib/utils';
import { useExity } from '../state/ExityProvider';
import { Modal } from '../components/Modal';

interface FilesTabProps {
  active: boolean;
}

const MAX_ENTRIES = 2000;
const DEFAULT_TIMEOUT = 15000;
const DELETE_TIMEOUT = 135000;

/* ------------------------------ helpers ------------------------------ */

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function normalizeEntry(raw: unknown): FileEntry | null {
  if (!isRecord(raw)) return null;
  if (typeof raw.name !== 'string' || typeof raw.path !== 'string') return null;
  const type: FileEntry['type'] = raw.type === 'dir' ? 'dir' : 'file';
  const entry: FileEntry = {
    name: raw.name,
    path: raw.path,
    type,
    size: typeof raw.size === 'number' && Number.isFinite(raw.size) ? raw.size : 0,
    modified: typeof raw.modified === 'number' && Number.isFinite(raw.modified) ? raw.modified : null,
  };
  if (typeof raw.ext === 'string') entry.ext = raw.ext;
  return entry;
}

function normalizeEntries(raw: unknown): { entries: FileEntry[]; truncated: boolean } {
  if (!Array.isArray(raw)) return { entries: [], truncated: false };
  const mapped = raw.map(normalizeEntry).filter((entry): entry is FileEntry => entry !== null);
  if (mapped.length > MAX_ENTRIES) return { entries: mapped.slice(0, MAX_ENTRIES), truncated: true };
  return { entries: mapped, truncated: false };
}

function normalizeRoots(raw: unknown): FileRoot[] {
  if (!Array.isArray(raw)) return [];
  const out: FileRoot[] = [];
  for (const item of raw) {
    if (isRecord(item) && typeof item.name === 'string' && typeof item.path === 'string') {
      out.push({ name: item.name, path: item.path });
    }
  }
  return out;
}

function fileGlyph(entry: FileEntry): { Icon: typeof Folder; tone: string } {
  if (entry.type === 'dir') return { Icon: Folder, tone: 'dir' };
  const ext = (entry.ext ?? extensionOf(entry.name)).toLowerCase();
  if (['png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'svg', 'ico', 'heic', 'avif', 'tiff'].includes(ext)) {
    return { Icon: FileImage, tone: 'image' };
  }
  if (['mp4', 'mov', 'mkv', 'avi', 'webm', 'm4v', 'wmv', 'flv'].includes(ext)) return { Icon: FileVideo, tone: 'video' };
  if (['mp3', 'wav', 'flac', 'aac', 'ogg', 'm4a', 'opus', 'wma'].includes(ext)) return { Icon: FileAudio, tone: 'audio' };
  if (['zip', 'rar', '7z', 'tar', 'gz', 'bz2', 'xz', 'iso'].includes(ext)) return { Icon: FileArchive, tone: 'archive' };
  if (
    ['js', 'ts', 'tsx', 'jsx', 'py', 'json', 'html', 'css', 'scss', 'md', 'yml', 'yaml', 'xml', 'sql', 'sh', 'ps1', 'bat', 'cmd', 'c', 'cpp', 'h', 'cs', 'java', 'go', 'rs', 'php', 'rb', 'toml', 'ini', 'env'].includes(
      ext,
    )
  ) {
    return { Icon: FileCode2, tone: 'code' };
  }
  if (['txt', 'log', 'csv', 'rtf', 'doc', 'docx', 'pdf', 'xls', 'xlsx', 'ppt', 'pptx'].includes(ext)) {
    return { Icon: FileText, tone: 'text' };
  }
  return { Icon: File, tone: 'file' };
}

function entryMeta(entry: FileEntry): string {
  const date = entry.modified ? formatDate(entry.modified) : '';
  if (entry.type === 'dir') return date ? `Папка · ${date}` : 'Папка';
  const size = formatBytes(entry.size);
  return date ? `${size} · ${date}` : size;
}

function rootGlyph(root: FileRoot) {
  const label = root.name.toLowerCase();
  if (/^[a-z]:\\?$/i.test(root.path)) return HardDrive;
  if (label.includes('домашн')) return Home;
  if (label.includes('рабоч') || label.includes('ai')) return Briefcase;
  return FolderOpen;
}

/* ------------------------------ file row ------------------------------ */

interface FileRowProps {
  entry: FileEntry;
  showPath?: boolean;
  disabled: boolean;
  onOpen: (entry: FileEntry) => void;
}

function FileRow({ entry, showPath = false, disabled, onOpen }: FileRowProps) {
  const { Icon, tone } = fileGlyph(entry);
  return (
    <button
      type="button"
      className={`file-row tone-${tone}`}
      onClick={() => onOpen(entry)}
      disabled={disabled}
      title={entry.path}
    >
      <span className="file-icon" aria-hidden="true">
        <Icon size={22} strokeWidth={1.9} />
      </span>
      <span className="file-text">
        <span className="file-name">{entry.name}</span>
        {showPath ? <span className="file-path mono">{entry.path}</span> : null}
        <span className="file-meta">{entryMeta(entry)}</span>
      </span>
      {entry.type === 'dir' ? (
        <ChevronRight size={17} strokeWidth={2.2} className="file-chevron" aria-hidden="true" />
      ) : null}
    </button>
  );
}

/* ------------------------------ name dialog ------------------------------ */

interface NameDialogProps {
  mode: 'mkdir' | 'create' | 'rename';
  initialName?: string;
  onClose: () => void;
  onSubmit: (name: string, content: string) => Promise<string | null>;
}

function NameDialog({ mode, initialName = '', onClose, onSubmit }: NameDialogProps) {
  const [name, setName] = useState(initialName);
  const [content, setContent] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const title = mode === 'mkdir' ? 'Новая папка' : mode === 'create' ? 'Новый файл' : 'Переименовать';
  const action = mode === 'mkdir' ? 'Создать папку' : mode === 'create' ? 'Создать файл' : 'Переименовать';
  const icon =
    mode === 'mkdir' ? (
      <FolderPlus size={20} strokeWidth={2.1} />
    ) : mode === 'create' ? (
      <FilePlus size={20} strokeWidth={2.1} />
    ) : (
      <Pencil size={20} strokeWidth={2.1} />
    );

  const submit = async () => {
    if (pending) return;
    const trimmed = name.trim();
    if (!trimmed) {
      setError('Введите имя.');
      return;
    }
    if (/[\\/]/.test(trimmed)) {
      setError('Имя не должно содержать символы \\ и /.');
      return;
    }
    if (/[<>:"|?*]/.test(trimmed) || trimmed === '.' || trimmed === '..') {
      setError('Имя содержит недопустимые символы: < > : " | ? *');
      return;
    }
    setPending(true);
    setError(null);
    try {
      const result = await onSubmit(trimmed, content);
      if (!mountedRef.current) return;
      if (result !== null) {
        setError(result);
        setPending(false);
      }
    } catch {
      if (!mountedRef.current) return;
      setError('Не удалось выполнить операцию. Попробуйте ещё раз.');
      setPending(false);
    }
  };

  const onFormSubmit = (event: FormEvent) => {
    event.preventDefault();
    void submit();
  };

  return (
    <Modal
      open
      onClose={pending ? undefined : onClose}
      title={title}
      icon={icon}
      dismissable={!pending}
      footer={
        <div className="modal-actions">
          <button type="button" className="btn btn-secondary" onClick={onClose} disabled={pending}>
            Отмена
          </button>
          <button type="button" className="btn btn-primary" onClick={() => void submit()} disabled={pending || name.trim().length === 0}>
            {pending ? <Loader2 size={17} className="spin" aria-hidden="true" /> : null}
            {pending ? 'Выполняем…' : action}
          </button>
        </div>
      }
    >
      <form className="name-form" onSubmit={onFormSubmit}>
        <label className="field-label" htmlFor="file-name-input">
          Имя
        </label>
        <input
          id="file-name-input"
          className="field-input"
          type="text"
          value={name}
          onChange={(event) => {
            setName(event.target.value.slice(0, 255));
            if (error) setError(null);
          }}
          placeholder={mode === 'mkdir' ? 'Например, Проекты' : mode === 'create' ? 'Например, заметки.txt' : 'Новое имя'}
          autoComplete="off"
          autoCorrect="off"
          autoCapitalize="off"
          spellCheck={false}
          disabled={pending}
          data-autofocus
          maxLength={255}
        />
        {mode === 'create' ? (
          <>
            <label className="field-label" htmlFor="file-content-input">
              Содержимое <span className="field-optional">необязательно</span>
            </label>
            <textarea
              id="file-content-input"
              className="field-textarea"
              value={content}
              onChange={(event) => setContent(event.target.value.slice(0, 100000))}
              placeholder="Например, первая заметка…"
              rows={4}
              autoComplete="off"
              autoCorrect="off"
              autoCapitalize="off"
              spellCheck={false}
              disabled={pending}
            />
          </>
        ) : null}
        {error ? (
          <div className="form-error" role="alert">
            <AlertCircle size={15} strokeWidth={2.2} aria-hidden="true" />
            <span>{error}</span>
          </div>
        ) : null}
      </form>
    </Modal>
  );
}

/* ------------------------------ skeleton ------------------------------ */

function ListSkeleton() {
  return (
    <div className="file-skeleton" aria-hidden="true">
      {Array.from({ length: 7 }).map((_, index) => (
        <div className="file-skeleton-row" key={index}>
          <span className="sk sk-icon" />
          <span className="sk-lines">
            <span className="sk sk-line" style={{ width: `${45 + ((index * 17) % 35)}%` }} />
            <span className="sk sk-line sk-small" style={{ width: `${28 + ((index * 11) % 20)}%` }} />
          </span>
        </div>
      ))}
    </div>
  );
}

/* --------------------------------- tab --------------------------------- */

type DialogState =
  | { kind: 'mkdir' }
  | { kind: 'create' }
  | { kind: 'rename'; entry: FileEntry }
  | null;

interface PreviewState {
  status: 'loading' | 'ok' | 'error';
  entry: FileEntry;
  data?: FilesPreviewMsg;
  error?: string;
}

interface SearchState {
  root: string;
  query: string;
  results: FileEntry[];
  truncated: boolean;
  loading: boolean;
  error: string | null;
}

interface PendingRequest {
  resolve: (msg: AgentMessage) => void;
  timer: number;
}

/**
 * Tab 3 — Files: browse drives/folders, preview text & images, create,
 * rename, search, reveal in Explorer, set the AI workspace folder and
 * delete (delete is confirmed on the phone via the global approval modal).
 */
export function FilesTab({ active }: FilesTabProps) {
  const { state, client, enabled, pushToast } = useExity();

  const clientRef = useRef(client);
  clientRef.current = client;

  const connected = state.connection === 'connected' && state.agentOnline;

  const [path, setPath] = useState<string | null>(null);
  const [parent, setParent] = useState<string | null>(null);
  const [entries, setEntries] = useState<FileEntry[]>([]);
  const [roots, setRoots] = useState<FileRoot[]>([]);
  const [truncated, setTruncated] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);

  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [search, setSearch] = useState<SearchState | null>(null);

  const [preview, setPreview] = useState<PreviewState | null>(null);
  const [dialog, setDialog] = useState<DialogState>(null);
  const [deletePending, setDeletePending] = useState<{ requestId: string; path: string } | null>(null);
  const [opBusy, setOpBusy] = useState<'workspace' | 'reveal' | null>(null);

  const pendingRef = useRef<Map<string, PendingRequest>>(new Map());
  const loadSeqRef = useRef(0);
  const searchSeqRef = useRef(0);
  const previewSeqRef = useRef(0);
  const staleRef = useRef(false);
  const deletePendingRef = useRef(false);
  deletePendingRef.current = deletePending !== null;

  /* ---- request/response matching by requestId ---- */
  useEffect(() => {
    if (!client) return;
    const off = client.onMessage((msg) => {
      if (msg.t !== 'files_list' && msg.t !== 'files_preview' && msg.t !== 'files_op' && msg.t !== 'files_search') {
        return;
      }
      const requestId = (msg as { requestId?: string }).requestId;
      if (!requestId) return;
      const pending = pendingRef.current.get(requestId);
      if (!pending) return;
      window.clearTimeout(pending.timer);
      pendingRef.current.delete(requestId);
      pending.resolve(msg);
    });
    return off;
  }, [client]);

  useEffect(() => {
    const pending = pendingRef.current;
    return () => {
      pending.forEach((item) => window.clearTimeout(item.timer));
      pending.clear();
    };
  }, []);

  const request = useCallback(
    <T extends AgentMessage,>(message: Record<string, unknown> & { t: string; requestId: string }, timeoutMs = DEFAULT_TIMEOUT): Promise<T> => {
      return new Promise<T>((resolve, reject) => {
        const current = clientRef.current;
        if (!current || !current.connected) {
          reject(new Error('offline'));
          return;
        }
        const id = message.requestId;
        const timer = window.setTimeout(() => {
          pendingRef.current.delete(id);
          reject(new Error('timeout'));
        }, timeoutMs);
        pendingRef.current.set(id, { resolve: (msg) => resolve(msg as T), timer });
        if (!current.send(message)) {
          window.clearTimeout(timer);
          pendingRef.current.delete(id);
          reject(new Error('offline'));
        }
      });
    },
    [],
  );

  /* ---- directory loading ---- */
  const loadDir = useCallback(
    async (target?: string | null) => {
      const current = clientRef.current;
      if (!current || !current.connected) return;
      const seq = (loadSeqRef.current += 1);
      setLoading(true);
      setError(null);
      try {
        const message: Record<string, unknown> & { t: string; requestId: string } = {
          t: 'files_list',
          requestId: newRequestId('ls'),
        };
        if (target) message.path = target;
        const msg = await request<FilesListMsg>(message);
        if (seq !== loadSeqRef.current) return;
        if (!msg.ok) {
          setError(msg.error || 'Не удалось открыть папку.');
          setLoading(false);
          return;
        }
        const normalized = normalizeEntries(msg.entries);
        setPath(msg.path ?? target ?? '');
        setParent(typeof msg.parent === 'string' ? msg.parent : null);
        setEntries(normalized.entries);
        setRoots(normalizeRoots(msg.roots));
        setTruncated(msg.truncated === true || normalized.truncated);
        setLoaded(true);
        setLoading(false);
        setSearch(null);
        setSearchQuery('');
      } catch (err) {
        if (seq !== loadSeqRef.current) return;
        setError(
          err instanceof Error && err.message === 'timeout'
            ? 'Компьютер не ответил вовремя. Попробуйте ещё раз.'
            : 'Не удалось получить список файлов. Проверьте соединение с компьютером.',
        );
        setLoading(false);
      }
    },
    [request],
  );

  /* ---- load on first entry / after reconnect ---- */
  useEffect(() => {
    if (!connected) staleRef.current = true;
  }, [connected]);

  useEffect(() => {
    if (!active || !connected) return;
    if (!loaded || staleRef.current) {
      staleRef.current = false;
      void loadDir(path ?? undefined);
    }
  }, [active, connected, loaded, path, loadDir]);

  /* ---- navigation ---- */
  const openDir = useCallback(
    (target: string) => {
      if (!connected) return;
      void loadDir(target);
    },
    [connected, loadDir],
  );

  const openEntry = useCallback(
    (entry: FileEntry) => {
      if (entry.type === 'dir') {
        if (search) setSearch(null);
        openDir(entry.path);
        return;
      }
      if (!connected) return;
      const seq = (previewSeqRef.current += 1);
      setPreview({ status: 'loading', entry });
      request<FilesPreviewMsg>({ t: 'files_preview', requestId: newRequestId('pv'), path: entry.path })
        .then((msg) => {
          if (seq !== previewSeqRef.current) return;
          if (!msg.ok) {
            setPreview({ status: 'error', entry, error: msg.error || 'Не удалось открыть файл.' });
          } else {
            setPreview({ status: 'ok', entry, data: msg });
          }
        })
        .catch((err: unknown) => {
          if (seq !== previewSeqRef.current) return;
          setPreview({
            status: 'error',
            entry,
            error:
              err instanceof Error && err.message === 'timeout'
                ? 'Компьютер не ответил вовремя. Попробуйте ещё раз.'
                : 'Не удалось открыть файл. Проверьте соединение с компьютером.',
          });
        });
    },
    [connected, openDir, request, search],
  );

  const closePreview = useCallback(() => {
    previewSeqRef.current += 1;
    setPreview(null);
  }, []);

  /* ---- actions ---- */
  const reveal = useCallback(
    async (target: string) => {
      if (!enabled || opBusy) return;
      setOpBusy('reveal');
      try {
        const msg = await request<FilesOpMsg>({ t: 'files_reveal', requestId: newRequestId('op'), path: target });
        if (msg.ok) pushToast('Открыто в Проводнике', 'success');
        else pushToast(msg.error || 'Не удалось открыть в Проводнике.', 'error');
      } catch (err) {
        pushToast(
          err instanceof Error && err.message === 'timeout'
            ? 'Компьютер не ответил вовремя.'
            : 'Не удалось открыть в Проводнике: нет соединения.',
          'error',
        );
      } finally {
        setOpBusy(null);
      }
    },
    [enabled, opBusy, pushToast, request],
  );

  const setWorkspace = useCallback(async () => {
    if (!enabled || !path || opBusy) return;
    setOpBusy('workspace');
    try {
      const msg = await request<FilesOpMsg>({ t: 'files_set_workspace', requestId: newRequestId('op'), path });
      if (msg.ok) {
        pushToast('Рабочая папка AI изменена', 'success');
        void loadDir(path);
      } else {
        pushToast(msg.error || 'Не удалось изменить рабочую папку AI.', 'error');
      }
    } catch (err) {
      pushToast(
        err instanceof Error && err.message === 'timeout'
          ? 'Компьютер не ответил вовремя.'
          : 'Не удалось изменить рабочую папку AI: нет соединения.',
        'error',
      );
    } finally {
      setOpBusy(null);
    }
  }, [enabled, loadDir, opBusy, path, pushToast, request]);

  const runSearch = useCallback(async () => {
    const query = searchQuery.trim();
    if (!query || !path || !connected) return;
    const seq = (searchSeqRef.current += 1);
    setSearch({ root: path, query, results: [], truncated: false, loading: true, error: null });
    try {
      const msg = await request<FilesSearchMsg>(
        { t: 'files_search', requestId: newRequestId('find'), root: path, query },
        30000,
      );
      if (seq !== searchSeqRef.current) return;
      if (!msg.ok) {
        setSearch((prev) => (prev ? { ...prev, loading: false, error: msg.error || 'Поиск не удался.' } : prev));
        return;
      }
      const normalized = normalizeEntries(msg.results);
      setSearch({
        root: msg.root ?? path,
        query,
        results: normalized.entries,
        truncated: msg.truncated === true || normalized.truncated,
        loading: false,
        error: null,
      });
    } catch (err) {
      if (seq !== searchSeqRef.current) return;
      setSearch((prev) =>
        prev
          ? {
              ...prev,
              loading: false,
              error:
                err instanceof Error && err.message === 'timeout'
                  ? 'Компьютер не ответил вовремя. Попробуйте ещё раз.'
                  : 'Поиск не удался: нет соединения с компьютером.',
            }
          : prev,
      );
    }
  }, [connected, path, request, searchQuery]);

  const resetSearch = useCallback(() => {
    searchSeqRef.current += 1;
    setSearch(null);
  }, []);

  const submitDialog = useCallback(
    async (name: string, content: string): Promise<string | null> => {
      if (!dialog || !path) return 'Текущая папка неизвестна. Обновите список.';
      try {
        let msg: FilesOpMsg;
        if (dialog.kind === 'mkdir') {
          msg = await request<FilesOpMsg>({ t: 'files_mkdir', requestId: newRequestId('op'), path, name });
        } else if (dialog.kind === 'create') {
          const message: Record<string, unknown> & { t: string; requestId: string } = {
            t: 'files_create',
            requestId: newRequestId('op'),
            path,
            name,
          };
          if (content.length > 0) message.content = content;
          msg = await request<FilesOpMsg>(message);
        } else {
          msg = await request<FilesOpMsg>({
            t: 'files_rename',
            requestId: newRequestId('op'),
            path: dialog.entry.path,
            newName: name,
          });
        }
        if (msg.ok) {
          pushToast(
            dialog.kind === 'mkdir' ? 'Папка создана' : dialog.kind === 'create' ? 'Файл создан' : 'Переименовано',
            'success',
          );
          if (dialog.kind === 'rename') {
            previewSeqRef.current += 1;
            setPreview(null);
          }
          setDialog(null);
          void loadDir(path);
          return null;
        }
        if (msg.denied) return 'Действие отклонено.';
        return msg.error || 'Не удалось выполнить операцию.';
      } catch (err) {
        return err instanceof Error && err.message === 'timeout'
          ? 'Компьютер не ответил вовремя. Попробуйте ещё раз.'
          : 'Нет соединения с компьютером. Попробуйте ещё раз.';
      }
    },
    [dialog, loadDir, path, pushToast, request],
  );

  const deleteEntry = useCallback(
    async (entry: FileEntry) => {
      if (!enabled || deletePendingRef.current) return;
      const requestId = newRequestId('del');
      deletePendingRef.current = true;
      setDeletePending({ requestId, path: entry.path });
      try {
        const msg = await request<FilesOpMsg>(
          { t: 'files_delete', requestId, path: entry.path },
          DELETE_TIMEOUT,
        );
        deletePendingRef.current = false;
        setDeletePending(null);
        if (msg.ok) {
          pushToast('Удалено', 'success');
          previewSeqRef.current += 1;
          setPreview(null);
          void loadDir(path ?? undefined);
        } else if (msg.denied) {
          pushToast('Удаление отклонено', 'info');
        } else {
          pushToast(msg.error || 'Не удалось удалить файл.', 'error');
        }
      } catch (err) {
        deletePendingRef.current = false;
        setDeletePending(null);
        pushToast(
          err instanceof Error && err.message === 'timeout'
            ? 'Удаление не подтверждено: время ожидания истекло.'
            : 'Не удалось удалить файл: нет соединения с компьютером.',
          'error',
        );
      }
    },
    [enabled, loadDir, path, pushToast, request],
  );

  /* ---- derived ---- */
  const crumbs = useMemo(() => buildBreadcrumbs(path ?? ''), [path]);
  const workspaceActive = samePath(path, state.ai.workspace);
  const shownEntries = entries; // already capped at MAX_ENTRIES
  const deletingPath = deletePending?.path ?? null;

  const offlineBanner: ReactNode =
    state.remoteKnown && !state.remoteEnabled ? (
      <div className="banner banner-danger" role="status">
        <AlertCircle size={17} strokeWidth={2.2} aria-hidden="true" />
        <div>
          <strong>Удалённый доступ приостановлен на компьютере.</strong>
          <span> Файловые операции недоступны, пока доступ не включат в панели агента.</span>
        </div>
      </div>
    ) : !connected ? (
      <div className="banner banner-warn" role="status">
        {state.connection === 'connecting' ? (
          <Loader2 size={17} className="spin" aria-hidden="true" />
        ) : (
          <WifiOff size={17} strokeWidth={2.2} aria-hidden="true" />
        )}
        <div>
          <strong>
            {state.connection === 'connecting'
              ? 'Подключение к компьютеру…'
              : state.connection === 'connected'
                ? 'Компьютер не в сети.'
                : 'Нет соединения с компьютером.'}
          </strong>
          <span> Список файлов появится, когда агент EXITY на компьютере будет в сети.</span>
        </div>
      </div>
    ) : null;

  const previewOpen = preview !== null;
  const previewDeleting = preview !== null && deletePending !== null && deletePending.path === preview.entry.path;

  return (
    <section className={`tab-panel files-tab ${active ? 'is-active' : ''}`} hidden={!active} aria-hidden={!active}>
      <div className="files-head">
        <div className="files-pathrow">
          <button
            type="button"
            className="icon-btn files-back"
            aria-label="Назад в родительскую папку"
            disabled={!parent || loading || !connected}
            onClick={() => parent && openDir(parent)}
          >
            <ArrowLeft size={20} strokeWidth={2.2} />
          </button>
          <div className="files-crumbs" role="navigation" aria-label="Текущий путь">
            {crumbs.length === 0 ? (
              <span className="files-crumb-current mono">Рабочая папка AI</span>
            ) : (
              crumbs.map((crumb, index) => {
                const isLast = index === crumbs.length - 1;
                return (
                  <span className="files-crumb-wrap" key={`${crumb.path}-${index}`}>
                    {index > 0 ? <ChevronRight size={13} strokeWidth={2.4} className="files-crumb-sep" aria-hidden="true" /> : null}
                    <button
                      type="button"
                      className={`files-crumb ${isLast ? 'is-current' : ''}`}
                      onClick={() => !isLast && connected && openDir(crumb.path)}
                      disabled={isLast || loading || !connected}
                      title={crumb.path}
                    >
                      {crumb.label}
                    </button>
                  </span>
                );
              })
            )}
          </div>
          <button
            type="button"
            className="icon-btn files-refresh"
            aria-label="Обновить список"
            disabled={loading || !connected}
            onClick={() => (search ? void runSearch() : void loadDir(path ?? undefined))}
          >
            <RefreshCw size={18} strokeWidth={2.2} className={loading ? 'spin' : ''} />
          </button>
        </div>

        {roots.length > 0 ? (
          <div className="files-roots" role="group" aria-label="Быстрый переход">
            {roots.map((root) => {
              const Icon = rootGlyph(root);
              const isActive = samePath(root.path, path) && !search;
              const isWorkspaceRoot = root.name.toLowerCase().includes('рабоч');
              const workspaceHere = isWorkspaceRoot && workspaceActive;
              return (
                <button
                  key={`${root.name}-${root.path}`}
                  type="button"
                  className={`root-chip ${isActive ? 'is-active' : ''} ${workspaceHere ? 'is-workspace' : ''}`}
                  disabled={!connected || loading}
                  onClick={() => openDir(root.path)}
                  title={root.path}
                >
                  <Icon size={14} strokeWidth={2.1} aria-hidden="true" />
                  <span>{root.name}</span>
                  {workspaceHere ? <CheckCircle2 size={13} strokeWidth={2.6} aria-hidden="true" /> : null}
                </button>
              );
            })}
          </div>
        ) : null}

        <div className="files-toolbar" role="toolbar" aria-label="Действия с файлами">
          <button
            type="button"
            className="file-action"
            disabled={!enabled || !path || loading}
            onClick={() => setDialog({ kind: 'mkdir' })}
          >
            <FolderPlus size={17} strokeWidth={2.1} aria-hidden="true" />
            <span>Новая папка</span>
          </button>
          <button
            type="button"
            className="file-action"
            disabled={!enabled || !path || loading}
            onClick={() => setDialog({ kind: 'create' })}
          >
            <FilePlus size={17} strokeWidth={2.1} aria-hidden="true" />
            <span>Новый файл</span>
          </button>
          <button
            type="button"
            className={`file-action ${searchOpen ? 'is-active' : ''}`}
            disabled={!connected || !path}
            aria-pressed={searchOpen}
            onClick={() => {
              setSearchOpen((value) => {
                if (value) {
                  resetSearch();
                  setSearchQuery('');
                }
                return !value;
              });
            }}
          >
            <Search size={17} strokeWidth={2.1} aria-hidden="true" />
            <span>Поиск</span>
          </button>
          <button
            type="button"
            className={`file-action ${workspaceActive ? 'is-on' : ''}`}
            disabled={!enabled || !path || workspaceActive || opBusy !== null}
            onClick={() => void setWorkspace()}
            title="Сделать текущую папку рабочей папкой AI"
          >
            {opBusy === 'workspace' ? (
              <Loader2 size={17} className="spin" aria-hidden="true" />
            ) : workspaceActive ? (
              <FolderCheck size={17} strokeWidth={2.1} aria-hidden="true" />
            ) : (
              <Briefcase size={17} strokeWidth={2.1} aria-hidden="true" />
            )}
            <span>{workspaceActive ? 'Рабочая папка AI' : 'Сделать рабочей'}</span>
          </button>
          <button
            type="button"
            className="file-action"
            disabled={!enabled || !path || opBusy !== null}
            onClick={() => path && void reveal(path)}
          >
            {opBusy === 'reveal' ? (
              <Loader2 size={17} className="spin" aria-hidden="true" />
            ) : (
              <ExternalLink size={17} strokeWidth={2.1} aria-hidden="true" />
            )}
            <span>Проводник</span>
          </button>
        </div>

        {searchOpen ? (
          <form
            className="files-searchbar"
            onSubmit={(event) => {
              event.preventDefault();
              void runSearch();
            }}
          >
            <Search size={16} strokeWidth={2.2} className="files-search-icon" aria-hidden="true" />
            <input
              className="files-search-input"
              type="search"
              value={searchQuery}
              onChange={(event) => setSearchQuery(event.target.value.slice(0, 200))}
              placeholder={`Поиск в «${path ?? '…'}»`}
              autoComplete="off"
              autoCorrect="off"
              autoCapitalize="off"
              spellCheck={false}
              enterKeyHint="search"
              aria-label="Поисковый запрос"
              disabled={!connected || !path}
            />
            <button
              type="submit"
              className="files-search-go"
              disabled={!connected || !path || searchQuery.trim().length === 0 || search?.loading === true}
            >
              {search?.loading ? <Loader2 size={16} className="spin" aria-hidden="true" /> : 'Найти'}
            </button>
          </form>
        ) : null}
      </div>

      <div className="files-banners">{offlineBanner}</div>

      <div className="files-scroll-wrap">
        {loading && loaded ? <div className="files-progress" aria-hidden="true" /> : null}
        <div className="files-scroll">
          {search ? (
            <div className="files-search-results">
              <div className="files-search-head">
                <div className="files-search-title">
                  <Search size={15} strokeWidth={2.3} aria-hidden="true" />
                  <span>
                    Результаты поиска: «{search.query}»
                  </span>
                  {!search.loading && !search.error ? (
                    <span className="files-search-count">{search.results.length}</span>
                  ) : null}
                </div>
                <button type="button" className="files-search-reset" onClick={resetSearch}>
                  Сбросить
                </button>
              </div>
              {search.loading ? (
                <div className="files-state">
                  <Loader2 size={24} className="spin" aria-hidden="true" />
                  <div className="files-state-title">Ищем на компьютере…</div>
                  <div className="files-state-hint">Поиск по папке «{search.root}»</div>
                </div>
              ) : search.error ? (
                <div className="files-state" role="alert">
                  <AlertCircle size={28} strokeWidth={1.8} aria-hidden="true" />
                  <div className="files-state-title">Поиск не удался</div>
                  <div className="files-state-hint">{search.error}</div>
                  <button type="button" className="btn btn-secondary btn-small" onClick={() => void runSearch()}>
                    <RefreshCw size={15} strokeWidth={2.2} aria-hidden="true" />
                    Повторить
                  </button>
                </div>
              ) : search.results.length === 0 ? (
                <div className="files-state">
                  <Inbox size={30} strokeWidth={1.7} aria-hidden="true" />
                  <div className="files-state-title">Ничего не найдено</div>
                  <div className="files-state-hint">Попробуйте изменить запрос или выбрать другую папку.</div>
                </div>
              ) : (
                <>
                  <div className="file-list">
                    {search.results.map((entry) => (
                      <FileRow
                        key={entry.path}
                        entry={entry}
                        showPath
                        disabled={!connected}
                        onOpen={openEntry}
                      />
                    ))}
                  </div>
                  {search.truncated ? (
                    <div className="files-note">Показаны первые {search.results.length} результатов — список сокращён.</div>
                  ) : null}
                </>
              )}
            </div>
          ) : loading && !loaded ? (
            <ListSkeleton />
          ) : error && entries.length === 0 ? (
            <div className="files-state" role="alert">
              <div className="files-state-icon is-danger">
                <AlertCircle size={28} strokeWidth={1.8} aria-hidden="true" />
              </div>
              <div className="files-state-title">Не удалось открыть папку</div>
              <div className="files-state-hint">{error}</div>
              <button
                type="button"
                className="btn btn-secondary btn-small"
                disabled={!connected}
                onClick={() => void loadDir(path ?? undefined)}
              >
                <RefreshCw size={15} strokeWidth={2.2} aria-hidden="true" />
                Повторить
              </button>
            </div>
          ) : !loaded ? (
            <div className="files-state">
              {state.remoteKnown && !state.remoteEnabled ? (
                <>
                  <AlertCircle size={30} strokeWidth={1.7} aria-hidden="true" />
                  <div className="files-state-title">Доступ к файлам приостановлен</div>
                  <div className="files-state-hint">Удалённый доступ выключен на компьютере. Включите его в панели агента.</div>
                </>
              ) : (
                <>
                  <WifiOff size={30} strokeWidth={1.7} aria-hidden="true" />
                  <div className="files-state-title">Компьютер не в сети</div>
                  <div className="files-state-hint">Список файлов загрузится автоматически, когда агент EXITY появится в сети.</div>
                </>
              )}
            </div>
          ) : shownEntries.length === 0 && error ? (
            <div className="files-state" role="alert">
              <div className="files-state-icon is-danger">
                <AlertCircle size={28} strokeWidth={1.8} aria-hidden="true" />
              </div>
              <div className="files-state-title">Не удалось обновить папку</div>
              <div className="files-state-hint">{error}</div>
              <button
                type="button"
                className="btn btn-secondary btn-small"
                disabled={!connected}
                onClick={() => void loadDir(path ?? undefined)}
              >
                <RefreshCw size={15} strokeWidth={2.2} aria-hidden="true" />
                Повторить
              </button>
            </div>
          ) : shownEntries.length === 0 ? (
            <div className="files-state">
              <div className="files-state-icon">
                <FolderOpen size={30} strokeWidth={1.7} aria-hidden="true" />
              </div>
              <div className="files-state-title">Папка пуста</div>
              <div className="files-state-hint">Создайте папку или файл — или попросите AI наполнить её.</div>
            </div>
          ) : (
            <>
              <div className="file-list">
                {shownEntries.map((entry) => (
                  <FileRow
                    key={entry.path}
                    entry={entry}
                    disabled={!connected}
                    onOpen={openEntry}
                  />
                ))}
              </div>
              {truncated ? (
                <div className="files-note">Показаны первые {shownEntries.length} элементов — список сокращён.</div>
              ) : null}
            </>
          )}
        </div>
      </div>

      {/* ---------------------------- preview sheet ---------------------------- */}
      <Modal
        open={previewOpen}
        onClose={previewDeleting ? undefined : closePreview}
        variant="sheet"
        dismissable={!previewDeleting}
        title={
          preview ? (
            <span className="file-sheet-title">
              {(() => {
                const { Icon, tone } = fileGlyph(preview.entry);
                return (
                  <span className={`file-sheet-icon tone-${tone}`} aria-hidden="true">
                    <Icon size={20} strokeWidth={2} />
                  </span>
                );
              })()}
              <span className="file-sheet-name">{preview.data?.name || preview.entry.name}</span>
            </span>
          ) : (
            ''
          )
        }
      >
        {preview ? (
          <div className="file-sheet">
            <div className="file-sheet-path mono">{preview.entry.path}</div>
            <div className="file-sheet-meta">
              {preview.data?.kind === 'text'
                ? 'Текстовый файл'
                : preview.data?.kind === 'image'
                  ? 'Изображение'
                  : preview.data?.kind === 'other'
                    ? 'Файл'
                    : preview.entry.type === 'dir'
                      ? 'Папка'
                      : 'Файл'}
              {' · '}
              {formatBytes(preview.data?.size ?? preview.entry.size)}
              {(preview.data?.modified ?? preview.entry.modified)
                ? ` · ${formatDate(preview.data?.modified ?? preview.entry.modified)}`
                : ''}
            </div>

            <div className="file-sheet-body">
              {preview.status === 'loading' ? (
                <div className="file-sheet-loading">
                  <Loader2 size={24} className="spin" aria-hidden="true" />
                  <span>Загружаем предпросмотр…</span>
                </div>
              ) : preview.status === 'error' ? (
                <div className="file-sheet-error" role="alert">
                  <AlertCircle size={22} strokeWidth={2} aria-hidden="true" />
                  <span>{preview.error || 'Не удалось открыть файл.'}</span>
                </div>
              ) : preview.data?.kind === 'text' ? (
                <>
                  <pre className="file-preview-pre" tabIndex={0}>
                    {preview.data.content || ''}
                  </pre>
                  {preview.data.truncated ? (
                    <div className="files-note">Файл показан не полностью (первые 200 КиБ).</div>
                  ) : null}
                </>
              ) : preview.data?.kind === 'image' && preview.data.dataUrl ? (
                <div className="file-preview-img-wrap">
                  <img className="file-preview-img" src={preview.data.dataUrl} alt={preview.data.name || preview.entry.name} />
                </div>
              ) : (
                <div className="file-sheet-other">
                  <FileQuestion size={30} strokeWidth={1.8} aria-hidden="true" />
                  <span>{preview.data?.message || 'Предпросмотр этого типа файлов недоступен.'}</span>
                </div>
              )}
            </div>

            {previewDeleting ? (
              <div className="file-sheet-pending" role="status">
                <Loader2 size={16} className="spin" aria-hidden="true" />
                Ожидание подтверждения на телефоне…
              </div>
            ) : null}

            {preview.status !== 'loading' ? (
              <div className="file-sheet-actions">
                <button
                  type="button"
                  className="btn btn-secondary btn-small"
                  disabled={!enabled || previewDeleting || opBusy !== null}
                  onClick={() => void reveal(preview.entry.path)}
                >
                  {opBusy === 'reveal' ? (
                    <Loader2 size={15} className="spin" aria-hidden="true" />
                  ) : (
                    <FolderOpen size={16} strokeWidth={2.1} aria-hidden="true" />
                  )}
                  В Проводнике
                </button>
                <button
                  type="button"
                  className="btn btn-secondary btn-small"
                  disabled={!enabled || previewDeleting}
                  onClick={() => setDialog({ kind: 'rename', entry: preview.entry })}
                >
                  <Pencil size={15} strokeWidth={2.1} aria-hidden="true" />
                  Переименовать
                </button>
                <button
                  type="button"
                  className="btn btn-danger-ghost btn-small"
                  disabled={!enabled || previewDeleting || deletePending !== null}
                  onClick={() => void deleteEntry(preview.entry)}
                >
                  {previewDeleting || deletingPath === preview.entry.path ? (
                    <Loader2 size={15} className="spin" aria-hidden="true" />
                  ) : (
                    <Trash2 size={15} strokeWidth={2.1} aria-hidden="true" />
                  )}
                  Удалить
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-small"
                  disabled={previewDeleting}
                  onClick={closePreview}
                  aria-label="Закрыть предпросмотр"
                >
                  <X size={16} strokeWidth={2.2} aria-hidden="true" />
                  Закрыть
                </button>
              </div>
            ) : null}
          </div>
        ) : null}
      </Modal>

      {dialog ? (
        <NameDialog
          key={`${dialog.kind}:${dialog.kind === 'rename' ? dialog.entry.path : ''}`}
          mode={dialog.kind}
          initialName={dialog.kind === 'rename' ? dialog.entry.name : ''}
          onClose={() => setDialog(null)}
          onSubmit={submitDialog}
        />
      ) : null}
    </section>
  );
}
