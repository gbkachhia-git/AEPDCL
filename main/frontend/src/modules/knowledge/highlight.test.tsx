import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { highlight, MarkdownView, queryTerms } from './highlight';

describe('queryTerms', () => {
  it('drops stop-words and short tokens, de-duplicates', () => {
    expect(queryTerms('What should I do when a transformer is overloaded? overloaded')).toEqual(['transformer', 'overloaded']);
    expect(queryTerms('is it ok')).toEqual([]);
  });
});

describe('highlight', () => {
  it('marks matches including simple stem variants, case-insensitively', () => {
    const { container } = render(<p>{highlight('Overloaded transformers must be reported. Overloading is bad.', ['overloaded'])}</p>);
    const marks = [...container.querySelectorAll('mark')].map((m) => m.textContent);
    expect(marks).toEqual(['Overload', 'Overload']); // stem "overload" matches both forms
  });
  it('returns the plain text when there is nothing to mark', () => {
    const { container } = render(<p>{highlight('plain text', [])}</p>);
    expect(container.querySelector('mark')).toBeNull();
    expect(container.textContent).toBe('plain text');
  });
  it('escapes regex metacharacters in terms', () => {
    expect(() => render(<p>{highlight('a (b) c', ['(b)', 'a+'])}</p>)).not.toThrow();
  });
});

describe('MarkdownView', () => {
  it('renders headings, bullets, numbered items and quote banners', () => {
    render(<MarkdownView text={'# Title\n\n> SYNTHETIC TRAINING MATERIAL\n\n## Section\nSome **bold** text\n- item one\n1. step two'} terms={['bold']} />);
    expect(screen.getByRole('heading', { name: 'Title' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Section' })).toBeInTheDocument();
    expect(screen.getByText('SYNTHETIC TRAINING MATERIAL')).toBeInTheDocument();
    expect(screen.getByText('item one')).toBeInTheDocument();
    expect(screen.getByText('step two')).toBeInTheDocument();
    expect(document.querySelectorAll('mark').length).toBeGreaterThan(0);
  });
});
