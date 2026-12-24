// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { TOUCHPAD_SENSITIVITY_KEY } from '../../../lib/preferences';
import { Touchpad } from '../Touchpad';

type TouchpadInput = Record<string, unknown> & { kind: string; dx?: number; dy?: number };

function mockSend() {
  return vi.fn((_payload: TouchpadInput) => true);
}

// jsdom does not implement PointerEvent; a MouseEvent subclass gives the
// pointerDown/Move/Up helpers a real clientX/clientY + pointerId/pointerType.
if (typeof window !== 'undefined' && typeof window.PointerEvent === 'undefined') {
  class PointerEventPolyfill extends window.MouseEvent {
    readonly pointerId: number;
    readonly pointerType: string;
    constructor(type: string, init: PointerEventInit = {}) {
      super(type, init);
      this.pointerId = init.pointerId ?? 0;
      this.pointerType = init.pointerType ?? '';
    }
  }
  const w = window as unknown as { PointerEvent: typeof PointerEvent };
  w.PointerEvent = PointerEventPolyfill as unknown as typeof PointerEvent;
}

/** Deterministic requestAnimationFrame queue for the touchpad's coalesced move flush. */
function installAnimationFrames() {
  let nextId = 1;
  const queue = new Map<number, FrameRequestCallback>();
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
    const id = nextId;
    nextId += 1;
    queue.set(id, cb);
    return id;
  });
  vi.stubGlobal('cancelAnimationFrame', (id: number) => {
    queue.delete(id);
  });
  return {
    flush() {
      const callbacks = Array.from(queue.values());
      queue.clear();
      act(() => {
        for (const cb of callbacks) cb(0);
      });
    },
    pending: () => queue.size,
  };
}

function touch(pointerId: number, clientX: number, clientY: number) {
  return { pointerId, pointerType: 'touch', clientX, clientY, button: 0 };
}

describe('Touchpad sensitivity settings', () => {
  let frames: ReturnType<typeof installAnimationFrames>;

  beforeEach(() => {
    localStorage.clear();
    frames = installAnimationFrames();
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    localStorage.clear();
  });

  it('opens the panel, saves the slider value and resets to 1.6×', () => {
    render(<Touchpad enabled aspect={16 / 9} sendInput={mockSend()} />);
    const settingsButton = screen.getByRole('button', { name: /Настройка чувствительности/ });
    expect(settingsButton.getAttribute('aria-expanded')).toBe('false');

    fireEvent.click(settingsButton);
    expect(settingsButton.getAttribute('aria-expanded')).toBe('true');
    const dialog = screen.getByRole('dialog', { name: 'Чувствительность тачпада' });
    expect(within(dialog).getByText('1.6×')).toBeTruthy();

    const slider = within(dialog).getByRole('slider') as HTMLInputElement;
    expect(slider.min).toBe('0.4');
    expect(slider.max).toBe('3');
    expect(slider.value).toBe('1.6');

    fireEvent.change(slider, { target: { value: '2.4' } });
    expect(localStorage.getItem(TOUCHPAD_SENSITIVITY_KEY)).toBe('2.4');
    expect(within(dialog).getByText('2.4×')).toBeTruthy();
    expect(screen.getByRole('button', { name: /сейчас 2\.4×/ })).toBeTruthy();

    fireEvent.click(within(dialog).getByRole('button', { name: /Сбросить чувствительность/ }));
    expect(localStorage.getItem(TOUCHPAD_SENSITIVITY_KEY)).toBe('1.6');
    expect(within(dialog).getByText('1.6×')).toBeTruthy();

    fireEvent.click(within(dialog).getByRole('button', { name: 'Закрыть настройки чувствительности' }));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('restores the saved sensitivity on mount', () => {
    localStorage.setItem(TOUCHPAD_SENSITIVITY_KEY, '2.8');
    render(<Touchpad enabled aspect={16 / 9} sendInput={mockSend()} />);
    expect(screen.getByRole('button', { name: /сейчас 2\.8×/ })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Настройка чувствительности/ }));
    const slider = screen.getByRole('slider') as HTMLInputElement;
    expect(slider.value).toBe('2.8');
  });

  it('scales pointer movement by the configured sensitivity', () => {
    localStorage.setItem(TOUCHPAD_SENSITIVITY_KEY, '1.6');
    const sendInput = mockSend();
    const { unmount } = render(<Touchpad enabled aspect={1} sendInput={sendInput} />);
    const pad = screen.getByRole('application');

    fireEvent.pointerDown(pad, touch(1, 100, 100));
    fireEvent.pointerMove(pad, touch(1, 140, 100)); // 40 px → 40 * 1.6 / 320 = 0.2
    frames.flush();
    let move = sendInput.mock.calls.find(([payload]) => payload.kind === 'move_rel');
    expect(move).toBeTruthy();
    expect(move?.[0].dx).toBeCloseTo(0.2, 6);
    expect(move?.[0].dy).toBeCloseTo(0, 6);
    fireEvent.pointerUp(pad, touch(1, 140, 100));
    sendInput.mockClear();
    unmount();

    // Same gesture with a higher sensitivity → proportionally larger movement.
    localStorage.setItem(TOUCHPAD_SENSITIVITY_KEY, '2.4');
    render(<Touchpad enabled aspect={1} sendInput={sendInput} />);
    const pad2 = screen.getByRole('application');
    fireEvent.pointerDown(pad2, touch(2, 100, 100));
    fireEvent.pointerMove(pad2, touch(2, 140, 100)); // 40 * 2.4 / 320 = 0.3
    frames.flush();
    move = sendInput.mock.calls.find(([payload]) => payload.kind === 'move_rel');
    expect(move).toBeTruthy();
    expect(move?.[0].dx).toBeCloseTo(0.3, 6);
    fireEvent.pointerUp(pad2, touch(2, 140, 100));
  });

  it('applies a new sensitivity immediately, without remounting', () => {
    const sendInput = mockSend();
    render(<Touchpad enabled aspect={1} sendInput={sendInput} />);
    fireEvent.click(screen.getByRole('button', { name: /Настройка чувствительности/ }));
    const dialog = screen.getByRole('dialog');
    fireEvent.change(within(dialog).getByRole('slider'), { target: { value: '3' } });

    const pad = screen.getByRole('application');
    fireEvent.pointerDown(pad, touch(3, 100, 100));
    fireEvent.pointerMove(pad, touch(3, 140, 100)); // 40 * 3 / 320 = 0.375
    frames.flush();
    const move = sendInput.mock.calls.find(([payload]) => payload.kind === 'move_rel');
    expect(move).toBeTruthy();
    expect(move?.[0].dx).toBeCloseTo(0.375, 6);
    fireEvent.pointerUp(pad, touch(3, 140, 100));
  });

  it('never sends pointer input when the settings button or panel controls are touched', () => {
    const sendInput = mockSend();
    render(<Touchpad enabled aspect={16 / 9} sendInput={sendInput} />);
    const button = screen.getByRole('button', { name: /Настройка чувствительности/ });

    fireEvent.pointerDown(button, touch(4, 300, 20));
    fireEvent.pointerUp(button, touch(4, 300, 20));
    fireEvent.click(button);
    const dialog = screen.getByRole('dialog');
    expect(sendInput).not.toHaveBeenCalled();

    const slider = within(dialog).getByRole('slider');
    fireEvent.pointerDown(slider, touch(5, 150, 30));
    fireEvent.pointerMove(slider, touch(5, 200, 30));
    fireEvent.pointerUp(slider, touch(5, 200, 30));
    fireEvent.click(within(dialog).getByRole('button', { name: /Сбросить чувствительность/ }));
    expect(sendInput).not.toHaveBeenCalled();
  });
});
