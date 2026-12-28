import { render, screen } from '@testing-library/react'
import { expect, test } from 'vitest'
import { dateLabel, phoneLink } from './format'
import { Markdown } from './markdown'

test('shows the Markdown a note is likely to use', () => {
  const { container } = render(<Markdown text={'# Dinner\n**Avery** likes *old* maps, see [the shop](https://maps.example/a).\n\n- tea\n- `rye`\n\n1. first'} />)
  expect(container.querySelector('p strong')).toHaveTextContent('Dinner')
  expect(container.querySelector('em')).toHaveTextContent('old')
  expect([...container.querySelectorAll('ul li')].map((li) => li.textContent)).toEqual(['tea', 'rye'])
  expect(container.querySelectorAll('ol li')).toHaveLength(1)
  expect(screen.getByRole('link', { name: 'the shop' })).toHaveAttribute('href', 'https://maps.example/a')
})

test('leaves plain text, sums and unsafe links as they were typed', () => {
  const text = '5 * 3 * 2 is snake_case <b>x</b> [run](javascript:alert(1))'
  const { container } = render(<Markdown text={text} />)
  expect(container).toHaveTextContent(text)
  expect(container.querySelector('a, em, b')).toBeNull()
})

test('dates in other calendars and phone links', () => {
  expect(dateLabel(';1990;10;12;;;')).toBe('year 1990, month 10, day 12')
  expect(dateLabel('1990-10-12')).toBe('1990-10-12')
  expect(phoneLink('+44 20 7946 0018')).toBe('tel:+442079460018')
  expect(phoneLink('555-0100 x3')).toBeUndefined()
})
