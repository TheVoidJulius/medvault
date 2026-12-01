import { describe, expect, it } from 'vitest';
import { localIsoDate } from './format';

describe('localIsoDate', () => {
  it('uses the local calendar date, not the UTC date', () => {
    // 00:30 local on 2 Jan is still 2 Jan here, whatever the UTC offset.
    expect(localIsoDate(new Date(2026, 0, 2, 0, 30))).toBe('2026-01-02');
  });

  it('zero-pads month and day', () => {
    expect(localIsoDate(new Date(2026, 8, 5, 12))).toBe('2026-09-05');
  });
});
