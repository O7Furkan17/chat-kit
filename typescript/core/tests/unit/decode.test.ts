import { describe, expect, it } from 'vitest';

import { decodeEvent, decodeRecord } from '../../src/index.js';

const TIME = 1_764_000_000_000;

describe('decodeRecord', () => {
  it('keeps unknown metadata keys, which AG-UI never strips', () => {
    const decoded = decodeRecord({
      seq: 1,
      event: {
        type: 'RUN_STARTED',
        timestamp: TIME,
        threadId: 'c1',
        runId: 't1',
        metadata: {
          'chat-kit': { source: 'text', clientTurnId: 'k1', extra: 1 },
          acme: { trace: 'abc' },
        },
      },
    });

    expect(decoded).toMatchObject({
      kind: 'event',
      event: {
        metadata: {
          'chat-kit': { source: 'text', clientTurnId: 'k1' },
          acme: { trace: 'abc' },
        },
      },
    });
    expect(decoded).not.toHaveProperty([
      'event',
      'metadata',
      'chat-kit',
      'extra',
    ]);
  });

  it('keeps a run duration that is an integer and drops any other', () => {
    const started = (
      maxSeconds: unknown,
      info: Record<string, unknown> = { source: 'server' },
    ): unknown =>
      decodeRecord({
        seq: 1,
        event: {
          type: 'RUN_STARTED',
          timestamp: TIME,
          threadId: 'c1',
          runId: 't1',
          metadata: { 'chat-kit': { ...info, maxSeconds } },
        },
      });
    const sources = [
      { source: 'text', clientTurnId: 'k1' },
      { source: 'intent', clientTurnId: 'k1', intent: 'ping' },
      { source: 'card', clientTurnId: 'k1', cardId: 'card1', action: 'yes' },
      { source: 'server' },
      { source: 'scheduled' },
      { source: 'scheduled', clientTurnId: 'k1' },
    ];

    for (const info of sources) {
      expect(started(7200, info), JSON.stringify(info)).toMatchObject({
        kind: 'event',
        event: { metadata: { 'chat-kit': { maxSeconds: 7200 } } },
      });
    }
    for (const broken of ['600', 1.5, null]) {
      const decoded = started(broken);
      expect(decoded).toMatchObject({ kind: 'event' });
      expect(decoded).not.toHaveProperty([
        'event',
        'metadata',
        'chat-kit',
        'maxSeconds',
      ]);
    }
  });

  it('treats an unknown run source as server and keeps its clientTurnId', () => {
    const decoded = decodeRecord({
      seq: 1,
      event: {
        type: 'RUN_STARTED',
        timestamp: TIME,
        threadId: 'c1',
        runId: 't1',
        metadata: { 'chat-kit': { source: 'scheduled', clientTurnId: 'k1' } },
      },
    });

    expect(decoded).toMatchObject({
      event: {
        metadata: { 'chat-kit': { source: 'server', clientTurnId: 'k1' } },
      },
    });
  });

  it('treats an optional field of the wrong type as absent', () => {
    const decoded = decodeRecord({
      seq: 1,
      event: {
        type: 'RUN_ERROR',
        timestamp: TIME,
        code: 'turn_failed',
        message: 'Failed.',
        metadata: { 'chat-kit': 'yes', acme: 1 },
      },
    });

    expect(decoded).toStrictEqual({
      kind: 'event',
      seq: 1,
      event: {
        type: 'RUN_ERROR',
        timestamp: TIME,
        code: 'turn_failed',
        message: 'Failed.',
        metadata: { acme: 1 },
      },
    });
  });
});

describe('decodeEvent', () => {
  it('decodes an SSE frame whose seq came from the id line', () => {
    expect(
      decodeEvent(4, {
        type: 'TEXT_MESSAGE_END',
        timestamp: TIME,
        messageId: 'a1',
      }),
    ).toStrictEqual({
      kind: 'event',
      seq: 4,
      event: { type: 'TEXT_MESSAGE_END', timestamp: TIME, messageId: 'a1' },
    });
  });

  it.each([Number.NaN, 1.5, 0, -3, 2 ** 53])(
    'refuses seq %s, so the cursor can never move to it',
    (seq) => {
      const decoded = decodeEvent(seq, {
        type: 'TEXT_MESSAGE_END',
        timestamp: TIME,
        messageId: 'a1',
      });

      expect(decoded.kind).toBe('invalid');
      expect(decoded.seq).toBeUndefined();
    },
  );

  it('reports an event that is not an object as invalid and keeps its seq', () => {
    expect(decodeEvent(4, 'TEXT_MESSAGE_END')).toMatchObject({
      kind: 'invalid',
      seq: 4,
    });
  });
});
