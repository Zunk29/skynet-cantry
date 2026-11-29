import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import Ajv2020 from 'ajv/dist/2020.js';
import addFormats from 'ajv-formats';
import { parse } from 'yaml';
import type { components } from '../src/api/generated';

const root = resolve(process.cwd(), '../contracts');
const spec = parse(readFileSync(resolve(root, 'openapi.yaml'), 'utf8'));
const ajv = new Ajv2020({ strict: false, allErrors: true });
addFormats(ajv);
ajv.addSchema({ $id: 'signal', components: spec.components });
export function checked<K extends keyof components['schemas']>(
  schema: K,
  value: unknown,
): components['schemas'][K] {
  const validate =
    ajv.getSchema(`signal#/components/schemas/${schema}`) ??
    ajv.compile({ $ref: `signal#/components/schemas/${schema}` });
  if (!validate(value)) throw new Error(`${schema}: ${JSON.stringify(validate.errors)}`);
  return value as components['schemas'][K];
}
export function fixture<K extends keyof components['schemas']>(schema: K, name: string) {
  return checked(schema, JSON.parse(readFileSync(resolve(root, `examples/${name}.json`), 'utf8')));
}
export const review = fixture('DialogueReview', 'review');
export const dialogue = checked('DialogueListItem', {
  id: review.id,
  workSessionId: review.workSessionId,
  occurredAt: review.occurredAt,
  clientType: review.clientType,
  category: review.category,
  outcome: review.outcome,
  analysisStatus: review.analysisStatus,
  number: review.number,
  topic: review.topic,
});
export const managerMe = fixture('Me', 'me');
export const supervisorMe = checked('Me', {
  accountId: 'supervisor',
  name: 'Учебный руководитель',
  role: 'supervisor',
  managerId: null,
  source: 'demo',
});
export const overview = fixture('Overview', 'overview-20-3-2');
export const focusedOverview = checked('Overview', {
  ...overview,
  focus: {
    title: 'Объяснить состав стоимости',
    action: 'До обсуждения цены объясните состав подключения.',
    affectedDialogues: 2,
    baseDialogues: 10,
    evidence: [
      {
        dialogueId: review.id,
        quote: review.findings[1].evidence[0],
        description: review.findings[1].description,
        verificationState: 'unverified',
      },
    ],
  },
});
export const sessions = fixture('WorkSessionList', 'work-sessions');
const previousWork = fixture('WorkContext', 'work-previous-summary');
export const work = checked('WorkContext', {
  ...previousWork,
  latestDialogue: dialogue,
  lastPublishedDailySummary: {
    ...previousWork.lastPublishedDailySummary,
    managerId: managerMe.managerId,
    missedCriteria: previousWork.lastPublishedDailySummary!.missedCriteria.map(c => ({
      ...c,
      dialogueIds: ['186', '187'],
    })),
  },
});
export const team = checked('Team', {
  id: 'team-1',
  name: 'Север',
  members: [
    {
      manager: { id: '1', name: 'Учебный менеджер 1', isActive: true },
      validFrom: '2026-01-01',
      validTo: null,
    },
  ],
});
export const teamOverview = checked('TeamOverview', {
  ...overview,
  scope: { kind: 'team', id: 'team-1' },
  team,
  members: team.members.map(m => m.manager),
  dispatches: fixture('DispatchList', 'dispatches').items,
  memberOverviews: [{ ...overview, scope: { kind: 'manager', id: '1' } }],
  catalogCoverage: 'complete',
  catalogReasonCode: null,
});
export const profile = checked('ManagerProfile', {
  manager: team.members[0].manager,
  overview: { ...overview, scope: { kind: 'manager', id: '1' } },
  locationCount: 1,
  sessionCount: 1,
  workSessions: sessions.items,
  latestDailySummary: null,
  summaryAvailability: 'unavailable',
  summaryCoverage: 'unavailable',
  summaryReasonCode: 'sources_outside_scope',
});
export const error = fixture('ErrorResponse', 'error');
