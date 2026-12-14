import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { Palette } from './Palette';

function setWidth(w: number) {
  Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: w });
}

describe('SLD component palette', () => {
  const original = window.innerWidth;
  afterEach(() => setWidth(original));

  it('starts collapsed on laptop widths, keeping room for the diagram, and opens with one click', () => {
    setWidth(1366);
    render(<Palette />);
    expect(screen.queryByLabelText('Add Circuit breaker')).toBeNull();
    fireEvent.click(screen.getByLabelText('Show component palette'));
    expect(screen.getByLabelText('Add Circuit breaker')).toBeTruthy();
    fireEvent.click(screen.getByLabelText('Hide component palette'));
    expect(screen.queryByLabelText('Add Circuit breaker')).toBeNull();
  });

  it('starts open on wide screens', () => {
    setWidth(1920);
    render(<Palette />);
    expect(screen.getByLabelText('Add Circuit breaker')).toBeTruthy();
  });
});
