"use client";

import { useEffect, useState } from "react";

interface CommitNumberInputProps {
  value: number | null;
  onCommit: (value: number | null) => void;
  label: string;
  placeholder?: string;
  step?: number;
  disabled?: boolean;
  title?: string;
  id?: string;
  className?: string;
}

/**
 * Hands over the number only when typing is finished (Enter or leaving the field). Stops,
 * targets and loss limits act at once, so a half-typed "1" of "150" must never count.
 */
export function CommitNumberInput({
  value,
  onCommit,
  label,
  placeholder,
  step = 0.05,
  disabled,
  title,
  id,
  className,
}: CommitNumberInputProps) {
  const shown = value != null ? String(value) : "";
  const [text, setText] = useState(shown);
  useEffect(() => setText(shown), [shown]);

  const commit = () => {
    const num = Number(text);
    const next = text.trim() !== "" && Number.isFinite(num) && num > 0 ? num : null;
    if (next !== value) onCommit(next);
    setText(next != null ? String(next) : "");
  };

  return (
    <input
      id={id}
      type="number"
      inputMode="decimal"
      min={0}
      step={step}
      aria-label={label}
      title={title}
      placeholder={placeholder}
      disabled={disabled}
      value={text}
      onChange={(e) => setText(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.key === "Enter") e.currentTarget.blur();
        if (e.key === "Escape") setText(shown);
      }}
      className={className}
    />
  );
}
