import { describe, expect, it } from 'vitest';
import { isBpAbnormal } from './records';

describe('isBpAbnormal', () => {
  it('flags a low diastolic that the strip used to miss', () => {
    expect(isBpAbnormal(118, 55)).toBe(true);
  });

  it('keeps the normal band normal and flags high and low systolic', () => {
    expect(isBpAbnormal(120, 80)).toBe(false);
    expect(isBpAbnormal(140, 80)).toBe(true);
    expect(isBpAbnormal(85, 70)).toBe(true);
    expect(isBpAbnormal(120, 90)).toBe(true);
  });
});
