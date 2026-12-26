import { create } from "zustand";
import type { BacktestRunRequest, BacktestRunResponse } from "@/lib/api/types";
import { getIstDateStr, shiftIstDateStr } from "@/lib/format";
import { newRequest } from "@/lib/strategies";

/** The strategy being worked on. It lives here so that visiting another page doesn't lose it. */
interface LabState {
  name: string;
  request: BacktestRunRequest;
  /** Dates were chosen, so the stored range no longer fills them in. */
  datesChosen: boolean;
  result: BacktestRunResponse | null;
  /** The exact rules `result` belongs to. */
  tested: BacktestRunRequest | null;
  patch: (change: Partial<BacktestRunRequest>) => void;
  setDates: (from_date: string, to_date: string, chosen: boolean) => void;
  open: (name: string, request: BacktestRunRequest) => void;
  setResult: (result: BacktestRunResponse | null, tested: BacktestRunRequest | null) => void;
}

const today = getIstDateStr();

export const useLabStore = create<LabState>((set) => ({
  name: "",
  request: newRequest(shiftIstDateStr(today, -30), today),
  datesChosen: false,
  result: null,
  tested: null,
  patch: (change) => set((s) => ({ request: { ...s.request, ...change } })),
  setDates: (from_date, to_date, datesChosen) =>
    set((s) => ({ request: { ...s.request, from_date, to_date }, datesChosen })),
  open: (name, request) => set({ name, request, datesChosen: true, result: null, tested: null }),
  setResult: (result, tested) => set({ result, tested }),
}));
