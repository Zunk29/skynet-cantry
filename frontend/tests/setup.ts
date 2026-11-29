import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach, vi } from 'vitest';
import { clearRequests } from '../src/api/client';

// jsdom has no native modal top layer. Real focus trapping/ESC are also tested in Chromium.
HTMLDialogElement.prototype.showModal = function () {
  this.open = true;
  this.querySelector<HTMLElement>('[autofocus], button')?.focus();
};
HTMLDialogElement.prototype.close = function () {
  this.open = false;
};
afterEach(() => {
  cleanup();
  clearRequests();
  vi.restoreAllMocks();
});
