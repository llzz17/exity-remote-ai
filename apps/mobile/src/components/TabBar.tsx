import { FolderOpen, Monitor, Sparkles } from 'lucide-react';

export type TabKey = 'desktop' | 'ai' | 'files';

const TABS: { key: TabKey; label: string; icon: typeof Monitor }[] = [
  { key: 'desktop', label: 'Desktop', icon: Monitor },
  { key: 'ai', label: 'AI Assistant', icon: Sparkles },
  { key: 'files', label: 'Files', icon: FolderOpen },
];

interface TabBarProps {
  active: TabKey;
  onChange: (tab: TabKey) => void;
  aiBusy: boolean;
}

/** Bottom tab bar: three tabs with an animated active indicator. */
export function TabBar({ active, onChange, aiBusy }: TabBarProps) {
  return (
    <nav className="tabbar" aria-label="Основная навигация">
      <div className="tabbar-inner" role="tablist">
        {TABS.map((tab) => {
          const Icon = tab.icon;
          const selected = active === tab.key;
          return (
            <button
              key={tab.key}
              type="button"
              role="tab"
              aria-selected={selected}
              className={`tab ${selected ? 'is-active' : ''}`}
              onClick={() => onChange(tab.key)}
            >
              <span className="tab-indicator" aria-hidden="true" />
              <span className="tab-icon">
                <Icon size={22} strokeWidth={selected ? 2.35 : 1.9} aria-hidden="true" />
                {tab.key === 'ai' && aiBusy ? <span className="tab-busy-dot" aria-label="AI выполняет задачу" /> : null}
              </span>
              <span className="tab-label">{tab.label}</span>
            </button>
          );
        })}
      </div>
    </nav>
  );
}
