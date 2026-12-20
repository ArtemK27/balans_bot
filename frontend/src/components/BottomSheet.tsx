import type { ComponentChildren } from "preact";
import { useLayoutEffect, useRef } from "preact/hooks";

import { hapticImpact } from "../telegram";

export interface BottomSheetProps {
  title: string;
  subtitle?: string;
  busy?: boolean;
  onClose: () => void;
  children: ComponentChildren;
}

export function BottomSheet({
  title,
  subtitle,
  busy = false,
  onClose,
  children,
}: BottomSheetProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const headingId = useRef(`sheet-title-${Math.random().toString(36).slice(2, 9)}`);

  useLayoutEffect(() => {
    const node = dialog.current;
    if (!node) {
      return;
    }

    const previous = document.activeElement;
    const hadModal = document.body.classList.contains("modal-open");
    document.body.classList.add("modal-open");

    if (node.showModal) {
      if (!node.open) {
        node.showModal();
      }
    } else {
      node.setAttribute("open", "");
    }

    return () => {
      if (node.open) {
        node.close?.();
      }
      if (!hadModal) {
        document.body.classList.remove("modal-open");
      }

      if (previous instanceof HTMLElement && previous.isConnected) {
        previous.focus({ preventScroll: true });
      }
    };
  }, []);

  function requestClose(): void {
    if (busy) {
      return;
    }
    hapticImpact("light");
    onClose();
  }

  return (
    <dialog
      ref={dialog}
      class="modal-backdrop"
      aria-labelledby={headingId.current}
      aria-modal="true"
      style={{
        margin: 0,
        border: 0,
        width: "100%",
        height: "100%",
        maxWidth: "100%",
        maxHeight: "100%",
        color: "var(--text)",
      }}
      onCancel={(event) => {
        event.preventDefault();
        requestClose();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          requestClose();
        }
      }}
    >
      <div class="modal-sheet">
        <div class="modal-handle" aria-hidden="true" />

        <header class="modal-header">
          <div class="grow">
            <h2 class="modal-title" id={headingId.current}>
              {title}
            </h2>
            {subtitle && <p class="hint">{subtitle}</p>}
          </div>

          <button
            type="button"
            class="modal-close"
            aria-label="Закрыть"
            disabled={busy}
            onClick={requestClose}
          >
            ×
          </button>
        </header>

        <div class="modal-body">{children}</div>
      </div>
    </dialog>
  );
}
