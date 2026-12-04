import type { AudienceSummary } from '../types';

// Not about the broadcaster or its content (mirrors OWNER_NEUTRAL_INTENTS in audience_agent.py).
export const NEUTRAL_INTENTS = ['reaction', 'spam', 'other'];

// Classified comments, the share aimed at the broadcaster itself (not reactions to the news), and a count per intent.
export function audienceShares(summary: AudienceSummary) {
  const count = (k: string) => summary.intents.find((i) => i.intent === k)?.count ?? 0;
  const classified = summary.totals.classified;
  const directed = classified - NEUTRAL_INTENTS.reduce((n, k) => n + count(k), 0);
  return { classified, directed, count };
}
