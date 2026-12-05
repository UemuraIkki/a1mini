import { AudioLines, Boxes, Layers3, Moon, PenTool, Radio, Settings2, Sun } from 'lucide-react';
import { useEffect, useState } from 'react';
import type { MouseEvent } from 'react';
import { usePrinterStatus } from './api/usePrinterStatus';
import { MonitorView } from './views/MonitorView';
import { ComposerView } from './views/ComposerView';
import { RecipesView } from './views/RecipesView';
import { SettingsView } from './views/SettingsView';
import { TraceView } from './views/TraceView';
import { DesignPreviewView } from './views/DesignPreviewView';

export type Theme = 'light' | 'dark';
type PageId = 'monitor' | 'trace' | 'composer' | 'recipes' | 'settings' | 'design-preview';

const destinations = [
  { id: 'monitor', path: '/', name: 'Monitor', icon: AudioLines },
  { id: 'trace', path: '/trace', name: 'Trace', icon: PenTool },
  { id: 'composer', path: '/composer', name: 'Composer', icon: Layers3 },
  { id: 'recipes', path: '/recipes', name: 'Recipes', icon: Boxes },
  { id: 'settings', path: '/settings', name: 'Settings', icon: Settings2 },
] as const;

const allRoutes: { id: PageId; path: string }[] = [
  ...destinations.map(({ id, path }) => ({ id, path })),
  { id: 'design-preview', path: '/design-preview' },
];

function currentPage(): PageId {
  const location = window.location;
  const hashPage = allRoutes.find((route) => route.id === location.hash.slice(1));
  const pathname = location.pathname.replace(/\/$/, '') || '/';
  return hashPage?.id ?? allRoutes.find((route) => route.path === pathname)?.id ?? 'monitor';
}

function initialTheme(): Theme {
  try {
    const saved = localStorage.getItem('a1mini-theme');
    if (saved === 'light' || saved === 'dark') return saved;
  } catch {
    // Private browsing may disable storage.
  }
  return 'light';
}

export default function App() {
  const [page, setPage] = useState<PageId>(currentPage);
  const [theme, setTheme] = useState<Theme>(initialTheme);
  const { status, transport, setStatus } = usePrinterStatus();
  const connected = status?.connected && (transport === 'live' || transport === 'polling');
  const connection = connected ? 'Online' : transport === 'connecting' ? 'Connecting' : 'Offline';
  const source = transport === 'live' ? 'WebSocket' : transport === 'polling' ? 'HTTP poll' : 'Feed';
  const mode = status?.mode;

  useEffect(() => {
    const update = () => setPage(currentPage());
    window.addEventListener('popstate', update);
    window.addEventListener('hashchange', update);
    return () => {
      window.removeEventListener('popstate', update);
      window.removeEventListener('hashchange', update);
    };
  }, []);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', theme === 'light' ? '#F4F4F0' : '#111214');
    try {
      localStorage.setItem('a1mini-theme', theme);
    } catch {
      // The active theme still applies for this session.
    }
  }, [theme]);

  const goTo = (target: string) => {
    const current = window.location.pathname + window.location.search;
    if (current !== target || window.location.hash) {
      window.history.pushState({}, '', target);
      setPage(currentPage());
      window.scrollTo(0, 0);
    }
    document.getElementById('main-content')?.focus({ preventScroll: true });
  };

  const navigate = (event: MouseEvent<HTMLAnchorElement>, path: string) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    goTo(path);
  };

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">Skip to main content</a>
      <aside className="app-rail">
        <a className="brand" href="/" onClick={(event) => navigate(event, '/')} aria-label="A1Bench home">
          <svg className="brand-lockup" viewBox="0 0 164 36" aria-hidden="true">
            <g transform="translate(0 7) scale(1.1)">
              <rect x="0" y="0" width="4" height="16.5" fill="var(--ink)" />
              <rect x="4" y="2.5" width="16" height="3" fill="var(--ink)" />
              <path d="M11 0.5H17.5V9H15.6L14.25 13L12.9 9H11V0.5Z" fill="var(--ink)" />
              <rect x="0" y="16.5" width="20" height="3.5" fill="var(--accent)" />
            </g>
            <text
              x="31"
              y="29"
              fill="var(--ink)"
              fontFamily="var(--type-display)"
              fontWeight="700"
              fontSize="31"
              letterSpacing="-0.02em"
            >
              A
            </text>
            <path d="M52.5 12.2L57.5 7.3H61.8V29H57.5V12.2L54.2 14.9L52.5 12.2Z" fill="var(--ink)" />
            <text
              x="66.2"
              y="29"
              fill="var(--ink)"
              fontFamily="var(--type-display)"
              fontWeight="700"
              fontSize="31"
              letterSpacing="-0.018em"
            >
              Bench
            </text>
          </svg>
        </a>
        <div className="device-strip">
          <div className="device-state" title={source}>
            <span className={`state-dot ${connected ? 'state-online' : ''}`} />
            <span>{connection}</span>
          </div>
          <span className={`mode-pill ${mode === 'lan' ? 'mode-lan' : ''}`}>{mode?.toUpperCase() ?? '—'}</span>
          <button
            className="icon-button theme-switch"
            type="button"
            onClick={() => setTheme(theme === 'light' ? 'dark' : 'light')}
            aria-label={theme === 'light' ? 'Switch to Graphite dark theme' : 'Switch to Precision light theme'}
            title="Toggle theme"
          >
            {theme === 'light' ? <Moon size={16} /> : <Sun size={16} />}
          </button>
        </div>
        <nav className="app-nav" aria-label="Main navigation">
          {destinations.map(({ id, path, icon: Icon, name }) => (
            <a
              key={id}
              href={path}
              aria-current={page === id ? 'page' : undefined}
              onClick={(event) => navigate(event, path)}
            >
              <Icon size={17} strokeWidth={1.75} aria-hidden="true" />
              <span>{name}</span>
            </a>
          ))}
        </nav>
        <div className="rail-footer">
          <Radio size={13} aria-hidden="true" />
          <span>{source}</span>
        </div>
      </aside>
      <main id="main-content" className="app-main" tabIndex={-1}>
        {page === 'monitor' && <MonitorView status={status} canControl={Boolean(connected)} onStatus={setStatus} />}
        {page === 'trace' && <TraceView mode={mode} connected={Boolean(connected)} onNavigate={goTo} />}
        {page === 'composer' && <ComposerView mode={mode} />}
        {page === 'recipes' && <RecipesView />}
        {page === 'settings' && <SettingsView />}
        {page === 'design-preview' && <DesignPreviewView theme={theme} onTheme={setTheme} />}
      </main>
    </div>
  );
}
