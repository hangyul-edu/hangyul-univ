import { errorText } from '@hangyul/i18n';
import { useApi } from '@hangyul/auth';
import { ArrowLeft, MessageCircle, Paperclip, Plus, Send, Video, X } from '@hangyul/icons';
import { planFromParam, type ChatMessage, type ConversationDetail, type MessageAttachment } from '@hangyul/types';
import { Avatar, Button, EmptyState, Field, FileDrop, Input, Modal, QueryState, Skeleton, Textarea, useToast, type FileDropHandle } from '@hangyul/ui';
import { cx, formatDate, formatDateTime, formatRelative } from '@hangyul/utils';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Fragment, useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router';

import { PageIntro } from '../components/bits';
import { TeamAvatar } from '../components/TeamAvatar';
import { useMyTasks } from '../components/TaskList';
import { useT } from '../lib/i18n';
import { displayName, isTeam } from '../lib/team';
import { useConversations } from '../lib/queries';

/** The default support thread is created by the server with an English subject; show it in the reader's language (V9 l10n). */
const SUPPORT_SUBJECT = 'Your study-in-Korea team';
const subjectText = (t: ReturnType<typeof useT>['t'], subject: string) => (subject === SUPPORT_SUBJECT ? t('common:v9.l10n.supportConversation') : subject);

/** Messages with their day boundary and whether each starts a run (same side, same day, within ten minutes). */
function runs(list: ChatMessage[]): { m: ChatMessage; day: boolean; first: boolean }[] {
  return list.map((m, i) => {
    const prev = list[i - 1];
    const day = !prev || new Date(prev.at).toDateString() !== new Date(m.at).toDateString();
    const sameSide = !!prev && prev.mine === m.mine && (prev.author?.id ?? null) === (m.author?.id ?? null);
    const close = !!prev && new Date(m.at).getTime() - new Date(prev.at).getTime() < 10 * 60_000;
    return { m, day, first: day || !sameSide || !close };
  });
}

function dayLabel(at: string, locale: string, t: ReturnType<typeof useT>['t']): string {
  const d = new Date(at);
  const today = new Date();
  const yesterday = new Date(Date.now() - 86_400_000);
  if (d.toDateString() === today.toDateString()) return t('v34.messages.today');
  if (d.toDateString() === yesterday.toDateString()) return t('v34.messages.yesterday');
  return formatDate(at, locale, { year: d.getFullYear() === today.getFullYear() ? undefined : 'numeric', month: 'long', day: 'numeric', weekday: 'short' });
}

function clock(at: string, locale: string): string {
  try { return new Intl.DateTimeFormat(locale, { hour: 'numeric', minute: '2-digit' }).format(new Date(at)); } catch { return formatDateTime(at, locale); }
}

/**
 * Contextual links under a message: the document it carries (opens in the Documents drawer) and the task it created
 * (opens where the task is done). Only links the records actually hold — no guessing from the text.
 */
function MessageLinks({ m }: { m: ChatMessage }) {
  const { t } = useT();
  const tasks = useMyTasks();
  const task = m.created_task_id ? (tasks.data?.items ?? []).find((x) => x.id === m.created_task_id) : undefined;
  if (!m.attachment_document_id && !task) return null;
  return (
    <div className="st-msg__links">
      {m.attachment_document_id && <Link to={`/documents?doc=${m.attachment_document_id}`} className="st-msg__link">{t('v34.messages.openDocument')}</Link>}
      {task && !task.completed_at && <Link to={task.link ?? '/?show=tasks'} className="st-msg__link">{t('v34.messages.openTask')}</Link>}
    </div>
  );
}

function NewConversation({ onClose, initialSubject = '' }: { onClose: () => void; initialSubject?: string }) {
  const { t } = useT();
  const api = useApi();
  const qc = useQueryClient();
  const nav = useNavigate();
  const toast = useToast();
  const [subject, setSubject] = useState(initialSubject);
  const [body, setBody] = useState('');
  const m = useMutation({
    mutationFn: () => api.messages.start({ subject: subject.trim(), body: body.trim() }),
    onSuccess: (r) => { qc.invalidateQueries({ queryKey: ['conversations'] }); onClose(); nav(`/messages/${r.id}`); },
    onError: (e) => toast.error(errorText(e)),
  });
  return (
    <Modal open onClose={onClose} title={t('messages.new.title')} description={t('messages.new.subtitle')}
      footer={<><Button variant="ghost" onClick={onClose}>{t('common:actions.cancel')}</Button><Button variant="primary" icon={<Send />} disabled={!subject.trim() || !body.trim()} loading={m.isPending} onClick={() => m.mutate()}>{t('common:actions.send')}</Button></>}>
      <div className="hg-stack">
        <Field label={t('messages.new.subject')} htmlFor="conv-subject"><Input id="conv-subject" value={subject} onChange={(e) => setSubject(e.target.value)} maxLength={200} /></Field>
        <Field label={t('messages.new.body')} htmlFor="conv-body"><Textarea id="conv-body" rows={5} value={body} onChange={(e) => setBody(e.target.value)} /></Field>
      </div>
    </Modal>
  );
}

function Thread({ id }: { id: string }) {
  const { t, locale } = useT();
  const api = useApi();
  const qc = useQueryClient();
  const toast = useToast();
  const [text, setText] = useState('');
  const [files, setFiles] = useState<MessageAttachment[]>([]);
  const [uploading, setUploading] = useState(false);
  /** Why the last send failed, said under the composer until the next attempt (never a toast over the text box). */
  const [notSent, setNotSent] = useState<string | null>(null);
  const drop = useRef<FileDropHandle>(null);
  const end = useRef<HTMLDivElement>(null);
  // The composer grows with what is typed (to the CSS max-height, then it scrolls), so a long message is never hidden
  // behind a one-line box; it shrinks back after sending.
  const box = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${el.scrollHeight + (el.offsetHeight - el.clientHeight)}px`;
  }, [text]);
  // Owner req. 4: the paperclip and a drop on the composer both arrive here, already checked by `FileDrop`.
  const attach = async (list: File[]) => {
    if (!list.length) return;
    setUploading(true);
    try {
      for (const f of list) {
        const a = await api.messages.uploadAttachment(id, f);
        setFiles((x) => [...x, a]);
      }
    } catch (e) {
      toast.error(errorText(e));
    } finally {
      setUploading(false);
    }
  };
  const openFile = async (a: MessageAttachment) => {
    try { const r = await api.messages.attachmentUrl(a.id, 'inline'); window.open(r.url, '_blank', 'noopener'); } catch (e) { toast.error(errorText(e)); }
  };
  const q = useQuery({ queryKey: ['thread', id], queryFn: () => api.messages.thread(id), refetchInterval: 15_000 });
  const count = q.data?.messages.length ?? 0;
  const loaded = !!q.data;

  useEffect(() => {
    if (!loaded) return;
    api.messages.markRead(id).then(() => qc.invalidateQueries({ queryKey: ['conversations'] })).catch(() => undefined);
  }, [id, count, api, qc, loaded]);
  // V28 (UX_AUDIT AG-1, same pattern): scroll the thread's own list, never the page.
  // On a phone the thread is the page (the list grows and the page scrolls), so the newest message is reached by
  // scrolling the page; on desktop the list is the pane's own scroller. Either way the thread opens at the latest message.
  useEffect(() => {
    const list = end.current?.parentElement;
    if (!list) return;
    if (list.scrollHeight > list.clientHeight + 2) list.scrollTop = list.scrollHeight;
    else if (count > 0) window.scrollTo({ top: document.documentElement.scrollHeight, behavior: 'auto' });
  }, [count]);

  const send = useMutation({
    mutationFn: (body: string) => api.messages.send(id, { body, attachment_ids: files.map((f) => f.id) }),
    onMutate: (body) => {
      const prev = qc.getQueryData<ConversationDetail>(['thread', id]);
      qc.setQueryData<ConversationDetail>(['thread', id], (d) => d ? { ...d, messages: [...d.messages, { id: `tmp-${Date.now()}`, body, internal: false, at: new Date().toISOString(), author: null, mine: true, mentions: [], created_task_id: null, attachment_document_id: null }] } : d);
      const sentFiles = files;
      const draft = text;
      setText('');
      setFiles([]);
      setNotSent(null);
      return { prev, draft, sentFiles };
    },
    // Nothing the student wrote or attached is lost: the text and the attachments go back into the composer.
    onError: (e, _b, ctx) => {
      if (ctx?.prev) qc.setQueryData(['thread', id], ctx.prev);
      setText(ctx?.draft ?? '');
      setFiles(ctx?.sentFiles ?? []);
      setNotSent(errorText(e));
    },
    onSettled: () => { qc.invalidateQueries({ queryKey: ['thread', id] }); qc.invalidateQueries({ queryKey: ['conversations'] }); },
  });
  const submit = () => { const b = text.trim() || (files.length ? t('messagesV3.sentFiles', { count: files.length }) : ''); if (b && !send.isPending && !uploading) send.mutate(b); };
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(); }
  };

  return (
    <QueryState query={q} skeleton={<div className="st-thread"><Skeleton h={60} /><Skeleton h={60} /></div>}>
      {(d) => (
        // Owner req. 4: the whole conversation accepts a dropped file; the paperclip opens the same checked picker.
        <FileDrop ref={drop} variant="overlay" className="st-thread" rules={{ maxFiles: 5 }} already={files.length} disabled={uploading} onFiles={attach}>
          <header className="st-thread__head">
            <Link to="/messages" className="hg-btn hg-btn--ghost hg-btn--icon st-thread__back" aria-label={t('common:actions.back')}><ArrowLeft className="hg-flip-rtl" /></Link>
            <div className="hg-grow" style={{ minWidth: 0 }}>
              <h2 className="hg-title-sm hg-truncate">{subjectText(t, d.subject)}</h2>
              <div className="hg-subtle hg-xs">{t('messages.visibility')}</div>
            </div>
            {d.application_id && <Link to={`/applications/${d.application_id}`} className="hg-link-arrow st-thread__app">{t('v34.messages.openApplication')}</Link>}
          </header>
          <div className="st-thread__body" role="log" aria-live="polite" aria-label={subjectText(t, d.subject)}>
            {/* Product-excellence pass: a conversation, not a stack of cards — a date line where the day changes, and
                consecutive messages from the same side within ten minutes form one run (mark and name once, at its start).
                A message that carries a document or a task links straight to it, so "please fix the transcript" is one
                tap from the transcript. */}
            {runs(d.messages.filter((m) => !m.internal)).map(({ m, day, first }) => (
              <Fragment key={m.id}>
                {day && <div className="st-day" role="separator"><span>{dayLabel(m.at, locale, t)}</span></div>}
                <div className={cx('st-msg', m.mine && 'st-msg--mine', !first && 'st-msg--cont')}>
                  {/* V22 (REPORT §246 A3): a staff author is the Hangyul team — brand mark, team name, one identity for the whole thread. */}
                  {!m.mine && (first ? (isTeam(m.author) ? <TeamAvatar size={30} /> : <Avatar name={m.author?.full_name ?? '?'} size={30} />) : <span className="st-msg__gap" aria-hidden />)}
                  <div className="st-msg__bubble">
                    {!m.mine && first && <div className="st-msg__author">{displayName(t, m.author)}</div>}
                    <div className="st-msg__text" data-user-content>{m.body}</div>
                    {(m.attachments ?? []).length > 0 && (
                      <ul className="ms-files">
                        {(m.attachments ?? []).map((a) => (
                          <li key={a.id}><button type="button" onClick={() => openFile(a)}><Paperclip aria-hidden /> <span className="hg-truncate">{a.filename}</span></button></li>
                        ))}
                      </ul>
                    )}
                    <MessageLinks m={m} />
                    <time className="st-msg__time" dateTime={m.at} title={formatDateTime(m.at, locale)}>{clock(m.at, locale)}</time>
                  </div>
                </div>
              </Fragment>
            ))}
            <div ref={end} />
          </div>
          {files.length > 0 && (
            <ul className="ms-pending" aria-label={t('messagesV3.attached')}>
              {files.map((f) => (
                <li key={f.id}><Paperclip aria-hidden /> <span className="hg-truncate">{f.filename}</span>
                  <button type="button" aria-label={t('messagesV3.remove', { name: f.filename })} onClick={() => setFiles((x) => x.filter((y) => y.id !== f.id))}><X aria-hidden /></button></li>
              ))}
            </ul>
          )}
          <form className="st-composer" onSubmit={(e) => { e.preventDefault(); submit(); }}>
            <Button variant="ghost" iconOnly icon={<Paperclip />} aria-label={t('messagesV3.attach')} loading={uploading} onClick={() => drop.current?.open()} />
            <Textarea ref={box} aria-label={t('messages.composer')} placeholder={t('messages.composer')} rows={1} value={text} onChange={(e) => setText(e.target.value)} onKeyDown={onKey} className="st-composer__input" />
            <Button type="submit" variant="primary" iconOnly icon={<Send className="hg-flip-rtl" />} aria-label={t('common:actions.send')} disabled={(!text.trim() && files.length === 0) || uploading} loading={send.isPending} />
          </form>
          {notSent && <p className="hg-error st-composer__error" role="alert">{t('messages.notSent')} {notSent}</p>}
          <p className="st-composer__hint hg-subtle hg-xs">{t('messages.hint')}</p>
        </FileDrop>
      )}
    </QueryState>
  );
}

function Upcoming() {
  const { t, locale } = useT();
  const api = useApi();
  const q = useQuery({ queryKey: ['appointments'], queryFn: () => api.me.appointments() });
  const next = (q.data ?? []).filter((a) => a.status === 'SCHEDULED' && new Date(a.starts_at).getTime() > Date.now());
  if (!next.length) return null;
  return (
    <div className="st-appt st-appt--list">
      <Video size={16} aria-hidden />
      <div className="hg-grow">
        {next.slice(0, 2).map((a) => (
          <div key={a.id} className="hg-small"><strong>{t('messages.call', { when: formatDateTime(a.starts_at, locale) })}</strong>{a.notes ? <div className="hg-xs hg-muted">{a.notes}</div> : null}</div>
        ))}
      </div>
    </div>
  );
}

export default function Messages() {
  const { t, locale } = useT();
  const { id } = useParams();
  const q = useConversations(20_000);
  const [sp, setSp] = useSearchParams();
  // "Ask the team" links carry what the question is about (`?compose=addon`, `?compose=upgrade:premium`): the message
  // opens already addressed to it. Before this the link landed on the list and the question was lost.
  const compose = sp.get('compose');
  const [creating, setCreating] = useState(!!compose);
  const close = () => { setCreating(false); if (compose) setSp((p) => { p.delete('compose'); return p; }, { replace: true }); };
  const plan = planFromParam(compose?.startsWith('upgrade:') ? compose.slice(8) : null);
  const initialSubject = plan ? `${t('v15.services.title')} · ${t(`common:v29.pricing.${plan.slug}.name`)}` : compose === 'addon' ? t('v29.services.addOn.title') : '';
  const nav = useNavigate();
  // Beside the list there is room for a conversation, so the newest one is open: an empty pane asking to pick from a
  // list of one is a step nobody needs. On a phone the list *is* the screen, and stays it.
  const newest = q.data?.[0]?.id;
  useEffect(() => {
    if (!id && !compose && newest && window.matchMedia('(min-width: 1024px)').matches) nav(`/messages/${newest}`, { replace: true });
  }, [id, compose, newest, nav]);
  return (
    <div className="st-page">
      <div className={cx('st-inbox-intro', id && 'st-hide-mobile')}>
        <PageIntro title={t('messages.title')} subtitle={t('messages.subtitle')} actions={<Button icon={<Plus />} onClick={() => setCreating(true)}>{t('messages.new.button')}</Button>} />
      </div>
      <div className={cx('st-inbox', id && 'st-inbox--thread')}>
        <div className="st-inbox__list">
          <Upcoming />
          <QueryState query={q} skeleton={<div className="hg-stack"><Skeleton h={64} /><Skeleton h={64} /></div>} isEmpty={(d) => d.length === 0}
            empty={<EmptyState compact icon={<MessageCircle />} title={t('messages.empty')} text={t('messages.emptyText')} action={<Button size="sm" variant="soft" onClick={() => setCreating(true)}>{t('messages.new.button')}</Button>} />}>
            {(list) => (
              <ul className="st-conv-list">
                {list.map((c) => (
                  <li key={c.id}>
                    <Link to={`/messages/${c.id}`} className={cx('st-conv', c.id === id && 'st-conv--active')} aria-current={c.id === id ? 'page' : undefined}>
                      {isTeam(c.last_message?.author) || c.last_message?.author?.id === c.student?.id ? <TeamAvatar size={40} /> : <Avatar name={c.last_message?.author?.full_name ?? c.subject} size={40} />}
                      <span className="hg-grow" style={{ minWidth: 0 }}>
                        <span className="hg-row hg-between" style={{ '--hg-gap': '8px' } as React.CSSProperties}>
                          <span className={cx('hg-truncate', c.unread > 0 ? 'hg-strong' : undefined)}>{subjectText(t, c.subject)}</span>
                          <span className="hg-subtle hg-xs" style={{ flex: 'none' }}>{formatRelative(c.last_message_at, locale)}</span>
                        </span>
                        <span className="hg-row hg-between" style={{ '--hg-gap': '8px' } as React.CSSProperties}>
                          <span className="hg-muted hg-small hg-truncate" data-user-content>{c.last_message?.body ?? ''}</span>
                          {c.unread > 0 && <span className="st-unread" aria-label={t('messages.unread', { count: c.unread })}>{c.unread}</span>}
                        </span>
                      </span>
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </QueryState>
        </div>
        <div className="st-inbox__thread">
          {id ? <Thread key={id} id={id} /> : <EmptyState icon={<MessageCircle />} title={t('messages.pick')} text={t('messages.pickText')} />}
        </div>
      </div>
      {creating && <NewConversation key={initialSubject} initialSubject={initialSubject} onClose={close} />}
    </div>
  );
}
