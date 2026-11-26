import { describe, expect, it } from 'vitest';

import {
  type CardAction,
  isCompatibleContract,
  sortCardActions,
  stripBidiControls,
} from '../../src/index.js';

describe('sortCardActions', () => {
  it('puts dismiss first and primary or danger last, keeping server order', () => {
    const actions: CardAction[] = [
      { id: 'send', label: 'Send', role: 'primary' },
      { id: 'edit', label: 'Edit', role: 'secondary' },
      { id: 'delete', label: 'Delete', role: 'danger' },
      { id: 'cancel', label: 'Cancel', role: 'dismiss' },
      { id: 'copy', label: 'Copy', role: 'secondary' },
    ];

    expect(sortCardActions(actions).map(({ id }) => id)).toStrictEqual([
      'cancel',
      'edit',
      'copy',
      'send',
      'delete',
    ]);
  });
});

describe('stripBidiControls', () => {
  it('removes overrides and isolates but keeps other text', () => {
    const spoofed = `Pay ${String.fromCodePoint(0x202e)}gnp.exe${String.fromCodePoint(0x2069)} now`;

    expect(stripBidiControls(spoofed)).toBe('Pay gnp.exe now');
  });
});

describe('isCompatibleContract', () => {
  it.each([
    ['0.1.0', '0.1.7', true],
    ['0.1.0', '0.2.0', false],
    ['1.2.0', '1.9.3', true],
    ['1.0.0', '2.0.0', false],
    ['0.1.0', '0.1', false],
    ['01.1.0', '1.1.0', false],
  ])('%s and %s: %s', (a, b, expected) => {
    expect(isCompatibleContract(a, b)).toBe(expected);
  });
});
