import { describe, expect, it } from 'vitest';
import { mergeRows } from './records';

type Row = { name: string; notes: string };
const blank = (): Row => ({ name: '', notes: '' });
const key = (r: Row) => r.name;

describe('mergeRows', () => {
  it('keeps clinician rows, drops blank placeholders, appends new extracted items', () => {
    const existing = [blank(), { name: 'Fever', notes: 'since monday' }];
    const incoming = [{ name: 'Cough', notes: '' }];
    expect(mergeRows(existing, incoming, key, blank)).toEqual([
      { name: 'Fever', notes: 'since monday' },
      { name: 'Cough', notes: '' },
    ]);
  });

  it('does not duplicate items already listed, ignoring case and whitespace', () => {
    const existing = [{ name: ' fever ', notes: 'mine' }];
    const incoming = [{ name: 'Fever', notes: '' }, { name: 'Cough', notes: '' }, { name: 'cough', notes: '' }];
    expect(mergeRows(existing, incoming, key, blank)).toEqual([
      { name: ' fever ', notes: 'mine' },
      { name: 'Cough', notes: '' },
    ]);
  });

  it('keeps one blank row when nothing remains', () => {
    expect(mergeRows([blank()], [], key, blank)).toEqual([blank()]);
  });
});
