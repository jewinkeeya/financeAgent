import {
  cloneElement,
  useCallback,
  useLayoutEffect,
  useRef,
  type ChangeEventHandler,
  type CompositionEventHandler,
  type KeyboardEventHandler,
  type ReactElement,
  type Ref,
} from "react";

type ComposerImeEnterEvent = {
  isComposing?: boolean;
  key?: string;
  keyCode?: number;
  which?: number;
};

const IME_PROCESSING_KEY_CODE = 229;
const COMPOSER_TEXTAREA_MAX_VISIBLE_ROWS = 10;

/**
 *  * 中文/日文/韩文输入法在“候选词确认”阶段按 Enter 时，浏览器可能会出现两类时序：
 * 1. `nativeEvent.isComposing === true`；
 * 2. composition 已结束，但 keydown 仍然带着历史兼容码 `229`。
 * 这里把这两条分支统一收口，避免未确认的拼音被当成正式消息提交。
 */
export function shouldDeferEnterToIme(
  event: ComposerImeEnterEvent,
  hasOngoingComposition: boolean,
) {
  if (event.key !== "Enter") {
    return false;
  }

  if (hasOngoingComposition || event.isComposing === true) {
    return true;
  }

  const legacyKeyCode = event.keyCode ?? event.which;
  return legacyKeyCode === IME_PROCESSING_KEY_CODE;
}

type ComposerTextareaAutosizeInput = {
  lineHeightPx: number;
  maxRows?: number;
  paddingBottomPx: number;
  paddingTopPx: number;
  scrollHeight: number;
};

export function resolveComposerTextareaAutosizeStyle({
  lineHeightPx,
  maxRows = COMPOSER_TEXTAREA_MAX_VISIBLE_ROWS,
  paddingBottomPx,
  paddingTopPx,
  scrollHeight,
}: ComposerTextareaAutosizeInput) {
  const safeLineHeightPx = Math.max(0, lineHeightPx);
  const safePaddingTopPx = Math.max(0, paddingTopPx);
  const safePaddingBottomPx = Math.max(0, paddingBottomPx);
  const safeScrollHeight = Math.max(0, scrollHeight);
  const maxHeightPx = Math.ceil(
    safeLineHeightPx * maxRows + safePaddingTopPx + safePaddingBottomPx,
  );
  const heightPx = Math.min(safeScrollHeight, maxHeightPx);

  return {
    heightPx,
    maxHeightPx,
    overflowY: safeScrollHeight > maxHeightPx ? "auto" : "hidden",
  };
}

type ImeAwareComposerTextAreaProps = {
  ariaLabel?: string;
  className: string;
  hidePlaceholder?: boolean;
  maxVisibleRows?: number;
  onEnterKeyDown?: () => void;
  textArea: ReactElement<any>;
};

/**
 *  * CopilotKit 当前把 Enter 直接绑定到发送逻辑，没有识别 IME 组合输入态。
 * 这里不改上游发送链路，只在 textarea 这一层做一个薄包装：
 * - 组合输入期间的 Enter 交还给浏览器/输入法自己处理；
 * - 非组合态按键继续透传给原始 textarea，保持现有快捷键和样式不变。
 */
export function ImeAwareComposerTextArea({
  ariaLabel,
  className,
  hidePlaceholder = false,
  maxVisibleRows = COMPOSER_TEXTAREA_MAX_VISIBLE_ROWS,
  onEnterKeyDown,
  textArea,
}: ImeAwareComposerTextAreaProps) {
  // CopilotKit 渲染槽位时把 `textArea` 推成宽泛的 ReactElement，
  // 这里在包装层内部做一次局部断言，只取我们实际要透传的输入事件和展示属性，
  // 避免把 `unknown` 扩散到调用方，同时把类型收口在这个兼容层里。
  const textAreaProps = textArea.props as {
    "aria-label"?: string;
    className?: string;
    onChange?: ChangeEventHandler<HTMLTextAreaElement>;
    onCompositionEnd?: CompositionEventHandler<HTMLTextAreaElement>;
    onCompositionStart?: CompositionEventHandler<HTMLTextAreaElement>;
    onKeyDown?: KeyboardEventHandler<HTMLTextAreaElement>;
    placeholder?: string;
    ref?: Ref<HTMLTextAreaElement>;
    value?: string;
  };
  const originalRef =
    textAreaProps.ref ??
    (textArea as unknown as { ref?: Ref<HTMLTextAreaElement> }).ref;
  const composingRef = useRef(false);
  const textAreaElementRef = useRef<HTMLTextAreaElement | null>(null);

  const resizeTextArea = useCallback(() => {
    const textarea = textAreaElementRef.current;
    if (!textarea || typeof window === "undefined") {
      return;
    }

    /**
     * 中文注释：CopilotKit 自身会在 layout effect 里把 textarea 内联限制为 5 行。
     * Keeya 的主聊天需要最多 10 行可见输入，因此这里在兼容层再次按实际 computed
     * line-height 和 padding 计算高度，并在下一帧覆盖第三方内联高度。
     */
    textarea.style.height = "auto";

    const computedStyle = window.getComputedStyle(textarea);
    const { heightPx, maxHeightPx, overflowY } =
      resolveComposerTextareaAutosizeStyle({
        lineHeightPx:
          readCssPixelValue(computedStyle.lineHeight) ||
          readFallbackLineHeightPx(computedStyle),
        maxRows: maxVisibleRows,
        paddingBottomPx: readCssPixelValue(computedStyle.paddingBottom),
        paddingTopPx: readCssPixelValue(computedStyle.paddingTop),
        scrollHeight: textarea.scrollHeight,
      });

    textarea.style.maxHeight = `${maxHeightPx}px`;
    textarea.style.height = `${heightPx}px`;
    textarea.style.overflowY = overflowY;
  }, [maxVisibleRows]);

  const setTextAreaRef = useCallback(
    (node: HTMLTextAreaElement | null) => {
      textAreaElementRef.current = node;
      assignRef(originalRef, node);
      if (node) {
        resizeTextArea();
      }
    },
    [originalRef, resizeTextArea],
  );

  useLayoutEffect(() => {
    resizeTextArea();
    if (typeof window === "undefined") {
      return;
    }

    const frameId = window.requestAnimationFrame(resizeTextArea);
    return () => window.cancelAnimationFrame(frameId);
  }, [resizeTextArea, textAreaProps.value]);

  const handleCompositionStart: CompositionEventHandler<HTMLTextAreaElement> = (
    event,
  ) => {
    composingRef.current = true;
    textAreaProps.onCompositionStart?.(event);
  };

  const handleCompositionEnd: CompositionEventHandler<HTMLTextAreaElement> = (
    event,
  ) => {
    composingRef.current = false;
    textAreaProps.onCompositionEnd?.(event);
  };

  const handleKeyDown: KeyboardEventHandler<HTMLTextAreaElement> = (event) => {
    const nativeEvent = event.nativeEvent as KeyboardEvent;
    if (
      shouldDeferEnterToIme(
        {
          isComposing: nativeEvent.isComposing,
          key: event.key,
          keyCode:
            typeof nativeEvent.keyCode === "number"
              ? nativeEvent.keyCode
              : undefined,
          which:
            typeof nativeEvent.which === "number"
              ? nativeEvent.which
              : undefined,
        },
        composingRef.current,
      )
    ) {
      return;
    }

    /**
     *      * 当当前回答仍在运行、用户已经输入下一条正文时，裸 Enter 应该加入发送队列，
     * 而不是继续触发 CopilotKit 默认的停止逻辑。这里只有纯 Enter 会被拦截，
     * 其它带修饰键的快捷键仍然交给原始 textarea 自己处理。
     */
    if (
      event.key === "Enter" &&
      !event.shiftKey &&
      !event.altKey &&
      !event.ctrlKey &&
      !event.metaKey &&
      onEnterKeyDown
    ) {
      event.preventDefault();
      onEnterKeyDown();
      return;
    }

    textAreaProps.onKeyDown?.(event);
  };

  const handleChange: ChangeEventHandler<HTMLTextAreaElement> = (event) => {
    textAreaProps.onChange?.(event);
    if (typeof window !== "undefined") {
      window.requestAnimationFrame(resizeTextArea);
    } else {
      resizeTextArea();
    }
  };

  return cloneElement(textArea, {
    "aria-label": ariaLabel ?? textAreaProps["aria-label"],
    className: [textAreaProps.className, className].filter(Boolean).join(" "),
    onChange: handleChange,
    onCompositionEnd: handleCompositionEnd,
    onCompositionStart: handleCompositionStart,
    onKeyDown: handleKeyDown,
    placeholder: hidePlaceholder ? "" : textAreaProps.placeholder,
    ref: setTextAreaRef,
  });
}

function readCssPixelValue(value: string) {
  const parsed = Number.parseFloat(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

function readFallbackLineHeightPx(style: CSSStyleDeclaration) {
  const fontSizePx = readCssPixelValue(style.fontSize);
  return fontSizePx > 0 ? fontSizePx * 1.5 : 21;
}

function assignRef<T>(ref: Ref<T> | undefined, value: T | null) {
  if (!ref) {
    return;
  }

  if (typeof ref === "function") {
    ref(value);
    return;
  }

  (ref as { current: T | null }).current = value;
}
