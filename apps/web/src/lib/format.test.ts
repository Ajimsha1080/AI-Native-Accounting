import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  formatAmount,
  formatCompact,
  parseAmountToFils,
  toBigInt,
  toPercent,
} from './format.ts';

describe('format.ts integer-fils utilities', () => {
  it('formats positive, negative, and zero amounts', () => {
    assert.equal(formatAmount(123456n), '1,234.56');
    assert.equal(formatAmount(-123456n), '(1,234.56)');
    assert.equal(formatAmount(0n), '0.00');
    assert.equal(formatAmount('50005'), '500.05');
  });

  it('formats compact amounts', () => {
    assert.equal(formatCompact(1240000000n), '12.4M');
    assert.equal(formatCompact(52500000n), '525K');
  });

  it('parses decimal AED strings to integer fils without floats', () => {
    assert.equal(parseAmountToFils('1,250.5'), 125050n);
    assert.equal(parseAmountToFils('100'), 10000n);
    assert.equal(parseAmountToFils('-42.05'), -4205n);
  });

  it('normalizes and clamps percentages to 0..100', () => {
    assert.equal(toPercent(0.99), 99);
    assert.equal(toPercent(85), 85);
    assert.equal(toPercent(9900), 100);
    assert.equal(toPercent(-5), 0);
  });

  it('converts mixed values safely to BigInt', () => {
    assert.equal(toBigInt(null), 0n);
    assert.equal(toBigInt('4200'), 4200n);
  });
});
