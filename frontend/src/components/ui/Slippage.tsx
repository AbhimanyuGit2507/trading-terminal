import { SLIPPAGE_HELP, slippageText, slippageTone } from "@/lib/guards";

export function Slippage({ pct }: { pct: number | null | undefined }) {
  return (
    <span title={SLIPPAGE_HELP} className={`whitespace-nowrap tabular-nums ${slippageTone(pct)}`}>
      {slippageText(pct)}
    </span>
  );
}
