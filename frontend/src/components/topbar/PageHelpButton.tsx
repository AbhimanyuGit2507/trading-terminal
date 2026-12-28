"use client";

import { useState } from "react";
import { CircleHelp } from "lucide-react";
import { Window } from "@/components/ui/Window";
import { PAGE_HELP } from "@/lib/help";
import type { NavMode } from "@/stores/uiStore";

/** What this page is for, how to use it, and what its short words mean. */
export function PageHelpButton({ page, name }: { page: NavMode; name: string }) {
  const [open, setOpen] = useState(false);
  const help = PAGE_HELP[page];
  return (
    <>
      <button
        type="button"
        aria-label="Help"
        title="What this page is for and what the words mean"
        onClick={() => setOpen(true)}
        className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2 py-1.5 text-xs font-medium leading-none text-slate-200 hover:bg-slate-800"
      >
        <CircleHelp className="h-3.5 w-3.5 text-teal-300" />
        <span className="hidden min-[1340px]:inline">Help</span>
      </button>
      {open && (
        <Window title={`Help: ${name}`} onClose={() => setOpen(false)}>
          <div className="terminal-scroll space-y-4 overflow-auto p-4 text-sm leading-relaxed text-slate-200">
            <p>{help.what}</p>
            <div>
              <h2 className="mb-1.5 text-xs font-bold text-slate-400">How to use it</h2>
              <ol className="list-decimal space-y-1.5 pl-5 marker:text-slate-500">
                {help.steps.map((step) => (
                  <li key={step}>{step}</li>
                ))}
              </ol>
            </div>
            {help.words.length > 0 && (
              <div>
                <h2 className="mb-1.5 text-xs font-bold text-slate-400">What the words mean</h2>
                <dl className="divide-y divide-slate-800 border-y border-slate-800">
                  {help.words.map(({ word, meaning }) => (
                    <div key={word} className="gap-3 py-2 sm:flex">
                      <dt className="shrink-0 font-semibold text-white sm:w-32">{word}</dt>
                      <dd className="text-slate-300">{meaning}</dd>
                    </div>
                  ))}
                </dl>
              </div>
            )}
          </div>
        </Window>
      )}
    </>
  );
}
