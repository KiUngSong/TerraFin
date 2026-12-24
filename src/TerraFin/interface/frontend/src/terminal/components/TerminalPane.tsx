import React, { useEffect, useState } from 'react';

interface TerminalPaneProps {
  title: string;
  subtitle?: string;
  children?: React.ReactNode;
  minHeight?: number;
  fillContent?: boolean;
  href?: string;
  allowOverflow?: boolean;
  className?: string;
  contentClassName?: string;
  /**
   * Right-aligned slot in the pane header. Use this for `<SourceTag>` /
   * `<SignedDelta>` headline values that summarize what's inside the pane —
   * Bloomberg-DNA prefers a single dense header line over a sub-title block.
   */
  meta?: React.ReactNode;
  /**
   * Used by the command palette's "Panels" group to scroll to and highlight
   * this pane via `document.getElementById(paneId)`.
   */
  paneId?: string;
  /**
   * Makes the pane fold to its header. It starts folded unless `defaultOpen`,
   * and the choice is remembered per key. Content mounts on first open and stays
   * mounted after. Ignored when `href` is set.
   */
  collapseKey?: string;
  defaultOpen?: boolean;
  /** Replaces the subtitle while the pane is folded. */
  foldedSubtitle?: string;
  /** Reports the fold state on mount and on every change. Pass a stable function. */
  onOpenChange?: (open: boolean) => void;
}

const storageKey = (key: string) => `tf-pane-open:${key}`;

const readOpen = (key: string, defaultOpen: boolean): boolean => {
  try {
    const saved = localStorage.getItem(storageKey(key));
    return saved === null ? defaultOpen : saved === '1';
  } catch {
    return defaultOpen;
  }
};

const saveOpen = (key: string, open: boolean) => {
  try {
    localStorage.setItem(storageKey(key), open ? '1' : '0');
  } catch {
    // The pane only returns to its default on the next visit.
  }
};

/**
 * TerminalPane — replaces the rounded white `InsightCard` chrome with a
 * sharp-cornered, mono-typed, dark-surface pane keyed off `--tf-*` tokens.
 * Prop surface mirrors `InsightCard` so widget migration in Phase 4 is a
 * mechanical import swap.
 */
const TerminalPane: React.FC<TerminalPaneProps> = ({
  title,
  subtitle,
  children,
  minHeight = 156,
  fillContent = false,
  href,
  allowOverflow = false,
  className = '',
  contentClassName = '',
  meta,
  paneId,
  collapseKey,
  defaultOpen = false,
  foldedSubtitle,
  onOpenChange,
}) => {
  const collapsible = Boolean(collapseKey) && !href;
  const [open, setOpen] = useState(() => !collapseKey || readOpen(collapseKey, defaultOpen));
  const [mounted, setMounted] = useState(open);
  const collapsed = collapsible && !open;
  const shownSubtitle = collapsed && foldedSubtitle ? foldedSubtitle : subtitle;

  useEffect(() => {
    onOpenChange?.(open);
  }, [onOpenChange, open]);

  const toggle = () => {
    if (!collapseKey) return;
    saveOpen(collapseKey, !open);
    setOpen(!open);
    setMounted(true);
  };

  const paneClassName = [
    'tf-pane',
    href ? 'tf-pane--interactive' : '',
    allowOverflow ? 'tf-pane--overflow' : '',
    fillContent ? 'tf-pane--fill' : '',
    collapsed ? 'tf-pane--collapsed' : '',
    className,
  ]
    .filter(Boolean)
    .join(' ');

  const contentClassNames = [
    'tf-pane__content',
    fillContent ? 'tf-pane__content--fill' : '',
    allowOverflow ? 'tf-pane__content--overflow' : '',
    contentClassName,
  ]
    .filter(Boolean)
    .join(' ');

  const paneStyle = {
    ['--tf-pane-min-height' as const]: `${minHeight}px`,
  } as React.CSSProperties;

  const headerNode = (
    <div
      className={collapsible ? 'tf-pane__header tf-pane__header--toggle' : 'tf-pane__header'}
      onClick={collapsible ? toggle : undefined}
    >
      <div className="tf-pane__title-group">
        <h3 className="tf-pane__title">
          {collapsible ? (
            <button type="button" className="tf-pane__toggle" aria-expanded={open}>
              {title}
            </button>
          ) : (
            title
          )}
        </h3>
        {shownSubtitle ? <p className="tf-pane__subtitle">{shownSubtitle}</p> : null}
      </div>
      {meta ? <div className="tf-pane__meta">{meta}</div> : null}
      {collapsible ? (
        <span className="tf-pane__chevron" aria-hidden="true">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
            <path d="M6 9l6 6 6-6" />
          </svg>
        </span>
      ) : null}
    </div>
  );

  const body = (
    <>
      {headerNode}
      {collapsible && !mounted ? null : <div className={contentClassNames}>{children}</div>}
    </>
  );

  if (href) {
    return (
      <a
        id={paneId}
        href={href}
        aria-label={`${title} — open`}
        className={paneClassName}
        style={paneStyle}
      >
        {body}
      </a>
    );
  }

  return (
    <section id={paneId} className={paneClassName} style={paneStyle}>
      {body}
    </section>
  );
};

export default TerminalPane;
