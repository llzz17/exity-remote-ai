// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ControlDock } from '../ControlDock';

type DockInput = Record<string, unknown> & { kind: string; text?: string; name?: string };

function setup() {
  const sendInput = vi.fn((_payload: DockInput) => true);
  render(
    <ControlDock enabled keyboardOpen onKeyboardOpenChange={() => {}} sendInput={sendInput} />,
  );
  const input = screen.getByLabelText('Ввод текста для компьютера') as HTMLInputElement;
  return { sendInput, input };
}

function fireBeforeInput(input: HTMLInputElement, inputType: string, cancelable = true) {
  const event =
    typeof InputEvent === 'function'
      ? new InputEvent('beforeinput', { bubbles: true, cancelable, inputType })
      : Object.assign(new Event('beforeinput', { bubbles: true, cancelable }), { inputType });
  act(() => {
    input.dispatchEvent(event);
  });
  return event;
}

describe('ControlDock virtual keyboard (mobile input)', () => {
  afterEach(() => {
    cleanup();
  });

  it('sends a committed IME word once on compositionend (Android Gboard / iOS predictive input)', () => {
    const { sendInput, input } = setup();

    fireEvent.compositionStart(input);
    // While composing, the field keeps the text and nothing is sent yet.
    fireEvent.change(input, { target: { value: 'привет' } });
    expect(sendInput).not.toHaveBeenCalled();
    expect(input.value).toBe('привет');

    fireEvent.compositionEnd(input);
    expect(sendInput).toHaveBeenCalledTimes(1);
    expect(sendInput).toHaveBeenCalledWith({ kind: 'text', text: 'привет' });
    expect(input.value).toBe('');

    // A trailing input event with the already-cleared field is ignored.
    fireEvent.change(input, { target: { value: '' } });
    expect(sendInput).toHaveBeenCalledTimes(1);
  });

  it('sends each direct keystroke immediately and clears the field', () => {
    const { sendInput, input } = setup();

    fireEvent.change(input, { target: { value: 'a' } });
    expect(sendInput).toHaveBeenLastCalledWith({ kind: 'text', text: 'a' });
    expect(input.value).toBe('');

    fireEvent.change(input, { target: { value: 'b' } });
    expect(sendInput).toHaveBeenLastCalledWith({ kind: 'text', text: 'b' });
    expect(sendInput).toHaveBeenCalledTimes(2);
  });

  it('maps Enter and Backspace to PC keys', () => {
    const { sendInput, input } = setup();

    fireEvent.keyDown(input, { key: 'Enter' });
    expect(sendInput).toHaveBeenLastCalledWith({ kind: 'key', name: 'enter' });

    fireEvent.keyDown(input, { key: 'Backspace' });
    expect(sendInput).toHaveBeenLastCalledWith({ kind: 'key', name: 'backspace' });
    expect(sendInput).toHaveBeenCalledTimes(2);
  });

  it('handles beforeinput backspace / line break when no keydown is reported (Chrome Android)', () => {
    const { sendInput, input } = setup();

    const backspace = fireBeforeInput(input, 'deleteContentBackward');
    expect(backspace.defaultPrevented).toBe(true);
    expect(sendInput).toHaveBeenLastCalledWith({ kind: 'key', name: 'backspace' });

    const enter = fireBeforeInput(input, 'insertLineBreak');
    expect(enter.defaultPrevented).toBe(true);
    expect(sendInput).toHaveBeenLastCalledWith({ kind: 'key', name: 'enter' });
    expect(sendInput).toHaveBeenCalledTimes(2);

    // Plain typed characters are not intercepted by the beforeinput backstop.
    const typed = fireBeforeInput(input, 'insertText');
    expect(typed.defaultPrevented).toBe(false);
  });

  it('sends special keys from the toolbar', () => {
    const { sendInput } = setup();
    fireEvent.click(screen.getByRole('button', { name: 'Esc' }));
    expect(sendInput).toHaveBeenCalledWith({ kind: 'key', name: 'esc' });
  });
});
