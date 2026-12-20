import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it } from 'vitest';
import { CommandPalette } from '../src/components/CommandPalette';

afterEach(cleanup);

function open() {
  render(
    <MemoryRouter>
      <CommandPalette />
    </MemoryRouter>,
  );
  fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
  return screen.getByPlaceholderText(/跳转到/);
}

it('includes the task center and topic subscription pages', () => {
  open();
  expect(screen.getByText(/任务中心/)).toBeTruthy();
  expect(screen.getByText(/主题订阅/)).toBeTruthy();
});

it('filters commands by keyword', () => {
  const input = open();
  fireEvent.change(input, { target: { value: 'topic' } });
  expect(screen.getByText(/主题订阅/)).toBeTruthy();
  expect(screen.queryByText(/任务监控/)).toBeNull();
});
