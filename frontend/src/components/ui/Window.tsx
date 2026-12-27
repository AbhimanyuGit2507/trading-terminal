"use client";

import { X } from "lucide-react";
import { type ReactNode, useEffect, useRef } from "react";

/** A window over the page. Closes with Escape, the cross, or a click beside it. */
export function Window({
  title,
  onClose,
  wide = false,
  children,
}: {
  title: string;
  onClose: () => void;
  wide?: boolean;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-label={title}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onMouseDown={(e) => e.target === ref.current && onClose()}
      className={`mx-auto mb-2 mt-auto max-h-[90dvh] w-[calc(100vw-16px)] sm:my-auto flex-col overflow-hidden rounded-xl border border-slate-700 bg-[#111827] p-0 text-slate-100 shadow-2xl backdrop:bg-black/60 open:flex ${
        wide ? "max-w-6xl" : "max-w-3xl"
      }`}
    >
      <div className="flex items-center justify-between border-b border-slate-800 px-4 py-2.5">
        <h1 className="text-sm font-bold">{title}</h1>
        <button type="button" aria-label="Close" onClick={onClose} className="rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white">
          <X className="h-4 w-4" />
        </button>
      </div>
      {children}
    </dialog>
  );
}
