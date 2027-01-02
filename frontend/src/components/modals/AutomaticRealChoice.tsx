"use client";

import { useEffect, useState } from "react";
import { Choice, Problem, errorText } from "@/components/ui/panel";
import { getAutomaticReal, saveAutomaticReal } from "@/lib/api/client";
import { useGuardStore } from "@/stores/guardStore";

/** Whether the app may send orders with real money without a question. */
export function AutomaticRealChoice() {
  const [on, setOn] = useState<boolean | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    getAutomaticReal()
      .then((res) => setOn(res.on))
      .catch((err) => setProblem(errorText(err)));
  }, []);

  const change = async (next: boolean) => {
    setProblem(null);
    try {
      setOn((await saveAutomaticReal(next)).on);
      void useGuardStore.getState().load();
    } catch (err) {
      setProblem(errorText(err));
    }
  };

  return (
    <div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold text-slate-200">Automatic orders with real money</h2>
        <Choice
          label="Automatic orders with real money"
          options={[{ value: "yes", label: "Yes" }, { value: "no", label: "No" }] as const}
          value={on === null ? "" : on ? "yes" : "no"}
          onChange={(v) => void change(v === "yes")}
        />
      </div>
      <p className="mt-1 text-[11px] text-slate-400">
        Yes: what you set to Automatic sends its orders by itself, at the market price. No: with real money it asks you first. Paper trades may always be automatic.
      </p>
      <Problem text={problem} />
    </div>
  );
}
