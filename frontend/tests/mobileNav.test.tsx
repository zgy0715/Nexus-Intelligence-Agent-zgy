import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import Layout from '../src/components/Layout';

vi.mock('../src/components/CommandPalette', () => ({ CommandPalette: () => null }));
vi.mock('../src/components/ModelChip', () => ({ ModelChip: () => null }));
vi.mock('../src/components/ProjectSwitcher', () => ({ ProjectSwitcher: () => <div>项目切换</div> }));
vi.mock('../src/components/ServiceNotice', () => ({ ServiceNotice: () => null }));

afterEach(cleanup);

function renderLayout() {
  return render(
    <MemoryRouter initialEntries={['/agent']}>
      <Routes>
        <Route element={<Layout />}>
          <Route path="/agent" element={<div>agent 页面</div>} />
          <Route path="/topics" element={<div>主题页</div>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

it('provides a keyboard-accessible mobile navigation with touch-sized links', () => {
  renderLayout();
  const trigger = screen.getByRole('button', { name: '打开导航' });
  expect(trigger.getAttribute('aria-expanded')).toBe('false');
  fireEvent.click(trigger);
  expect(trigger.getAttribute('aria-expanded')).toBe('true');
  const mobileNav = screen.getByRole('navigation', { name: '移动导航' });
  const topicLink = within(mobileNav).getByRole('link', { name: /主题订阅/ });
  expect(topicLink.className).toContain('min-h-11');
  expect(mobileNav).toBeTruthy();
  fireEvent.keyDown(window, { key: 'Escape' });
  expect(screen.queryByRole('navigation', { name: '移动导航' })).toBeNull();
});
