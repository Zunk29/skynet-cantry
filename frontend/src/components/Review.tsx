import { useEffect, useRef, type ReactNode } from 'react';
import { useSearchParams } from 'react-router-dom';
import { api, type DTO } from '../api/client';
import { useResource } from '../api/hooks';
import { Card, dialogueNumber, label, LoadState, Notice } from './ui';

export function Modal({
  title,
  close,
  children,
}: {
  title: string;
  close: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const opener = useRef(document.activeElement as HTMLElement | null);
  useEffect(() => {
    const previous = opener.current;
    const dialog = ref.current!;
    dialog.showModal();
    return () => {
      dialog.close();
      if (previous?.isConnected) previous.focus();
    };
  }, []);
  return (
    <dialog
      ref={ref}
      aria-label={title}
      onCancel={e => {
        e.preventDefault();
        close();
      }}
      onKeyDown={e => {
        // Native showModal traps focus in browsers; explicit wrap also covers embedded clients.
        if (e.key !== 'Tab') return;
        const nodes = [
          ...ref.current!.querySelectorAll<HTMLElement>(
            'button, a[href], input, select, summary, [tabindex="0"]',
          ),
        ].filter(n => !n.hasAttribute('disabled'));
        const first = nodes[0],
          last = nodes.at(-1);
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last?.focus();
        }
        if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first?.focus();
        }
      }}
    >
      <div className="dialog-header">
        <h2>{title}</h2>
        <button onClick={close} aria-label={`Закрыть ${title}`}>
          Закрыть ×
        </button>
      </div>
      {children}
    </dialog>
  );
}
export function DialogueLink({ id, children }: { id: string; children?: ReactNode }) {
  const [params, setParams] = useSearchParams();
  const next = new URLSearchParams(params);
  next.set('dialogue', id);
  return (
    <a
      href={`?${next}`}
      onClick={e => {
        if (e.button === 0 && !e.metaKey && !e.ctrlKey) {
          e.preventDefault();
          setParams(next);
        }
      }}
    >
      {children ?? `Диалог ${id}`}
    </a>
  );
}
export function Evidence({ value }: { value: DTO<'Evidence'> }) {
  return (
    <blockquote>
      <small>
        {value.role === 'unknown' ? 'Роль не определена' : label(value.role)} · {value.replyId}
      </small>
      <p>{value.text}</p>
    </blockquote>
  );
}
export function Finding({ value }: { value: DTO<'Finding'> }) {
  return (
    <article className="finding">
      <h3>{value.title}</h3>
      <p>{value.description}</p>
      {value.verificationState === 'unverified' && (
        <small className="badge">Вывод анализа · не подтверждён внешним источником</small>
      )}
      {value.evidenceBasis === 'absence_in_transcript' && (
        <Notice>Действие в расшифровке не найдено</Notice>
      )}
      {value.evidence.map(e => (
        <Evidence key={e.replyId} value={e} />
      ))}
      {value.recommendation && <p className="action">{value.recommendation}</p>}
    </article>
  );
}
export function ReviewBody({ review }: { review: DTO<'DialogueReview'> }) {
  return (
    <>
      <h3>
        {dialogueNumber(review.number, review.id)} · {review.topic ?? 'Тема не определена'}
      </h3>
      <p className="muted">
        {label(review.clientType)} · {label(review.outcome)} · {label(review.analysisStatus)}
      </p>
      <ol className="replies">
        {review.replies.map(reply => (
          <li key={reply.id} className={reply.role}>
            <b>{reply.role === 'unknown' ? 'Роль не определена' : label(reply.role)}</b>
            <p>{reply.text}</p>
          </li>
        ))}
      </ol>
      {!review.replies.length && <Notice>Реплики отсутствуют</Notice>}
      <Card title="Пояснения к разбору">
        {review.findings.map((finding, index) => (
          <Finding key={index} value={finding} />
        ))}
        {!review.findings.length && (
          <Notice>
            {review.analysisStatus === 'completed'
              ? 'Замечаний в разборе нет'
              : 'Пригодный разбор пока не получен'}
          </Notice>
        )}
      </Card>
      {review.clientFeedback && (
        <Card title="Обратная связь клиента">
          <p>
            {review.clientFeedback.answerQuote ?? 'Вопрос задан, ответ клиента не зафиксирован'}
          </p>
          {review.clientFeedback.answerIds.map(id => {
            const reply = review.replies.find(r => r.id === id);
            return reply ? (
              <Evidence key={id} value={{ replyId: id, role: reply.role, text: reply.text }} />
            ) : null;
          })}
        </Card>
      )}
      {!!review.recommendations?.length && (
        <Card title="Рекомендации после диалога">
          {review.recommendations.map((item, i) => (
            <article className="finding" key={i}>
              <p className="action">{item.text}</p>
              {item.evidence.map(e => (
                <Evidence key={e.replyId} value={e} />
              ))}
            </article>
          ))}
        </Card>
      )}
      {review.checklist && (
        <Card title="Методичка в этом диалоге">
          <p className="muted">
            Версия {review.checklist.rubricVersion} ·{' '}
            {review.checklist.sourceCoverage === 'complete'
              ? 'Полная запись'
              : 'Ограниченный охват записи'}
          </p>
          {review.checklist.items.map(item => (
            <div className="finding" key={item.id}>
              <b>{item.label}</b>
              <p>{item.status === 'partial' ? 'Частично выполнено' : label(item.status)}</p>
              {item.evidence.map(e => (
                <Evidence key={e.replyId} value={e} />
              ))}
            </div>
          ))}
        </Card>
      )}
    </>
  );
}
export function ReviewOverlay() {
  const [params, setParams] = useSearchParams();
  const id = params.get('dialogue');
  const review = useResource(id ? `review:${id}` : null, signal =>
    api.get('/dialogues/{id}/review', { path: { id: id! }, signal }),
  );
  if (!id) return null;
  const close = () => {
    const next = new URLSearchParams(params);
    next.delete('dialogue');
    setParams(next);
  };
  return (
    <Modal key={id} title="Разбор диалога" close={close}>
      <LoadState resource={review}>{data => <ReviewBody review={data} />}</LoadState>
    </Modal>
  );
}
