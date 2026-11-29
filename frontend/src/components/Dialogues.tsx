import { api, type DTO } from '../api/client';
import { usePages } from '../api/hooks';
import { Card, dialogueNumber, ErrorNotice, label, Notice } from './ui';
import { DialogueLink } from './Review';

export function Dialogues({ sessionId, own = false }: { sessionId: string; own?: boolean }) {
  const page = usePages<DTO<'DialogueListItem'>>(`${own}:${sessionId}`, (cursor, signal) =>
    api.get(own ? '/me/work-sessions/{id}/dialogues' : '/work-sessions/{id}/dialogues', {
      path: { id: sessionId },
      query: { cursor, limit: 20 },
      signal,
    }),
  );
  return (
    <Card title="Диалоги для разбора">
      {page.loading && <Notice>Загрузка диалогов…</Notice>}
      {page.error && <ErrorNotice error={page.error} retry={page.retry} />}
      {!page.loading && !page.error && !page.items.length && (
        <Notice>В этой сессии ещё нет диалогов</Notice>
      )}
      <ul className="list">
        {page.items.map((d, i) => (
          <li key={`${d.id}:${i}`}>
            <DialogueLink id={d.id}>
              {dialogueNumber(d.number, d.id)} · {d.topic ?? 'Тема не определена'}
            </DialogueLink>
            <small>
              {label(d.clientType)} · {label(d.analysisStatus)}
            </small>
          </li>
        ))}
      </ul>
      {page.more && <button onClick={page.more}>Ещё диалоги</button>}
    </Card>
  );
}
