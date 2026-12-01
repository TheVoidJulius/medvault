import { describe, expect, it } from 'vitest';
import { ageFrom } from './format';

describe('ageFrom', () => {
  it('reads YYYY-MM-DD as a calendar date, not UTC midnight', () => {
    // Birthday is 15 Jun; on 15 Jun the person has turned 26.
    expect(ageFrom('2000-06-15', new Date(2026, 5, 15, 9))).toBe(26);
    // The day before the birthday they are still 25.
    expect(ageFrom('2000-06-15', new Date(2026, 5, 14, 23))).toBe(25);
  });

  it('handles month boundaries', () => {
    expect(ageFrom('1990-12-31', new Date(2026, 0, 1))).toBe(35);
    expect(ageFrom('1990-01-01', new Date(2026, 11, 31))).toBe(36);
  });
});
