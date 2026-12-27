"use client";

import { useParams } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { finishDhanLogin } from "@/lib/api/client";

/** Dhan sends the phone here after the login. The phone needs no TradeFastly passcode. */
export default function BackFromDhan() {
  const { account } = useParams<{ account: string }>();
  const begun = useRef(false);
  const [done, setDone] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    (window as { tfStarted?: boolean }).tfStarted = true; // layout.tsx offers a reload without this
    if (begun.current) return;
    begun.current = true;
    const code = new URLSearchParams(window.location.search).get("tokenId");
    window.history.replaceState(null, "", window.location.pathname); // the code works once and stays nowhere
    if (!code) {
      setProblem("Dhan sent no login. Scan the QR code in TradeFastly again.");
      return;
    }
    finishDhanLogin(account, code).then(
      () => setDone(true),
      (err: unknown) => setProblem(err instanceof Error ? err.message : "The login did not work. Scan the QR code again.")
    );
  }, [account]);

  return (
    <main className="flex min-h-dvh items-center justify-center p-6 text-center">
      <div className="max-w-sm space-y-2" role={problem ? "alert" : "status"}>
        <h1 className={`text-xl font-bold ${problem ? "text-rose-300" : done ? "text-emerald-300" : "text-white"}`}>
          {problem ? "Not connected" : done ? "Dhan is connected" : "Connecting…"}
        </h1>
        <p className="text-sm text-slate-300">
          {problem ?? (done ? "You can close this page. TradeFastly carries on by itself." : "This takes a few seconds.")}
        </p>
      </div>
    </main>
  );
}
