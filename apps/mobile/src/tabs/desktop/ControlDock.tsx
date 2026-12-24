import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ChangeEvent,
  type CompositionEvent as ReactCompositionEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
  type SyntheticEvent,
} from 'react';
import { Keyboard, Mouse, MousePointer2, X } from 'lucide-react';

interface ControlDockProps {
  enabled: boolean;
  keyboardOpen: boolean;
  onKeyboardOpenChange: (open: boolean) => void;
  sendInput: (payload: Record<string, unknown> & { kind: string }) => boolean;
}

const SPECIAL_KEYS: { name: string; label: string; wide?: boolean }[] = [
  { name: 'esc', label: 'Esc' },
  { name: 'tab', label: 'Tab' },
  { name: 'enter', label: 'Enter', wide: true },
  { name: 'backspace', label: '⌫', wide: true },
  { name: 'left', label: '←' },
  { name: 'up', label: '↑' },
  { name: 'down', label: '↓' },
  { name: 'right', label: '→' },
  { name: 'win', label: 'Win' },
  { name: 'ctrl+c', label: 'Ctrl+C' },
  { name: 'ctrl+v', label: 'Ctrl+V' },
  { name: 'ctrl+z', label: 'Ctrl+Z' },
  { name: 'alt+tab', label: 'Alt+Tab' },
  { name: 'win+d', label: 'Win+D' },
  { name: 'f5', label: 'F5' },
  { name: 'printscreen', label: 'PrtSc' },
];

/**
 * Persistent virtual mouse dock (LMB / keyboard / RMB) with an expandable
 * keyboard panel: a visible text field (keeps the mobile keyboard up on both
 * iOS Safari and Chrome Android) and a horizontally scrollable row of special keys.
 */
export const ControlDock = memo(function ControlDock({
  enabled,
  keyboardOpen,
  onKeyboardOpenChange,
  sendInput,
}: ControlDockProps) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const enabledRef = useRef(enabled);
  enabledRef.current = enabled;
  const sendRef = useRef(sendInput);
  sendRef.current = sendInput;
  const keyboardOpenRef = useRef(keyboardOpen);
  keyboardOpenRef.current = keyboardOpen;
  const lastValueRef = useRef('');
  /** True while an IME (Android Gboard / iOS predictive input) is composing a word. */
  const composingRef = useRef(false);

  const [pressed, setPressed] = useState<'left' | 'right' | null>(null);
  const pressedRef = useRef<'left' | 'right' | null>(null);

  /* focus the field right after it mounts (inside the tap gesture, so mobile browsers show the keyboard) */
  useLayoutEffect(() => {
    if (!keyboardOpen) return;
    const el = inputRef.current;
    if (el) {
      try {
        el.focus({ preventScroll: true });
      } catch {
        el.focus();
      }
    }
  }, [keyboardOpen]);

  /* close the keyboard panel when controls become unavailable */
  useEffect(() => {
    if (enabled || !keyboardOpen) return;
    const el = inputRef.current;
    el?.blur();
    onKeyboardOpenChange(false);
  }, [enabled, keyboardOpen, onKeyboardOpenChange]);

  /* safety: release a held mouse button when the dock unmounts */
  useEffect(() => {
    return () => {
      if (pressedRef.current) {
        sendRef.current({ kind: 'button', button: pressedRef.current, action: 'up' });
        pressedRef.current = null;
      }
    };
  }, []);

  const pressButton = useCallback((button: 'left' | 'right', event: ReactPointerEvent<HTMLButtonElement>) => {
    event.preventDefault();
    if (!enabledRef.current) return;
    try {
      event.currentTarget.setPointerCapture(event.pointerId);
    } catch {
      /* ignore */
    }
    if (pressedRef.current) return;
    pressedRef.current = button;
    setPressed(button);
    sendRef.current({ kind: 'button', button, action: 'down' });
  }, []);

  const releaseButton = useCallback((event: ReactPointerEvent<HTMLButtonElement>) => {
    const button = pressedRef.current;
    if (!button) return;
    pressedRef.current = null;
    setPressed(null);
    try {
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
    } catch {
      /* ignore */
    }
    sendRef.current({ kind: 'button', button, action: 'up' });
  }, []);

  const toggleKeyboard = useCallback(() => {
    if (keyboardOpenRef.current) {
      inputRef.current?.blur();
      onKeyboardOpenChange(false);
    } else if (enabledRef.current) {
      onKeyboardOpenChange(true);
    }
  }, [onKeyboardOpenChange]);

  /** Keep the text field focused while tapping dock buttons (mobile browsers would otherwise hide the keyboard). */
  const keepFocus = useCallback((event: SyntheticEvent) => {
    if (keyboardOpenRef.current) event.preventDefault();
  }, []);

  const sendSpecial = useCallback((name: string) => {
    if (!enabledRef.current) return;
    sendRef.current({ kind: 'key', name });
  }, []);

  /** Turns one field value change into PC commands and clears the field. */
  const processValue = useCallback((el: HTMLInputElement) => {
    const next = el.value;
    const previous = lastValueRef.current;
    // Reset immediately so the field always stays empty: every keystroke becomes one command.
    el.value = '';
    lastValueRef.current = '';
    if (!enabledRef.current || next === previous) return;
    if (next.length > previous.length && next.startsWith(previous)) {
      const inserted = next.slice(previous.length);
      for (let i = 0; i < inserted.length; i += 1000) {
        sendRef.current({ kind: 'text', text: inserted.slice(i, i + 1000) });
      }
      return;
    }
    if (next.length < previous.length && previous.startsWith(next)) {
      const removed = Math.min(20, previous.length - next.length);
      for (let i = 0; i < removed; i += 1) sendRef.current({ kind: 'key', name: 'backspace' });
      return;
    }
    // Replacement (e.g. autocorrect): remove the old text, then type the new one.
    const removed = Math.min(20, previous.length);
    for (let i = 0; i < removed; i += 1) sendRef.current({ kind: 'key', name: 'backspace' });
    for (let i = 0; i < next.length; i += 1000) {
      sendRef.current({ kind: 'text', text: next.slice(i, i + 1000) });
    }
  }, []);

  const onInputChange = useCallback(
    (event: ChangeEvent<HTMLInputElement>) => {
      const native = event.nativeEvent as InputEvent | undefined;
      // Android (Gboard) and iOS predictive input commit words through IME
      // composition. Keep the composing text in the field until compositionend —
      // clearing it mid-composition drops or duplicates the word.
      if (composingRef.current || native?.isComposing === true) return;
      processValue(event.currentTarget);
    },
    [processValue],
  );

  const onCompositionStart = useCallback(() => {
    composingRef.current = true;
  }, []);

  const onCompositionEnd = useCallback(
    (event: ReactCompositionEvent<HTMLInputElement>) => {
      composingRef.current = false;
      processValue(event.currentTarget);
    },
    [processValue],
  );

  const onInputKeyDown = useCallback((event: ReactKeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      if (enabledRef.current) sendRef.current({ kind: 'key', name: 'enter' });
      return;
    }
    if (event.key === 'Backspace') {
      const el = event.currentTarget;
      if (el.value.length === 0) {
        event.preventDefault();
        if (enabledRef.current) sendRef.current({ kind: 'key', name: 'backspace' });
      }
    }
  }, []);

  /* Backstop for mobile keyboards (iOS + Android): when the field is empty,
     Backspace / line breaks must not be swallowed. Chrome Android reports those
     via beforeinput (inputType deleteContentBackward / insertLineBreak) even when
     keydown carries no useful key. */
  useEffect(() => {
    const el = inputRef.current;
    if (!keyboardOpen || !el) return;
    const onBeforeInput = (event: Event) => {
      const input = event as InputEvent;
      const type = input.inputType;
      if (type === 'deleteContentBackward' || type === 'deleteContentForward') {
        if (el.value.length === 0) {
          event.preventDefault();
          if (enabledRef.current) sendRef.current({ kind: 'key', name: 'backspace' });
        }
      } else if (type === 'insertLineBreak' || type === 'insertParagraph') {
        event.preventDefault();
        if (enabledRef.current) sendRef.current({ kind: 'key', name: 'enter' });
      }
    };
    el.addEventListener('beforeinput', onBeforeInput);
    return () => el.removeEventListener('beforeinput', onBeforeInput);
  }, [keyboardOpen]);

  return (
    <div className={`control-dock ${keyboardOpen ? 'kb-open' : ''}`}>
      {keyboardOpen ? (
        <div className="kb-panel">
          <div className="kb-input-row">
            <div className="kb-input-wrap">
              <Keyboard size={16} strokeWidth={2.1} aria-hidden="true" />
              <input
                ref={inputRef}
                className="kb-input"
                type="text"
                inputMode="text"
                enterKeyHint="send"
                placeholder="Текст на компьютер…"
                aria-label="Ввод текста для компьютера"
                autoComplete="off"
                autoCorrect="off"
                autoCapitalize="sentences"
                spellCheck={false}
                onChange={onInputChange}
                onCompositionStart={onCompositionStart}
                onCompositionEnd={onCompositionEnd}
                onKeyDown={onInputKeyDown}
                onContextMenu={(event) => event.preventDefault()}
              />
              <button
                type="button"
                className="kb-hide"
                aria-label="Скрыть клавиатуру"
                onMouseDown={keepFocus}
                onPointerDown={keepFocus}
                onClick={toggleKeyboard}
              >
                <X size={17} strokeWidth={2.4} />
              </button>
            </div>
          </div>
          <div className="kb-keys" role="toolbar" aria-label="Специальные клавиши">
            {SPECIAL_KEYS.map((key) => (
              <button
                key={key.name}
                type="button"
                className={`kb-key ${key.wide ? 'is-wide' : ''}`}
                disabled={!enabled}
                onMouseDown={keepFocus}
                onPointerDown={keepFocus}
                onClick={() => sendSpecial(key.name)}
              >
                {key.label}
              </button>
            ))}
          </div>
        </div>
      ) : null}

      <div className="dock-row" role="toolbar" aria-label="Управление мышью и клавиатурой">
        <button
          type="button"
          className={`dock-btn dock-mouse ${pressed === 'left' ? 'is-pressed' : ''}`}
          disabled={!enabled}
          aria-label="Левая кнопка мыши (нажмите и удерживайте для перетаскивания)"
          aria-pressed={pressed === 'left'}
          onPointerDown={(event) => pressButton('left', event)}
          onPointerUp={releaseButton}
          onPointerCancel={releaseButton}
          onLostPointerCapture={releaseButton}
          onContextMenu={(event) => event.preventDefault()}
        >
          <Mouse size={18} strokeWidth={2.1} aria-hidden="true" />
          <span>ЛКМ</span>
        </button>

        <button
          type="button"
          className={`dock-btn dock-keyboard ${keyboardOpen ? 'is-active' : ''}`}
          disabled={!enabled && !keyboardOpen}
          aria-label={keyboardOpen ? 'Скрыть клавиатуру' : 'Открыть клавиатуру'}
          aria-pressed={keyboardOpen}
          onMouseDown={keepFocus}
          onPointerDown={keepFocus}
          onClick={toggleKeyboard}
        >
          <Keyboard size={19} strokeWidth={2.1} aria-hidden="true" />
          <span>{keyboardOpen ? 'Клавиатура вкл.' : 'Клавиатура'}</span>
        </button>

        <button
          type="button"
          className={`dock-btn dock-mouse ${pressed === 'right' ? 'is-pressed' : ''}`}
          disabled={!enabled}
          aria-label="Правая кнопка мыши"
          aria-pressed={pressed === 'right'}
          onPointerDown={(event) => pressButton('right', event)}
          onPointerUp={releaseButton}
          onPointerCancel={releaseButton}
          onLostPointerCapture={releaseButton}
          onContextMenu={(event) => event.preventDefault()}
        >
          <MousePointer2 size={18} strokeWidth={2.1} aria-hidden="true" />
          <span>ПКМ</span>
        </button>
      </div>
    </div>
  );
});
