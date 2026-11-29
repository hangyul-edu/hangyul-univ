import { localName } from '@hangyul/i18n';
import { AlertCircle, AlertTriangle, CalendarClock, CheckCircle2, CircleDashed, Clock3, FileUp, ListTree, Minus, MoreHorizontal, PenLine, Plus, Upload } from '@hangyul/icons';
import type { DossierRow } from '@hangyul/types';
import { Button, Drawer, Field, Popover, Progress, Select } from '@hangyul/ui';
import { cx, type Tone } from '@hangyul/utils';
import { useId, useState, type ComponentType, type ReactNode } from 'react';

import { rowAction, summaryText, type RowAction } from '../../lib/dossier';
import {
  ADD_TYPES, canHide, canRemove, WRITTEN, type AddType, type DocGroup, type DocGroupId, type DocItem, type GroupCounts, type GroupTone, type ItemStatus, type Layout,
} from '../../lib/docGroups';
import { FindingLine, useDT } from './DossierParts';

/**
 * Owner pass 261119 (req 6) — the Saramin-model document manager: section blocks in the main column, a sticky section
 * navigator on desktop (completion meter, `필수` / `+` / `−` per section), a compact progress line and an "add" sheet
 * on phones. Hangyul white/orange: orange only for progress, the current section and the one primary action.
 */

const STATUS_TONE: Record<ItemStatus, Tone> = { missing: 'warning', fix: 'danger', expired: 'warning', action: 'warning', review: 'info', uploaded: 'info', verified: 'success' };
const SEC_ID = (id: string) => `dg-${id}`;
/** Status is icon + words + semantic colour — never a dot alone. */
const STATUS_ICON: Record<ItemStatus, ComponentType<{ 'aria-hidden'?: boolean }>> = {
  fix: AlertCircle, missing: CircleDashed, expired: AlertTriangle, action: AlertTriangle, review: Clock3, uploaded: Clock3, verified: CheckCircle2,
};
const ATTENTION: ItemStatus[] = ['fix', 'missing', 'expired', 'action'];

export function useGroupName() {
  const { t } = useDT();
  return (id: DocGroupId | 'requests') => t(`dossier:groups.name.${id}`);
}

// ------------------------------------------------------------------ navigator (desktop) + compact header (phone)
/**
 * Final release pass — the navigator is a map of where the missing work is, not a list of names. Every category shows
 * its own state on the right: a red "수정 N" when something must be corrected, an amber count of what is still missing,
 * a green check when the category is complete, otherwise how far it is (2/3). The section in view carries the
 * restrained orange "you are here" state (`aria-current`). The same rows are the phone's category sheet.
 */
function NavState({ c }: { c: GroupCounts }) {
  const { t } = useDT();
  const todo = c.missing + c.action + c.expired;
  if (c.fix) return <span className="dg-navst dg-navst--danger"><AlertCircle aria-hidden />{t('dossier:groups.summary.fix', { count: c.fix })}</span>;
  if (todo) return <span className="dg-navst dg-navst--warning">{t('dossier:groups.summary.missing', { count: todo })}</span>;
  if (c.required && c.done >= c.required && !c.review) return <span className="dg-navst dg-navst--success"><CheckCircle2 aria-hidden /><span className="hg-sr-only">{t('dossier:groups.summary.allDone')}</span></span>;
  if (c.review) return <span className="dg-navst dg-navst--info">{t('dossier:groups.summary.review', { count: c.review })}</span>;
  return c.required ? <span className="dg-navst">{c.done}/{c.required}</span> : null;
}

function NavRows({ layout, requests, current, opened, onGo, onOpenGroup, onHideGroup }: {
  layout: Layout; requests: number; current: string | null; opened: Set<DocGroupId>;
  onGo: (id: string) => void; onOpenGroup: (id: DocGroupId) => void; onHideGroup: (g: DocGroup) => void;
}) {
  const { t } = useDT();
  const name = useGroupName();
  return (
    <ul className="dg-nav__list">
      {requests > 0 && (
        <li data-current={current === 'requests' || undefined} data-tone="danger">
          <button type="button" className="dg-nav__go" aria-current={current === 'requests' ? 'location' : undefined} onClick={() => onGo('requests')}>
            <span className="dg-nav__name">{name('requests')}</span>
            <span className="dg-navst dg-navst--danger"><AlertCircle aria-hidden />{t('dossier:groups.summary.requests', { count: requests })}</span>
          </button>
        </li>
      )}
      {layout.groups.map((g) => (
        <li key={g.id} data-current={current === g.id || undefined} data-tone={g.tone} data-optional={!g.required || undefined}>
          <button type="button" className="dg-nav__go" aria-current={current === g.id ? 'location' : undefined} onClick={() => onGo(g.id)}>
            <span className="dg-nav__name">{name(g.id)}</span>
            <NavState c={g.counts} />
          </button>
          {!g.required && canHide(g) && opened.has(g.id) && <ToggleGlyph open label={t('dossier:groups.hide', { name: name(g.id) })} onClick={() => onHideGroup(g)} />}
        </li>
      ))}
      {layout.addable.map((a) => (
        <li key={a.id} className="dg-nav__addable">
          <button type="button" className="dg-nav__go" onClick={() => onOpenGroup(a.id)}><span className="dg-nav__name">{name(a.id)}</span></button>
          <ToggleGlyph open={false} label={t('dossier:groups.add', { name: name(a.id) })} onClick={() => onOpenGroup(a.id)} />
        </li>
      ))}
    </ul>
  );
}

/** "해야 할 일 3" first, completion second: the missing work matters more than the percentage. */
function Overview({ layout, todo }: { layout: Layout; todo: number }) {
  const { t } = useDT();
  const p = layout.progress;
  return (
    <div className="dg-ov">
      <p className="dg-ov__todo" data-zero={todo === 0 || undefined}>
        {todo > 0 ? <><span>{t('dossier:view.todo')}</span> <strong>{todo}</strong></> : <><CheckCircle2 aria-hidden /> <span>{t('dossier:view.empty.todo')}</span></>}
      </p>
      <Progress value={p.pct} size="sm" label={t('dossier:groups.progress', { pct: p.pct })} />
      <p className="dg-ov__line">{t('dossier:groups.progress', { pct: p.pct })} · {t('dossier:groups.progressLine', { done: p.done, total: p.total })}</p>
    </div>
  );
}

export function DocNavigator({ layout, requests, todo, current, opened, onGo, onOpenGroup, onHideGroup, onAdd }: {
  layout: Layout; requests: number; todo: number; current: string | null; opened: Set<DocGroupId>;
  onGo: (id: string) => void; onOpenGroup: (id: DocGroupId) => void; onHideGroup: (g: DocGroup) => void; onAdd: () => void;
}) {
  const { t } = useDT();
  return (
    <nav className="dg-nav" aria-label={t('dossier:groups.nav.label')}>
      <Overview layout={layout} todo={todo} />
      <NavRows layout={layout} requests={requests} current={current} opened={opened} onGo={onGo} onOpenGroup={onOpenGroup} onHideGroup={onHideGroup} />
      <Button size="sm" variant="ghost" block icon={<Plus />} onClick={onAdd}>{t('dossier:groups.addButton')}</Button>
    </nav>
  );
}

/**
 * The phone/tablet header: what is left to do, completion, and one tap to a category sheet (the same rows as the
 * desktop navigator, with their problem markers) — the problem document is one or two taps away.
 */
export function DocProgressBar({ layout, todo, requests, current, opened, onGo, onOpenGroup, onHideGroup, onAdd }: {
  layout: Layout; todo: number; requests: number; current: string | null; opened: Set<DocGroupId>;
  onGo: (id: string) => void; onOpenGroup: (id: DocGroupId) => void; onHideGroup: (g: DocGroup) => void; onAdd: () => void;
}) {
  const { t } = useDT();
  const [sheet, setSheet] = useState(false);
  const close = (fn: () => void) => () => { setSheet(false); fn(); };
  return (
    <div className="dg-mob">
      <Overview layout={layout} todo={todo} />
      <div className="dg-mob__acts">
        <Button size="sm" variant="secondary" icon={<ListTree />} onClick={() => setSheet(true)} aria-haspopup="dialog">{t('dossier:groups.nav.label')}</Button>
        <Button size="sm" variant="ghost" icon={<Plus />} onClick={onAdd}>{t('dossier:groups.addButton')}</Button>
      </div>
      <Drawer open={sheet} onClose={() => setSheet(false)} title={t('dossier:groups.nav.label')}>
        <nav className="dg-nav dg-nav--sheet" aria-label={t('dossier:groups.nav.label')}>
          <NavRows layout={layout} requests={requests} current={current} opened={opened}
            onGo={(id) => close(() => onGo(id))()} onOpenGroup={(id) => close(() => onOpenGroup(id))()} onHideGroup={onHideGroup} />
        </nav>
      </Drawer>
    </div>
  );
}

function ToggleGlyph({ open, label, onClick }: { open: boolean; label: string; onClick: () => void }) {
  return (
    <button type="button" className="dg-glyph" data-open={open || undefined} aria-label={label} title={label} onClick={onClick}>
      {open ? <Minus aria-hidden /> : <Plus aria-hidden />}
    </button>
  );
}

// ------------------------------------------------------------------ one section
/**
 * A category header must never look like a document: bigger, bolder type on a warm-white band with one orange
 * structural accent, more space above it, and a summary that leads with the exceptions ("수정 필요 1" as a red
 * label) before the quiet totals ("필수 3 · 완료 2"). The rows sit inside it on white, indented.
 */
export function GroupSummary({ c }: { c: GroupCounts }) {
  const { t } = useDT();
  const flags: { tone: Tone; text: string }[] = [];
  if (c.fix) flags.push({ tone: 'danger', text: t('dossier:groups.summary.fix', { count: c.fix }) });
  if (c.expired) flags.push({ tone: 'warning', text: t('dossier:groups.summary.expired', { count: c.expired }) });
  if (c.missing) flags.push({ tone: 'warning', text: t('dossier:groups.summary.missing', { count: c.missing }) });
  if (c.action) flags.push({ tone: 'warning', text: t('dossier:groups.summary.action', { count: c.action }) });
  if (c.review) flags.push({ tone: 'info', text: t('dossier:groups.summary.review', { count: c.review }) });
  const quiet: string[] = [];
  if (c.required) quiet.push(t('dossier:groups.summary.required', { count: c.required }));
  if (c.optional) quiet.push(t('dossier:groups.summary.optional', { count: c.optional }));
  const allDone = c.required > 0 && c.done >= c.required && flags.length === 0;
  if (!allDone && c.done) quiet.push(t('dossier:groups.summary.done', { count: c.done }));
  if (!flags.length && !quiet.length) return <>{t('dossier:groups.emptyGroup')}</>;
  return (
    <>
      {flags.map((f) => <span key={f.text} className={cx('dg-flag', `dg-flag--${f.tone}`)}>{f.tone === 'danger' && <AlertCircle aria-hidden />}{f.text}</span>)}
      {quiet.length > 0 && <span className="dg-sec__totals">{quiet.join(' · ')}</span>}
      {allDone && <span className="dg-sec__done"><CheckCircle2 aria-hidden />{t('dossier:groups.summary.allDone')}</span>}
    </>
  );
}

export function DocSection({ id, title, required, summary, tone, expanded, onToggle, onHide, children, footer }: {
  id: string; title: string; required: boolean | null; summary: ReactNode; tone: GroupTone; expanded: boolean; onToggle: () => void;
  /** `−` that removes an empty optional section from the page (shown only when allowed). */ onHide?: () => void;
  children: ReactNode; footer?: ReactNode;
}) {
  const { t } = useDT();
  const body = useId();
  return (
    <section className="dg-sec" id={SEC_ID(id)} aria-labelledby={`${SEC_ID(id)}-t`} data-expanded={expanded || undefined} data-tone={tone}>
      <div className="dg-sec__head" onClick={(e) => { if (!(e.target as HTMLElement).closest('button,a')) onToggle(); }}>
        <div className="dg-sec__titles">
          <h2 className="dg-sec__title" id={`${SEC_ID(id)}-t`}>{title}</h2>
          {required === false && <span className="dg-chip">{t('dossier:groups.optional')}</span>}
        </div>
        <p className="dg-sec__sum">{summary}</p>
        <div className="dg-sec__ctl">
          {onHide && <Button size="sm" variant="ghost" onClick={onHide} aria-label={t('dossier:groups.hide', { name: title })}>{t('dossier:groups.hideShort')}</Button>}
          <button type="button" className="dg-glyph dg-glyph--lg" data-open={expanded || undefined} aria-expanded={expanded} aria-controls={body}
            aria-label={expanded ? t('dossier:groups.close', { name: title }) : t('dossier:groups.open', { name: title })} onClick={onToggle}>
            {expanded ? <Minus aria-hidden /> : <Plus aria-hidden />}
          </button>
        </div>
      </div>
      <div id={body} className="dg-sec__body" hidden={!expanded}>
        {children}
        {footer}
      </div>
    </section>
  );
}

export function GroupSection({ g, expanded, onToggle, onHide, children, footer, onQuickAdd }: {
  g: DocGroup; expanded: boolean; onToggle: () => void; onHide?: () => void; children: ReactNode; footer?: ReactNode;
  /** An empty optional section offers its record types directly (Saramin's "구분" choices) instead of a blank box. */
  onQuickAdd?: (type: AddType) => void;
}) {
  const { t } = useDT();
  const name = useGroupName();
  return (
    <DocSection id={g.id} title={name(g.id)} required={g.required} summary={<GroupSummary c={g.counts} />} tone={g.tone}
      expanded={expanded} onToggle={onToggle} onHide={onHide} footer={footer}>
      {g.items.length ? <ul className="dg-items">{children}</ul> : (
        <div className="dg-quick">
          {ADD_TYPES.filter((a) => a.group === g.id).map((a) => (
            <Button key={a.type} size="sm" variant="secondary" icon={<Plus />} onClick={() => onQuickAdd?.(a.type)}>{t(`dossier:groups.types.${a.type}`)}</Button>
          ))}
        </div>
      )}
    </DocSection>
  );
}

// ------------------------------------------------------------------ one document
export type ItemAction = RowAction | 'replace' | 'remove';

/** The one primary action of an item (Upload / Fix / Replace / Write) — 'view' means nothing waits for the student. */
export function itemAction(i: DocItem): RowAction {
  if (i.row) return rowAction(i.row as DossierRow);
  return WRITTEN.has(i.category) ? 'write' : 'upload';
}

const LEGAL_KEY: Record<string, string> = { APOSTILLE: 'dossier:item.apostille', CONSULAR_LEGALIZATION: 'dossier:item.consular' };

export function DocItemRow({ item, lead, focused, onAction }: {
  item: DocItem; lead?: boolean; focused?: boolean; onAction: (i: DocItem, a: ItemAction) => void;
}) {
  const { t, fmt } = useDT();
  const row = item.row;
  const doc = row?.document ?? null;
  const action = itemAction(item);
  const name = item.slot ? t(`dossier:groups.types.${item.slot.type}`) : t(`common:docCategory.${item.category}`);
  const uses = row?.applications ?? [];
  const statusKey = item.status === 'missing' && WRITTEN.has(item.category) ? 'toWrite' : item.status;
  const tone: Tone = item.done ? 'success' : item.status === 'missing' && !item.required ? 'neutral' : STATUS_TONE[item.status];

  // Translation / legalization only when they apply to this document.
  const attrs: string[] = [];
  if (doc?.translation === 'NEEDED' || uses.some((u) => u.status === 'NEEDS_TRANSLATION')) attrs.push(t('dossier:item.translation'));
  else if (doc?.translation === 'PROVIDED') attrs.push(t('dossier:item.translationDone'));
  const legal = doc?.legalization;
  if (legal && legal.path !== 'NONE' && legal.path !== 'UNKNOWN') {
    if (legal.status === 'REQUIRED') attrs.push(t(LEGAL_KEY[legal.path] ?? 'dossier:item.apostille'));
    else if (legal.status === 'IN_PROGRESS') attrs.push(t('dossier:item.legalizing'));
    else if (legal.status === 'COMPLETED') attrs.push(t('dossier:item.legalized'));
  } else if (uses.some((u) => u.status === 'NEEDS_LEGALIZATION')) attrs.push(t('dossier:item.apostille'));

  // Secondary detail (tertiary line): version and expiry. The deadline has its own place beside the status.
  const meta: string[] = [];
  if (doc) meta.push(t('dossier:item.version', { n: doc.current_version }));
  if (doc?.expires_on) meta.push(t('dossier:item.expires', { date: fmt(doc.expires_on) }));

  const where = item.source === 'requirement'
    ? t('dossier:item.neededBy', { list: item.universities.map((u) => { const n = localName({ name_en: u.name, name_ko: u.name_ko }); return u.count > 1 ? `${n} (${u.count})` : n; }).join(' · ') })
    : item.source === 'optional' ? t('dossier:item.source.optional', { list: item.universities.map((u) => localName({ name_en: u.name, name_ko: u.name_ko })).join(' · ') })
    : t(`dossier:item.source.${item.source}`);
  const reused = doc && row && row.needed_count > 1 ? t('dossier:item.reused', { count: row.needed_count }) : null;
  const note = doc?.rejection_reason && (item.status === 'fix') ? doc.rejection_reason : null;
  const finding = !item.done && row ? row.findings.find((f) => f.severity !== 'INFO' && f.document_id === doc?.id) : undefined;
  const explain = row && (item.status === 'action' || item.status === 'expired') ? summaryText(t, row.summary, fmt) : null;

  const menu: { a: ItemAction; label: string }[] = [];
  if (doc) menu.push({ a: 'view', label: t('dossier:item.view') });
  if (doc && action !== 'uploadNewer' && action !== 'fix') menu.push({ a: 'replace', label: t('dossier:item.replace') });
  if (canRemove(item)) menu.push({ a: 'remove', label: t('dossier:item.remove') });

  const primaryLabel = action === 'write' ? (row?.essay ? t('action.write') : t('dossier:item.write'))
    : action === 'view' ? t('dossier:item.view') : t(`action.${action}`);
  const showPrimary = action !== 'view' || !!doc || !!row?.essay;
  // "Do I need to act?" — an unfinished required item (or one with a file) that waits for the student.
  const attention = !item.done && ATTENTION.includes(item.status) && (item.required || !!row);
  const Icon = STATUS_ICON[item.status];

  return (
    <li className="dg-item" data-status={item.status} data-done={item.done || undefined} data-attention={attention || undefined}
      data-tone={item.done ? 'success' : tone} data-focus={focused ? 'true' : undefined}>
      <div className="dg-item__main">
        <div className="dg-item__name">
          <h3 className="dg-item__title">{name}</h3>
          <span className={cx('dg-req', item.required && 'dg-req--on')}>{item.required ? t('dossier:groups.required') : t('dossier:groups.optional')}</span>
        </div>
        <div className="dg-item__state">
          <span className={cx('dg-st', `dg-st--${item.done ? 'success' : tone}`)}><Icon aria-hidden />{t(`dossier:item.status.${statusKey}`)}</span>
          {item.deadline && <span className="dg-item__due"><CalendarClock aria-hidden />{t('dossier:item.deadline', { date: fmt(item.deadline) })}</span>}
        </div>
        {note && (
          <div className="dg-item__note" role="note">
            <p className="dg-item__noteLabel">{t('dossier:item.reviewNote')}</p>
            <p data-user-content>{`\u2068${note}\u2069`}</p>
          </div>
        )}
        {!note && finding && <FindingLine f={finding} />}
        {explain && <p className="dg-item__explain">{explain}</p>}
        {attrs.length > 0 && <div className="dg-item__attrs">{attrs.map((a) => <span key={a} className="dg-attr">{a}</span>)}</div>}
        <p className="dg-item__where">{[where, reused, ...meta].filter(Boolean).join(' · ')}</p>
      </div>
      <div className="dg-item__act">
        {showPrimary && (
          <Button size="sm" variant={action === 'view' ? 'ghost' : lead || action === 'fix' ? 'primary' : 'secondary'}
            icon={action === 'write' ? <PenLine /> : action === 'upload' ? <Upload /> : action === 'uploadNewer' || action === 'fix' ? <FileUp /> : undefined}
            onClick={() => onAction(item, action)}>{primaryLabel}</Button>
        )}
        {menu.length > (action === 'view' && doc ? 1 : 0) && (
          <Popover align="end" width={240}
            trigger={(p) => <button type="button" className="dg-more" aria-label={t('dossier:item.more', { name })} {...p}><MoreHorizontal aria-hidden /></button>}>
            {(close) => (
              <div role="menu" className="dg-menu">
                {menu.filter((m) => !(m.a === 'view' && action === 'view')).map((m) => (
                  <button key={m.a} type="button" role="menuitem" className="hg-menu-item" onClick={() => { close(); onAction(item, m.a); }}>{m.label}</button>
                ))}
              </div>
            )}
          </Popover>
        )}
      </div>
    </li>
  );
}

// ------------------------------------------------------------------ add sheet ("구분" selector + sections)
export function AddSheet({ open, onClose, layout, opened, preset, onAddSlot, onOpenGroup, onHideGroup }: {
  open: boolean; onClose: () => void; layout: Layout; opened: Set<DocGroupId>; preset?: DocGroupId | null;
  onAddSlot: (type: AddType) => void; onOpenGroup: (id: DocGroupId) => void; onHideGroup: (g: DocGroup) => void;
}) {
  const { t } = useDT();
  const name = useGroupName();
  const id = useId();
  const [type, setType] = useState<AddType | ''>('');
  const types = ADD_TYPES.filter((a) => !preset || a.group === preset);
  const optionalShown = layout.groups.filter((g) => !g.required);
  return (
    <Drawer open={open} onClose={() => { setType(''); onClose(); }} width={440} title={t('dossier:groups.addTitle')}
      footer={<>
        <Button variant="ghost" onClick={() => { setType(''); onClose(); }}>{t('common:actions.cancel')}</Button>
        <Button variant="primary" icon={<Plus />} disabled={!type} onClick={() => { if (type) { onAddSlot(type); setType(''); } }}>{t('dossier:groups.save')}</Button>
      </>}>
      <div className="hg-stack dg-add">
        <p className="hg-muted hg-small">{t('dossier:groups.addSub')}</p>
        <Field label={<>{t('dossier:groups.type')} <span aria-hidden className="dg-star">*</span></>} htmlFor={id}>
          <Select id={id} value={type} onChange={(e) => setType(e.target.value as AddType)}>
            <option value="">{t('dossier:groups.typeChoose')}</option>
            {types.map((a) => <option key={a.type} value={a.type}>{t(`dossier:groups.types.${a.type}`)}</option>)}
          </Select>
        </Field>
        {(layout.addable.length > 0 || optionalShown.length > 0) && (
          <div>
            <h3 className="dg-add__h">{t('dossier:groups.addSections')}</h3>
            <ul className="dg-add__list">
              {optionalShown.map((g) => (
                <li key={g.id}>
                  <span>{name(g.id)}</span>
                  {canHide(g) && opened.has(g.id) ? <ToggleGlyph open label={t('dossier:groups.hide', { name: name(g.id) })} onClick={() => onHideGroup(g)} /> : <span className="dg-add__on">{t('dossier:groups.optional')}</span>}
                </li>
              ))}
              {layout.addable.map((a) => (
                <li key={a.id}>
                  <span>{name(a.id)}{a.optional > 0 && <span className="dg-add__hint"> · {t('dossier:groups.summary.suggested', { count: a.optional })}</span>}</span>
                  <ToggleGlyph open={false} label={t('dossier:groups.add', { name: name(a.id) })} onClick={() => onOpenGroup(a.id)} />
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </Drawer>
  );
}
