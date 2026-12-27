"use client";

import { type SelectHTMLAttributes, useEffect } from "react";
import { INDICES, isIndex } from "@/lib/stocks";
import { useStocksStore } from "@/stores/stocksStore";

/** The indices and every stock with options, in one ordinary drop-down list. */
export function SymbolSelect({
  value,
  onChange,
  ...rest
}: { value: string; onChange: (symbol: string) => void } & Omit<SelectHTMLAttributes<HTMLSelectElement>, "value" | "onChange">) {
  const stocks = useStocksStore((s) => s.data?.stocks);
  const load = useStocksStore((s) => s.load);
  useEffect(() => void load(), [load]);
  return (
    <select {...rest} value={value} onChange={(e) => onChange(e.target.value)}>
      <optgroup label="Indices">
        {INDICES.map((s) => (
          <option key={s} value={s}>
            {s}
          </option>
        ))}
      </optgroup>
      <optgroup label="Stocks">
        {!isIndex(value) && !stocks?.some((s) => s.symbol === value) && <option value={value}>{value}</option>}
        {stocks?.map((s) => (
          <option key={s.symbol} value={s.symbol}>
            {s.symbol}
          </option>
        ))}
      </optgroup>
    </select>
  );
}
