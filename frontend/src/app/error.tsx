"use client";

import { useEffect } from "react";
import { logUiEvent } from "@/lib/devLogger";

/** Shown instead of an empty page when something in the app breaks. Orders and exits run on the server. */
export default function AppError({ error, reset }: { error: Error; reset: () => void }) {
  useEffect(() => logUiEvent("UI", `The page broke: ${error.message}`, "error"), [error]);
  return (
    <main className="mx-auto max-w-md p-6 text-sm text-slate-100">
      <h1 className="text-lg font-bold">Something on this page broke</h1>
      <p className="mt-2 text-slate-300">
        Your trades are not affected: they are at Dhan and on the server. If you were closing one, check it in the Dhan
        app.
      </p>
      <div className="mt-4 flex gap-2">
        <button type="button" onClick={reset} className="rounded-lg bg-blue-600 px-4 py-2 font-bold text-white">
          Try again
        </button>
        <button type="button" onClick={() => window.location.reload()} className="rounded-lg border border-slate-700 px-4 py-2">
          Reload
        </button>
      </div>
    </main>
  );
}
