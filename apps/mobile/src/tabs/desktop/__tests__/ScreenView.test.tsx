// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { FrameHeader } from '../../../lib/types';
import { streamStore } from '../../../state/streamStore';
import { ScreenView } from '../ScreenView';

function header(seq: number): FrameHeader {
  return {
    t: 'frame',
    seq,
    ts: 1700000000000 + seq,
    w: 1404,
    h: 790,
    q: 75,
    fps: 60,
    cursor: { x: 0.5, y: 0.5, visible: true },
    screen: { width: 1920, height: 1080 },
  };
}

const VIEWPORT_RECT = {
  x: 0,
  y: 0,
  left: 0,
  top: 0,
  right: 342,
  bottom: 400,
  width: 342,
  height: 400,
  toJSON: () => ({}),
} as DOMRect;

describe('ScreenView — always-available zoom button', () => {
  let queue: Map<number, FrameRequestCallback>;
  let nextId: number;
  let created: number;

  beforeEach(() => {
    queue = new Map();
    nextId = 1;
    created = 0;
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
      const id = nextId;
      nextId += 1;
      queue.set(id, cb);
      return id;
    });
    vi.stubGlobal('cancelAnimationFrame', (id: number) => {
      queue.delete(id);
    });
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(VIEWPORT_RECT);
    Object.defineProperty(URL, 'createObjectURL', {
      configurable: true,
      writable: true,
      value: vi.fn(() => {
        created += 1;
        return `blob:frame/${created}`;
      }),
    });
    Object.defineProperty(URL, 'revokeObjectURL', {
      configurable: true,
      writable: true,
      value: vi.fn(),
    });
    streamStore.dispose();
  });

  afterEach(() => {
    cleanup();
    streamStore.dispose();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function renderView() {
    render(
      <ScreenView
        mode="view"
        live
        enabled
        sendInput={() => true}
        placeholderKind={null}
        placeholderTitle=""
        placeholderHint=""
      />,
    );
  }

  function pushFrame(seq: number) {
    act(() => {
      streamStore.push(header(seq), new Uint8Array([1, 2, 3]));
      const callbacks = Array.from(queue.values());
      queue.clear();
      for (const cb of callbacks) cb(0);
    });
  }

  it('shows «Увеличить» as soon as a frame is displayed and toggles 1× ↔ 2×', () => {
    renderView();
    expect(screen.queryByRole('button', { name: 'Увеличить изображение до 2×' })).toBeNull();

    pushFrame(1);
    expect(screen.getByAltText('Экран компьютера')).toBeTruthy();
    const zoomIn = screen.getByRole('button', { name: 'Увеличить изображение до 2×' });
    expect(zoomIn.textContent).toContain('Увеличить');

    fireEvent.click(zoomIn);
    const reset = screen.getByRole('button', { name: /Сбросить масштаб \(сейчас 2\.0×\)/ });
    expect(reset.textContent).toContain('Сбросить · 2.0×');
    // The new frame keeps flowing while zoomed — button stays available.
    pushFrame(2);
    expect(screen.getByRole('button', { name: /Сбросить масштаб/ })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: /Сбросить масштаб/ }));
    expect(screen.getByRole('button', { name: 'Увеличить изображение до 2×' })).toBeTruthy();
  });

  it('does not treat a tap on the zoom button as a viewport gesture', () => {
    renderView();
    pushFrame(1);
    const zoomIn = screen.getByRole('button', { name: 'Увеличить изображение до 2×' });
    fireEvent.pointerDown(zoomIn, { pointerId: 7, pointerType: 'touch', clientX: 300, clientY: 20, button: 0 });
    fireEvent.pointerUp(zoomIn, { pointerId: 7, pointerType: 'touch', clientX: 300, clientY: 20 });
    fireEvent.click(zoomIn);
    expect(screen.getByRole('button', { name: /Сбросить масштаб \(сейчас 2\.0×\)/ })).toBeTruthy();
  });
});
