import { describe, expect, it } from 'vitest';
import { hasValidPhone } from './format';

describe('hasValidPhone', () => {
  it('rejects the bare country-code default', () => {
    expect(hasValidPhone('+91-')).toBe(false);
  });

  it('counts digits only, so separators do not matter', () => {
    expect(hasValidPhone('+91-98111-00001')).toBe(true);
    expect(hasValidPhone('98111 0000')).toBe(false);
    expect(hasValidPhone('9811100001')).toBe(true);
  });
});
