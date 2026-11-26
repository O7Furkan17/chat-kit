import type { CardAction } from './contract.gen.js';
import type { DecodedCardContent } from './decode.js';

/**
 * How the timeline shows a card (CONTRACT.md §6.5): its renderer, a one-line
 * summary, or nothing.
 */
export type CardView = 'card' | 'summary' | 'hidden';

/**
 * Derives a card's view from its latest content.
 *
 * @param content - The card's latest content.
 * @returns The view to draw.
 */
export function cardView(content: DecodedCardContent): CardView {
  if (!('actions' in content)) return 'hidden';
  switch (content.state) {
    case 'open':
      return 'card';
    case 'expired':
      return 'hidden';
    case 'answered': {
      if (content.summary === undefined) return 'hidden';
      const chosen = content.actions.find(({ id }) => id === content.action);
      // The summary of a dismissal stays with the model but is not drawn.
      return chosen?.role === 'dismiss' ? 'hidden' : 'summary';
    }
  }
}

/**
 * Tells whether a card is in a final state, after which no snapshot applies.
 *
 * @param content - The card's latest content.
 * @returns True for `answered` and `expired`.
 */
export function isFinalCard(content: DecodedCardContent): boolean {
  return content.state === 'answered' || content.state === 'expired';
}

const ROLE_ORDER = { dismiss: 0, secondary: 1, primary: 2, danger: 2 } as const;

/**
 * Orders card actions as CONTRACT.md §6.3 suggests: dismiss, then secondary,
 * then primary and danger, keeping the server's order within each group.
 *
 * @param actions - The card's actions.
 * @returns A new array in display order.
 */
export function sortCardActions(actions: readonly CardAction[]): CardAction[] {
  return actions.toSorted((a, b) => ROLE_ORDER[a.role] - ROLE_ORDER[b.role]);
}
